"""
Voice for Mojo (used by jarvis.py):  microphone -> faster-whisper  ...  Kokoro (or Windows voice) -> speakers.

Simplest setup (Windows' own voice, works on any Python version):
    pip install pywin32
    python jarvis.py --speak          # type (or press Win+H and dictate), hear the replies
    python voice.py --list            # shows the voices installed on your PC

Upgrades (these need Python 3.12 or 3.13):
    pip install sounddevice numpy faster-whisper kokoro-onnx
  - Kokoro voice (much better sound): put these two files in a folder called voice_models next to
    jarvis.py:  kokoro-v1.0.int8.onnx (~90 MB) and voices-v1.0.bin, from
    https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0
  - Microphone input (python jarvis.py --voice) uses faster-whisper.
Without the Kokoro files, Mojo speaks with the Windows voice.

Settings (environment variables, all optional):
    JARVIS_SAPI_VOICE   part of a Windows voice's name to use, e.g. Zira, David, Heera
    JARVIS_SAPI_RATE    Windows voice speed from -10 to 10 (default 1)
    JARVIS_STT_MODEL    speech model: small.en (default), base.en, small, turbo ...
    JARVIS_STT_DEVICE   cpu (default) or cuda
    JARVIS_STT_LANG     en (default). For Hindi or both: JARVIS_STT_MODEL=small and JARVIS_STT_LANG=auto (or hi)
    JARVIS_HINDI_VOICE  Kokoro's voice for Hindi text, default hm_omega (also hm_psi, hf_alpha, hf_beta)
    JARVIS_TTS          auto (default) | kokoro | sapi (Windows voice only) | off
    JARVIS_VOICE        Kokoro voice, default bm_daniel  (e.g. bm_george, bf_emma, af_heart)
    JARVIS_VOICE_LANG   en-gb (default) or en-us (use en-us with American voices like af_heart)
    JARVIS_VOICE_SPEED  0.92 (default; 1.0 is normal speed)
    JARVIS_RVC          optional voice conversion, e.g. MyVoice: Kokoro speaks and an RVC voice model turns it
                        into another voice (see rvc_voice.py for the files and settings it needs)
"""

import collections
import difflib
import os
import queue
import re
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
VOICE_DIR = os.environ.get("JARVIS_VOICE_DIR", os.path.join(HERE, "voice_models"))
STT_MODEL = os.environ.get("JARVIS_STT_MODEL", "small.en")
STT_DEVICE = os.environ.get("JARVIS_STT_DEVICE", "cpu")
STT_COMPUTE = os.environ.get("JARVIS_STT_COMPUTE", "int8" if STT_DEVICE == "cpu" else "float16")
STT_LANG = os.environ.get("JARVIS_STT_LANG", "en")
TTS_BACKEND = os.environ.get("JARVIS_TTS", "auto")
RVC_ON = os.environ.get("JARVIS_RVC", "").strip().lower() not in ("", "0", "off", "none")
# With a converted voice the base Kokoro voice matters: a slightly slow American female voice works best.
VOICE = os.environ.get("JARVIS_VOICE", "af_heart" if RVC_ON else "bm_daniel")
VOICE_LANG = os.environ.get("JARVIS_VOICE_LANG", "en-us" if RVC_ON else "en-gb")
VOICE_SPEED = float(os.environ.get("JARVIS_VOICE_SPEED", "0.88" if RVC_ON else "0.92"))
HINDI_VOICE = os.environ.get("JARVIS_HINDI_VOICE", "hm_omega")  # Kokoro's Hindi voices: hm_omega, hm_psi (male), hf_alpha, hf_beta (female)
DEVANAGARI = re.compile(r"[\u0900-\u097F]")  # Hindi is spoken with a Hindi voice, never the English one
SAPI_VOICE = os.environ.get("JARVIS_SAPI_VOICE", "")        # part of a Windows voice name, e.g. "Zira"
SAPI_RATE = int(os.environ.get("JARVIS_SAPI_RATE", "1"))    # -10 (slow) to 10 (fast)

SAMPLE_RATE = 16000

