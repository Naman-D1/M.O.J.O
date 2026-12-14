"""
Optional voice conversion for Mojo: Kokoro speaks, then an RVC v2 voice model (ONNX) turns it into another voice.
Runs on onnxruntime like Kokoro, so there is no PyTorch. Pitch comes from pyworld.
    pip install pyworld scipy faiss-cpu
    For the GPU (falls back to the CPU if it can't be used), install ONE of these instead of plain onnxruntime:
        pip install "onnxruntime-gpu[cuda,cudnn]"   NVIDIA CUDA: fastest, but a 1-2 GB download
        pip install onnxruntime-directml            DirectX 12: any GPU, small download, a little slower

Files (in voice_models/):
    <name>.onnx                      the RVC v2 voice, exported to ONNX (e.g. MyVoice.onnx)
    contentvec_768l12_q8.onnx        the ContentVec encoder (or contentvec_768l12.onnx, the larger fp32 one)

Settings (environment variables; read by voice.py):
    JARVIS_RVC          name of the voice file without .onnx, e.g. MyVoice. Unset = off.
                        With it on, Kokoro defaults to af_heart (en-us, speed 0.88) unless JARVIS_VOICE is set.
    JARVIS_RVC_PITCH    semitones to shift, default 2
    JARVIS_RVC_F0       harvest (default, steadier) or dio (faster, rougher)
    JARVIS_RVC_INDEX    0.0-1.0, how strongly to pull toward the voice's own sound using <name>.index
                        (needs: pip install faiss-cpu). Default 0.85; 0 = off
    JARVIS_RVC_EXPRESSIVE  1.0 = intonation as spoken; 1.5-2.2 = livelier, more animated (default 1.0)
    JARVIS_RVC_SMOOTH   smooths the pitch line over this many 10 ms frames (0 = off; 5-9 sounds less robotic)
    JARVIS_RVC_SWING    with a high EXPRESSIVE: softens pitch jumps beyond this many semitones (0 = off; try 6)
    JARVIS_RVC_END_EASE with a high EXPRESSIVE: eases the stretch off over this many 10 ms frames at a sentence's end
                        (0 = off; try 35), where the speech model puts its strongest stress
    JARVIS_RVC_LOUDNESS 1.0 = off; 0.25 = follow the loudness ups and downs of the original speech (more natural)
    JARVIS_RVC_PROTECT  0.0-0.5, keeps consonants from the original speech (default 0.33; 0.5 = off)
"""

import os
import time

import numpy as np

F0_MIN, F0_MAX = 50.0, 1100.0
MEL_MIN = 1127 * np.log(1 + F0_MIN / 700)
MEL_MAX = 1127 * np.log(1 + F0_MAX / 700)