# How long you must be quiet before a recording is considered finished.
#  JARVIS_SILENCE       3.0 s: for your request after the name, and for yes/no answers.
#  JARVIS_WAKE_SILENCE  1.2 s: for the first listen, so "Mojo, open Chrome" in one breath is quick.
END_SILENCE = float(os.environ.get("JARVIS_SILENCE", "3"))
WAKE_SILENCE = float(os.environ.get("JARVIS_WAKE_SILENCE", "1.2"))

# Microphone sensitivity. Raise JARVIS_MIC_SENSITIVITY (1.0 = old behaviour) if Mojo misses quiet speech;
# lower it if he keeps triggering on background noise. 2.0 roughly doubles how easily he hears you.
MIC_SENSITIVITY = float(os.environ.get("JARVIS_MIC_SENSITIVITY", "1.6"))
MIC_FLOOR = float(os.environ.get("JARVIS_MIC_FLOOR", "0.006"))   # quietest threshold ever used (was 0.012)
MIC_GAIN = float(os.environ.get("JARVIS_MIC_GAIN", "1.0"))        # software boost before recognition (try 2-3 for a faint mic)


# ---------- speech to text ----------

def _register_cuda_dlls():
    """On Windows, let faster-whisper find the cuBLAS/cuDNN DLLs installed with pip:
    pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
    """
    if sys.platform != "win32":
        return
    for pkg in ("nvidia.cublas", "nvidia.cudnn"):
        try:
            mod = __import__(pkg, fromlist=["_"])
            base = list(mod.__path__)[0]
            dll_dir = os.path.join(base, "bin")
            if os.path.isdir(dll_dir):
                os.add_dll_directory(dll_dir)
                os.environ["PATH"] = dll_dir + os.pathsep + os.environ.get("PATH", "")
        except Exception:
            pass


_stt = None


def stt_model():
    global _stt
    if _stt is None:
        if STT_DEVICE == "cuda":
            _register_cuda_dlls()
        from faster_whisper import WhisperModel
        print(f"  [loading speech model '{STT_MODEL}' on {STT_DEVICE}; the first run downloads it]")
        _stt = WhisperModel(STT_MODEL, device=STT_DEVICE, compute_type=STT_COMPUTE)
    return _stt


def preload():
    """Load the speech model now, so your first sentence isn't slow."""
    stt_model()


MIC_KEEP_OPEN = os.environ.get("JARVIS_MIC_KEEP_OPEN", "1") != "0"   # 0 = old behaviour (reopen the mic every time)
_MIC = None


def _mic():
    """One microphone stream that stays open, instead of a new one every few seconds.
    Reopening it each time made the Windows mic indicator flicker and left tiny gaps where words were missed."""
    global _MIC
    import sounddevice as sd
    if _MIC is None or not _MIC.active:
        _drop_mic()
        _MIC = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", blocksize=int(SAMPLE_RATE * 0.1))
        _MIC.start()
    return _MIC


def _drop_mic():
    global _MIC
    if _MIC is not None:
        try:
            _MIC.close()
        except Exception:
            pass
    _MIC = None


def record_utterance(max_seconds=20, wait_seconds=6, quiet=False, end_silence=None):
    """Record from the default microphone until you stop talking. Returns float32 audio or None."""
    import sounddevice as sd
    for attempt in (1, 2):
        try:
            return _record(max_seconds, wait_seconds, quiet, end_silence)
        except sd.PortAudioError:
            _drop_mic()  # e.g. the PC slept, or the mic was unplugged: open a fresh stream and try once more
            if attempt == 2:
                raise
        finally:
            if not MIC_KEEP_OPEN:
                _drop_mic()


def _record(max_seconds, wait_seconds, quiet, end_silence):
    import numpy as np

    block = int(SAMPLE_RATE * 0.1)  # 0.1 s blocks

    preroll = collections.deque(maxlen=3)  # keep the moment just before you started talking
    frames, started, silent_blocks = [], False, 0
    end_blocks = max(1, round((END_SILENCE if end_silence is None else end_silence) * 10))  # 0.1 s each
    if not quiet:
        print("  [listening... speak now]")
    stream = _mic()
    backlog = stream.read_available      # drop whatever piled up while we were talking or thinking
    if backlog:
        stream.read(backlog)
    ambient, _ = stream.read(5 * block)  # ~0.5 s of room noise sets the "talking" threshold
    # use the quietest 0.1 s block, so the tail of his own speech or a click can't inflate it
    amb = min(float(np.sqrt(np.mean(b ** 2))) for b in np.split(ambient[:, 0], 5))
    threshold = min(0.05, max(MIC_FLOOR, amb * 3 / MIC_SENSITIVITY))
    t0 = time.time()
    while time.time() - t0 < max_seconds:
        data, _ = stream.read(block)
        data = data[:, 0]
        loud = float(np.sqrt(np.mean(data ** 2))) > threshold
        if not started:
            preroll.append(data)
            if loud:
                started = True
                frames.extend(preroll)
            elif time.time() - t0 > wait_seconds:
                return None  # never heard anything
            continue
        frames.append(data)
        silent_blocks = 0 if loud else silent_blocks + 1
        if silent_blocks >= end_blocks:  # quiet for long enough = finished
            break
    if not frames:
        return None
    audio = np.concatenate(frames)
    if MIC_GAIN != 1.0:
        audio = np.clip(audio * MIC_GAIN, -1.0, 1.0)
    return audio


LAST_STT_SECONDS = 0.0  # how long the most recent speech recognition took


def transcribe(audio, quiet=False) -> str:
    """Turn recorded audio into text ('' if it was too short or nothing was said)."""
    global LAST_STT_SECONDS
    if audio is None or len(audio) < SAMPLE_RATE * 0.3:
        return ""
    t0 = time.time()
    segments, _ = stt_model().transcribe(
        audio, language=None if STT_LANG.lower() in ("", "auto") else STT_LANG, vad_filter=True, vad_parameters={"threshold": 0.35, "min_silence_duration_ms": 500, "speech_pad_ms": 300}, beam_size=1, condition_on_previous_text=False,
        initial_prompt=WAKE_HINT or None,
    )
    text = " ".join(s.text.strip() for s in segments).strip()
    LAST_STT_SECONDS = time.time() - t0
    if not quiet:
        print(f"  [heard in {LAST_STT_SECONDS:.1f}s]")
    return text


def listen() -> str:
    """Push-to-talk: record one spoken sentence and return it as text ('' if nothing was heard)."""
    return transcribe(record_utterance())


# ---------- hands-free: wake word ----------

# Names that wake Mojo, comma-separated. The speech model sometimes mishears names, so close matches
# count too ("Mo Jo", "Mojo"). Example: JARVIS_WAKE="mojo,jarvis"
WAKE_WORDS = [w.strip().lower() for w in os.environ.get("JARVIS_WAKE", os.environ.get("JARVIS_NAME", "mojo")).split(",")
              if w.strip()]
if "mojo" in WAKE_WORDS:
    WAKE_WORDS.append("मोजो")  # how a Hindi-aware speech model may write the name
# Mojo answers ONLY after it hears its name, every time. If you want a short no-name window after it asks
# you a question ("Did you mean Valorant, sir?"), set JARVIS_FOLLOWUP=4 (seconds; one reply, never chained).
# JARVIS_FOLLOWUP_ALWAYS=1 would extend that to every answer.
FOLLOWUP_SECONDS = float(os.environ.get("JARVIS_FOLLOWUP", "0"))
FOLLOWUP_ALWAYS = bool(os.environ.get("JARVIS_FOLLOWUP_ALWAYS"))
WAKE_MATCH = float(os.environ.get("JARVIS_WAKE_MATCH", "0.8"))  # 1.0 = exact name only
SHOW_HEARD = bool(os.environ.get("JARVIS_SHOW_HEARD"))          # print what it heard but ignored
# Optional spelling hint for the speech model (e.g. JARVIS_WAKE_HINT="Poppy."). Off by default: the model tends to
# copy the hint onto ordinary speech, which wakes the assistant by mistake. A list of likely mishearings in
# JARVIS_WAKE works better.
WAKE_HINT = os.environ.get("JARVIS_WAKE_HINT", "").strip()
_FILLERS = {"hey", "hi", "okay", "ok", "yo", "hello"}
# Mishearings of the name that are also ordinary phrases (e.g. Whisper may write an unusual name as "That's all"): they only
# count as the name when a request follows ("that's all, pause my music"), never on their own.
WAKE_IF_ASKED = [re.sub(r"[^a-z']", "", w.lower()) for w in os.environ.get("JARVIS_WAKE_IF_ASKED", "").split(",") if w.strip()]