def _smooth_f0(f0, frames):
    """Median-filter then lightly average the pitch inside each voiced stretch; unvoiced frames stay 0."""
    f0 = f0.copy()
    v = f0 > 0
    edges = np.flatnonzero(np.diff(np.concatenate([[0], v.astype(np.int8), [0]])))
    k = max(1, int(frames)) | 1
    for a, b in zip(edges[0::2], edges[1::2]):
        seg = np.log(f0[a:b])
        if len(seg) >= 3:
            pad = np.pad(seg, k // 2, mode="edge")
            seg = np.array([np.median(pad[i:i + k]) for i in range(len(seg))])
            w = np.hanning(k + 2)[1:-1]
            seg = np.convolve(np.pad(seg, k // 2, mode="edge"), w / w.sum(), mode="valid")
        f0[a:b] = np.exp(seg)
    return f0


def _match_loudness(out, sr_out, src, sr_src, rate):
    """Give the output the loudness ups and downs of the original speech (rate 1 = leave as is, 0 = copy fully)."""
    if rate >= 1:
        return out
    def env(x, sr, n):
        hop = max(1, int(sr * 0.01))
        frames = np.sqrt(np.convolve(x.astype(np.float64) ** 2, np.ones(hop * 2) / (hop * 2), mode="same")[::hop] + 1e-8)
        return np.interp(np.linspace(0, len(frames) - 1, n), np.arange(len(frames)), frames)
    e_src, e_out = env(src, sr_src, len(out)), env(out, sr_out, len(out))
    return (out * (e_src ** (1 - rate)) * (e_out ** (rate - 1))).astype(np.float32)


def _resample(x, sr_from, sr_to):
    if sr_from == sr_to:
        return x.astype(np.float32)
    try:
        from scipy.signal import resample_poly
        g = np.gcd(int(sr_from), int(sr_to))
        return resample_poly(x, sr_to // g, sr_from // g).astype(np.float32)
    except ImportError:  # plain linear interpolation if scipy is missing
        n = int(round(len(x) * sr_to / sr_from))
        return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


class RVCVoice:
    def __init__(self, voice_dir, name, pitch=2.0, use_gpu=True, f0_method="harvest", index_rate=0.85, protect=0.33,
                 expressive=1.0, smooth=0, loudness=1.0, swing=0.0, end_ease=0):
        self.expressive = float(expressive)
        self.smooth = int(smooth)          # pitch smoothing window in 10 ms frames (0 = off)
        self.swing = float(swing)          # semitones: softens pitch jumps beyond this (0 = no limit)
        self.end_ease = int(end_ease)      # 10 ms frames at the end of a sentence over which the stretch eases off
        self.loudness = float(loudness)    # 1 = off; 0.25 = mostly follow the original speech's loudness
        self.f0_method = f0_method
        self.index_rate, self.protect = float(index_rate), float(protect)
        self.index = self.big = None
        idx = os.path.join(voice_dir, (name[:-5] if name.endswith(".onnx") else name) + ".index")
        if self.index_rate > 0 and os.path.exists(idx):
            try:
                import faiss
                self.index = faiss.read_index(idx)
                self.big = self.index.reconstruct_n(0, self.index.ntotal).astype(np.float32)
            except Exception as e:
                print(f"  [voice] {os.path.basename(idx)} not used ({e})")
        import onnxruntime as ort
        if use_gpu and hasattr(ort, "preload_dlls"):
            try:  # onnxruntime-gpu installed with [cuda,cudnn]: load NVIDIA's DLLs that pip put in the venv
                ort.preload_dlls()
            except Exception:
                pass
        avail = ort.get_available_providers() if use_gpu else []
        # CUDA (onnxruntime-gpu) is fastest on NVIDIA; DirectML (onnxruntime-directml) works on any DirectX 12 GPU
        gpus = [p for p in ("CUDAExecutionProvider", "DmlExecutionProvider") if p in avail]
        model = os.path.join(voice_dir, name if name.endswith(".onnx") else name + ".onnx")
        vec = next((os.path.join(voice_dir, n) for n in ("contentvec_768l12.onnx", "contentvec_768l12_q8.onnx",
                                                          "vec-768-layer-12.onnx")
                    if os.path.exists(os.path.join(voice_dir, n))), None)
        if not os.path.exists(model):
            raise FileNotFoundError(model)
        if not vec:
            raise FileNotFoundError(f"no ContentVec .onnx in {voice_dir}")
        self._ort, self._paths = ort, (vec, model)
        self.device = "CPU"
        for p in gpus:
            try:
                self._load([p, "CPUExecutionProvider"])
                self._selftest()                 # a new card the library can't drive fails here, not mid-sentence
                self.device = "GPU" if p.startswith("CUDA") else "GPU via DirectML"
                break
            except Exception as e:
                print(f"  [voice] {p[:-17]} not usable for voice conversion ({type(e).__name__})")
        if gpus and self.device == "CPU":
            print("  [voice] using the CPU for voice conversion")
        if self.device == "CPU":
            self._load(["CPUExecutionProvider"])
        self.sr = 40000
        try:
            import json
            info = json.loads(self.net.get_modelmeta().custom_metadata_map.get("model_info", "{}"))
            self.sr = int(info.get("sr", 40000))
        except Exception:
            pass
        self.pitch = float(pitch)
        self.name = os.path.basename(model)[:-5]
        self.last_ms = 0.0

    def _load(self, providers):
        opts = self._ort.SessionOptions()
        opts.log_severity_level = 3
        if providers[0] == "DmlExecutionProvider":  # DirectML needs these two off
            opts.enable_mem_pattern = False
            opts.execution_mode = self._ort.ExecutionMode.ORT_SEQUENTIAL
        self.vec = self._ort.InferenceSession(self._paths[0], opts, providers=providers)
        self.net = self._ort.InferenceSession(self._paths[1], opts, providers=providers)
        if providers[0] != "CPUExecutionProvider" and providers[0] not in self.net.get_providers():
            raise RuntimeError(f"{providers[0]} did not load")

    def _selftest(self):
        n = 20
        feats = self.vec.run(None, {"input_values": np.zeros((1, 6400), np.float32),
                                    "attention_mask": np.ones((1, 6400), np.int64)})[0]
        self.net.run(None, {"phone": np.zeros((1, n, feats.shape[-1]), np.float32),
                            "phone_lengths": np.array([n], np.int64), "sid": np.array([0], np.int64),
                            "rate": np.array([1.0], np.float32), "pitch": np.ones((1, n), np.int64),
                            "nsff0": np.zeros((1, n), np.float32)})

    def _f0(self, wav16, frames):
        import pyworld
        x = wav16.astype(np.float64)
        if self.f0_method == "dio":   # fast but rough
            f0, t = pyworld.dio(x, 16000, f0_floor=F0_MIN, f0_ceil=F0_MAX, frame_period=10)
        else:                         # harvest: slower, much steadier pitch
            f0, t = pyworld.harvest(x, 16000, f0_floor=F0_MIN, f0_ceil=F0_MAX, frame_period=10)
        f0 = pyworld.stonemask(x, f0, t, 16000)
        if self.smooth:   # smooth the pitch line so small wobbles don't come out warbly (most of all when stretched)
            f0 = _smooth_f0(f0, self.smooth)
        if self.expressive != 1.0:   # stretch the intonation around its middle: >1 = livelier, <1 = flatter
            v = f0 > 0
            if v.sum() > 3:
                lf = np.log(f0[v])
                mid = float(np.median(lf))
                dev = (lf - mid) * self.expressive
                if self.swing > 0:   # soften jumps beyond about `swing` semitones (a smooth limit, not a hard cut)
                    lim = self.swing * np.log(2) / 12
                    dev = lim * np.tanh(dev / lim)
                if self.end_ease > 0:   # ease the stretch off at the end of the sentence, where the strongest stress is
                    idx = np.flatnonzero(v)
                    ease = np.clip((idx[-1] - idx) / max(1, self.end_ease), 0, 1)
                    dev = dev * (ease + (1 - ease) / self.expressive)
                f0[v] = np.clip(np.exp(mid + dev), F0_MIN, 900.0)
        if len(f0) != frames:  # stretch to the feature frame count
            f0 = np.interp(np.linspace(0, len(f0) - 1, frames), np.arange(len(f0)), f0)
        return f0 * 2 ** (self.pitch / 12)

    def convert(self, audio, sr):
        """audio: 1-D float array at sample rate sr. Returns (audio, new_sr)."""
        try:
            return self._convert(audio, sr)
        except Exception as e:
            if self.device == "CPU":
                raise
            print(f"  [voice] GPU voice conversion failed ({type(e).__name__}); switching to the CPU")
            self._load(["CPUExecutionProvider"])
            self.device = "CPU"
            return self._convert(audio, sr)

    def _convert(self, audio, sr):
        t0 = time.perf_counter()
        audio = np.asarray(audio, dtype=np.float32).reshape(-1)
        pad = int(0.15 * sr)  # a little silence each side so the ends aren't clipped
        wav16 = _resample(np.pad(audio, (pad, pad)), sr, 16000)
        feats = self.vec.run(None, {"input_values": wav16[None, :],
                                    "attention_mask": np.ones((1, len(wav16)), dtype=np.int64)})[0]
        feats = feats.astype(np.float32)
        feats0 = feats.copy()
        if self.index is not None and self.index_rate > 0:
            # swap each frame toward its nearest matches in the voice's own recordings
            score, ix = self.index.search(feats[0], k=8)
            w = np.square(1 / np.maximum(score, 1e-6))
            w /= w.sum(axis=1, keepdims=True)
            near = np.sum(self.big[ix] * w[:, :, None], axis=1)
            feats = (near * self.index_rate + feats[0] * (1 - self.index_rate))[None].astype(np.float32)
        feats = np.repeat(feats, 2, axis=1)                          # 50 -> 100 frames per second
        feats0 = np.repeat(feats0, 2, axis=1)
        n = feats.shape[1]
        f0 = self._f0(wav16, n)
        if self.protect < 0.5:
            # where there is no pitch (s, t, k, f ...) keep more of the original sound, so consonants stay clear
            keep = np.where(f0 > 0, 1.0, self.protect).astype(np.float32)[None, :, None]
            feats = feats * keep + feats0 * (1 - keep)
        mel = 1127 * np.log(1 + f0 / 700)
        coarse = np.where(mel > 0, (mel - MEL_MIN) * 254 / (MEL_MAX - MEL_MIN) + 1, 1)
        coarse = np.clip(np.rint(coarse), 1, 255).astype(np.int64)
        out = self.net.run(None, {
            "phone": feats, "phone_lengths": np.array([n], dtype=np.int64), "sid": np.array([0], dtype=np.int64),
            "rate": np.array([1.0], dtype=np.float32), "pitch": coarse[None, :],
            "nsff0": f0.astype(np.float32)[None, :]})[0].reshape(-1)
        cut = int(0.15 * self.sr)
        out = out[cut: len(out) - cut] if len(out) > 2 * cut else out
        if self.loudness < 1:
            out = _match_loudness(out, self.sr, audio, sr, self.loudness)
        peak = float(np.max(np.abs(out))) if len(out) else 0.0
        if peak > 0.98:
            out = out * (0.95 / peak)
        self.last_ms = (time.perf_counter() - t0) * 1000
        return out.astype(np.float32), self.sr


def from_env(voice_dir):
    """The voice named by JARVIS_RVC, or None when it is not set."""
    name = os.environ.get("JARVIS_RVC", "").strip()
    if not name or name.lower() in ("0", "off", "none"):
        return None
    return RVCVoice(voice_dir, name,
                    pitch=float(os.environ.get("JARVIS_RVC_PITCH", "2")),
                    f0_method=os.environ.get("JARVIS_RVC_F0", "harvest").lower(),
                    index_rate=float(os.environ.get("JARVIS_RVC_INDEX", "0.85")),
                    protect=float(os.environ.get("JARVIS_RVC_PROTECT", "0.33")),
                    expressive=float(os.environ.get("JARVIS_RVC_EXPRESSIVE", "1.0")),
                    smooth=int(os.environ.get("JARVIS_RVC_SMOOTH", "0")),
                    loudness=float(os.environ.get("JARVIS_RVC_LOUDNESS", "1.0")),
                    swing=float(os.environ.get("JARVIS_RVC_SWING", "0")),
                    end_ease=int(os.environ.get("JARVIS_RVC_END_EASE", "0")))