def split_wake(text: str):
    """Returns (heard_the_name, rest_of_the_sentence). 'Hey Mojo, open Chrome' -> (True, 'open Chrome')."""
    words = list(re.finditer(r"[A-Za-z\u0900-\u097F']+", text))
    i = 0
    while i < len(words) and words[i].group(0).lower() in _FILLERS:
        i += 1  # skip "hey", "okay"...
    if i >= len(words):
        return False, text
    first = words[i]
    candidates = [(first.group(0).lower(), first.end())]
    if i + 1 < len(words):  # a short name can be heard as two words ("Mo Jo")
        second = words[i + 1]
        candidates.append((first.group(0).lower() + second.group(0).lower(), second.end()))
    for word, end in candidates:
        if any(difflib.SequenceMatcher(None, word, name).ratio() >= WAKE_MATCH for name in WAKE_WORDS):
            return True, text[end:].lstrip(" ,.!?:;-")
    for word, end in candidates:
        if word in WAKE_IF_ASKED:
            rest = text[end:].lstrip(" ,.!?:;-")
            if len(re.findall(r"[A-Za-z']+", rest)) >= 2 and not re.search(r"\b(thank|thanks|bye|goodbye|cheers)\b", rest, re.I):
                return True, rest   # a real request follows (not just "...for today, thank you")
    return False, text


def wait_for_command(on_wake=None, followup=False, game_check=None):
    """Hands-free listening.

    Normal mode waits (as long as it takes) until you say the wake name, then returns what you asked.
    followup=True just listens for FOLLOWUP_SECONDS without needing the name, and returns None if you
    said nothing. on_wake() is called when only the name was said (use it to answer 'Yes, sir?').
    game_check(), if given, is called between listens and may block while a game is running."""
    while True:
        if game_check and not followup:
            game_check()
        audio = record_utterance(max_seconds=10, wait_seconds=FOLLOWUP_SECONDS if followup else 5, quiet=True,
                                 end_silence=None if followup else WAKE_SILENCE)
        if audio is None:
            if followup:
                return None
            continue
        text = transcribe(audio, quiet=True)
        if followup:
            if not text:
                return None
            _, rest = split_wake(text)
            return rest or text
        heard, rest = split_wake(text)
        if not heard:
            if SHOW_HEARD and text:
                print(f"  [ignored] {text}")
            continue  # ordinary conversation near the microphone: ignore it
        if rest:
            return rest
        if on_wake:
            on_wake()
        time.sleep(0.3)  # let the room go quiet after our own voice
        text = transcribe(record_utterance(max_seconds=15, wait_seconds=5, quiet=True), quiet=True)
        if text:
            return split_wake(text)[1] or text


# ---------- text to speech ----------

def speakable(text: str) -> str:
    """Strip markdown and links so they aren't read out loud."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[`*_#>|~]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text if re.search(r"[A-Za-z0-9\u0900-\u097F]", text) else ""


class _Kokoro:
    """Good-sounding local voice. Needs the two files described at the top of this file."""

    def __init__(self):
        from kokoro_onnx import Kokoro
        model = next((os.path.join(VOICE_DIR, n) for n in ("kokoro-v1.0.int8.onnx", "kokoro-v1.0.onnx")
                      if os.path.exists(os.path.join(VOICE_DIR, n))), None)
        voices = os.path.join(VOICE_DIR, "voices-v1.0.bin")
        if not model or not os.path.exists(voices):
            raise FileNotFoundError(f"Kokoro files not found in {VOICE_DIR}")
        self.kokoro = self._load(Kokoro, model, voices)
        self.name = f"Kokoro ({VOICE})"
        self.rvc = None
        if RVC_ON:
            try:
                import rvc_voice
                self.rvc = rvc_voice.from_env(VOICE_DIR)
                self.name += f" as {self.rvc.name} ({self.rvc.device}{', with index' if self.rvc.index is not None else ''})"
            except Exception as e:
                print(f"  [voice] voice conversion off ({type(e).__name__}: {e}); using plain Kokoro")

    @staticmethod
    def _load(Kokoro, model, voices):
        """Kokoro on the CPU. With the GPU (DirectML) build of onnxruntime installed, Kokoro would otherwise try the
        GPU and fail on one of its layers, leaving Mojo silent. JARVIS_TTS_GPU=1 lets it use the GPU anyway."""
        try:
            import onnxruntime as ort
            if os.environ.get("JARVIS_TTS_GPU") == "1":
                providers = [p for p in ("CUDAExecutionProvider", "DmlExecutionProvider") if p in ort.get_available_providers()]
            else:
                providers = []
            opts = ort.SessionOptions()
            opts.log_severity_level = 3
            session = ort.InferenceSession(model, opts, providers=providers + ["CPUExecutionProvider"])
            return Kokoro.from_session(session, voices)
        except AttributeError:   # an older kokoro-onnx without from_session
            return Kokoro(model, voices)

    def setup_play(self):
        pass

    def prepare(self, text):
        if DEVANAGARI.search(text):
            return self.kokoro.create(text, voice=HINDI_VOICE, speed=VOICE_SPEED, lang="hi")
        item = self.kokoro.create(text, voice=VOICE, speed=VOICE_SPEED, lang=VOICE_LANG)
        if self.rvc is not None:
            try:
                item = self.rvc.convert(*item)
                if self.rvc.last_ms > 2500:
                    print(f"  [voice] conversion took {self.rvc.last_ms / 1000:.1f} s for one sentence")
            except Exception as e:  # never go silent: fall back to the plain voice for good
                print(f"  [voice] voice conversion failed ({type(e).__name__}: {e}); back to plain Kokoro")
                self.rvc = None
        return item

    def envelope(self, item):
        """How loud the speech is over time, so the face's mouth can follow it."""
        from face import envelope_from_samples
        samples, rate = item
        return envelope_from_samples(samples, rate)

    def play(self, item):
        import sounddevice as sd
        samples, rate = item
        sd.play(samples, rate)
        sd.wait()


def list_system_voices():
    """Names of the voices installed in Windows (Settings > Time & language > Speech)."""
    import win32com.client
    voices = win32com.client.Dispatch("SAPI.SpVoice").GetVoices()
    return [voices.Item(i).GetDescription() for i in range(voices.Count)]


class _Sapi:
    """Windows' built-in voice (SAPI). Needs no downloads and no GPU, but sounds robotic."""

    def __init__(self):
        import win32com.client  # noqa: F401  (just checking pywin32 is installed)
        self.voice = self.hindi = self.default = None
        self.name = "built-in Windows voice" + (f" ({SAPI_VOICE})" if SAPI_VOICE else "")

    def setup_play(self):
        """Runs on the speaking thread, because Windows voices must be used on the thread that made them."""
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        self.voice = win32com.client.Dispatch("SAPI.SpVoice")
        self.voice.Rate = SAPI_RATE
        if SAPI_VOICE:
            voices = self.voice.GetVoices()
            for i in range(voices.Count):
                if SAPI_VOICE.lower() in voices.Item(i).GetDescription().lower():
                    self.voice.Voice = voices.Item(i)
                    break
            else:
                print(f"  [voice] no installed voice matches '{SAPI_VOICE}'; using the default. "
                      "Run: python voice.py --list")
        self.default = self.voice.Voice
        voices = self.voice.GetVoices()
        for i in range(voices.Count):  # e.g. "Microsoft Kalpana Desktop - Hindi (India)"
            if "hindi" in voices.Item(i).GetDescription().lower():
                self.hindi = voices.Item(i)
                break

    def prepare(self, text):
        return text

    def play(self, item):
        if self.hindi is not None:  # an installed Hindi voice reads Hindi; the usual voice reads the rest
            self.voice.Voice = self.hindi if DEVANAGARI.search(item) else self.default
        self.voice.Speak(item)  # waits until it has finished speaking


def make_backend():
    errors = []
    if TTS_BACKEND in ("auto", "kokoro"):
        try:
            return _Kokoro()
        except Exception as e:
            errors.append(f"Kokoro unavailable ({e})")
    if TTS_BACKEND in ("auto", "sapi"):
        try:
            return _Sapi()
        except Exception as e:
            errors.append(f"Windows voice unavailable ({e}). Try: pip install pywin32")
    for err in errors:
        print(f"  [voice] {err}")
    return None


class Speaker:
    """Speaks text sentence by sentence while the rest of the reply is still being written."""

    def __init__(self):
        self.backend = None if TTS_BACKEND == "off" else make_backend()
        self.enabled = self.backend is not None
        self.buffer, self.in_code = "", False
        self._turn_t0 = None  # set by mark_turn(), cleared when the first sound plays
        self.face = None      # set by jarvis.py with --face: the mouth follows the voice
        self._to_prepare, self._to_play = queue.Queue(), queue.Queue()
        if self.enabled:
            print(f"  [voice: speaking with {self.backend.name}]")
            threading.Thread(target=self._prepare_loop, daemon=True).start()
            threading.Thread(target=self._play_loop, daemon=True).start()
        else:
            print("  [voice: speech output is off]")

    # -- feeding text in --
    def feed(self, piece: str):
        """Give it streamed text; complete sentences are spoken as soon as they are finished."""
        if not self.enabled:
            return
        self.buffer += piece
        while True:
            match = re.search(r"(?<=[.!?\u0964\u0965])\s+|\n+", self.buffer)
            if not match:
                break
            sentence, self.buffer = self.buffer[:match.start()], self.buffer[match.end():]
            self._queue(sentence)

    def flush(self):
        if self.enabled and self.buffer:
            self._queue(self.buffer)
        self.buffer = ""

    def say(self, text: str):
        self.feed(text)
        self.flush()

    def _queue(self, sentence: str):
        parts, out = sentence.split("```"), []
        for i, part in enumerate(parts):
            if i > 0:
                self.in_code = not self.in_code
                if self.in_code:
                    out.append("The code is on your screen.")
            if not self.in_code:
                out.append(part)
        text = speakable(" ".join(out))
        if text:
            self._to_prepare.put(text)

    def mark_turn(self):
        """Call when a request has been understood; the first sound will report how long it took."""
        self._turn_t0 = time.time()

    # -- waiting / stopping --
    def wait(self):
        if self.enabled:
            self._to_prepare.join()
            self._to_play.join()

    def stop(self):
        """Drop anything not yet spoken (used when you press Ctrl+C)."""
        for q in (self._to_prepare, self._to_play):
            while True:
                try:
                    q.get_nowait()
                    q.task_done()
                except queue.Empty:
                    break
        try:
            import sounddevice as sd
            sd.stop()
        except Exception:
            pass

    # -- background workers --
    def _prepare_loop(self):
        while True:
            text = self._to_prepare.get()
            try:
                self._to_play.put((text, self.backend.prepare(text)))
            except Exception as e:
                print(f"  [voice error] {e}")
            finally:
                self._to_prepare.task_done()

    def _play_loop(self):
        try:
            self.backend.setup_play()
        except Exception as e:
            print(f"  [voice error] {e}")
        while True:
            text, item = self._to_play.get()
            try:
                if self._turn_t0 is not None:
                    print(f"  [timing] first sound {time.time() - self._turn_t0:.1f}s after your request was understood")
                    self._turn_t0 = None
                if self.face:
                    try:
                        envelope = self.backend.envelope(item) if hasattr(self.backend, "envelope") else None
                    except Exception:
                        envelope = None
                    self.face.begin_speech(envelope, text)
                try:
                    self.backend.play(item)
                finally:
                    if self.face:
                        self.face.end_speech()
            except Exception as e:
                print(f"  [voice error] {e}")
            finally:
                self._to_play.task_done()


if __name__ == "__main__":
    if "--list" in sys.argv:
        try:
            for name in list_system_voices():
                print(name)
            print("\nUse part of a name, e.g.:  set JARVIS_SAPI_VOICE=Zira")
        except ImportError:
            print("Run this first:  pip install pywin32")
    else:
        print("Usage: python voice.py --list")
