"""
Cat calls for Mojo: "Mojo, meow at the cat" plays a meow through your speakers.

Your own recordings work best, because a cat reacts to sounds it knows. Drop audio files into the "sounds" folder
next to this file and name them by what they are:

    sounds/meow1.wav, sounds/meow-loud.mp3 ...   any file starting with "meow"   (Mojo picks one at random)
    sounds/purr.wav                              any file starting with "purr"
    sounds/call.m4a                              any file starting with "call"   (pspsps, a kibble shake, ...)

WAV, MP3, M4A, OGG, FLAC and AAC all work (PyAV, which came with faster-whisper, reads them). With no meow file in
the folder, Mojo makes up a fresh synthetic meow each time, so it works out of the box.

Settings (environment variables, all optional):
    JARVIS_CAT_VOLUME   0.05 to 1.0, default 0.6 (so he doesn't startle her)
"""

import os
import random
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
SOUNDS = os.path.join(HERE, "sounds")
RATE = 44100
EXTS = (".wav", ".mp3", ".m4a", ".ogg", ".flac", ".aac", ".opus")
KINDS = ("meow", "purr", "call")
MAX_SECONDS = 8.0   # longer recordings are cut here


def _volume():
    try:
        return min(1.0, max(0.05, float(os.environ.get("JARVIS_CAT_VOLUME", "0.6"))))
    except ValueError:
        return 0.6


def _fade(x, ms=8):
    n = min(len(x) // 2, int(RATE * ms / 1000))
    if n > 1:
        ramp = np.linspace(0.0, 1.0, n, dtype=np.float32)
        x[:n] *= ramp
        x[-n:] *= ramp[::-1]
    return x


def _read(path):
    """Any audio file -> mono float32 at 44.1 kHz, trimmed of silence at both ends and normalised."""
    import av
    c = av.open(path)
    try:
        rs = av.AudioResampler(format="s16", layout="mono", rate=RATE)
        chunks = []

        def take(frames):
            for f in (frames if isinstance(frames, list) else [frames]):
                if f is not None:
                    chunks.append(f.to_ndarray().reshape(-1))

        for frame in c.decode(audio=0):
            take(rs.resample(frame))
        take(rs.resample(None))
    finally:
        c.close()
    if not chunks:
        raise ValueError("no audio in the file")
    x = np.concatenate(chunks).astype(np.float32) / 32768.0
    loud = np.nonzero(np.abs(x) > 0.01)[0]
    if len(loud):
        x = x[max(0, loud[0] - 400): loud[-1] + 400]
    x = x[: int(MAX_SECONDS * RATE)]
    peak = float(np.abs(x).max())
    if peak < 1e-4:
        raise ValueError("the recording is silent")
    return _fade(x / peak * 0.9)


def clips(kind):
    """The audio files in the sounds folder for this kind of call."""
    if not os.path.isdir(SOUNDS):
        return []
    return sorted(os.path.join(SOUNDS, f) for f in os.listdir(SOUNDS)
                  if f.lower().startswith(kind) and f.lower().endswith(EXTS))


def synth_meow(rng=None):
    """A made-up meow: a throat buzz that glides up and down in pitch while the vowel slides from 'mee' to 'ow'.
    Pitch, length and vowel shift a little every time, so no two are the same."""
    rng = rng or random.Random()
    dur = rng.uniform(0.55, 0.95)
    n = int(dur * RATE)
    t = np.linspace(0.0, 1.0, n, dtype=np.float64)
    base = rng.uniform(420, 560)                                  # pitch at the start
    lift = rng.uniform(0.45, 0.8)                                 # how far it rises
    f0 = base * (1 + lift * np.sin(np.pi * t ** 0.65)) * (1 - 0.14 * t)
    f0 *= 1 + 0.015 * np.sin(2 * np.pi * rng.uniform(5, 7) * t * dur)   # a little wobble
    phase = 2 * np.pi * np.cumsum(f0) / RATE
    k = np.arange(1, 29)[None, :]
    freq = k * f0[:, None]                                        # (samples, harmonics)
    # the vowel: formants (resonances) travel  ee -> ah -> oo
    key = [0.0, 0.28, 0.62, 1.0]
    f1 = np.interp(t, key, [430, 860, 640, 470])
    f2 = np.interp(t, key, [2350, 1550, 1150, 950])
    f3 = np.interp(t, key, [3100, 2900, 2700, 2600])
    gain = 1.0 * 130 ** 2 / ((freq - f1[:, None]) ** 2 + 130 ** 2) \
        + 0.7 * 180 ** 2 / ((freq - f2[:, None]) ** 2 + 180 ** 2) \
        + 0.25 * 260 ** 2 / ((freq - f3[:, None]) ** 2 + 260 ** 2)
    gain = gain / k ** 1.1 * (freq < 7500)
    x = (gain * np.sin(k * phase[:, None])).sum(axis=1)
    env = np.minimum(1.0, t / 0.08) * np.minimum(1.0, (1 - t) / 0.30) ** 1.4 * (0.75 + 0.25 * np.sin(np.pi * t))
    noise = np.random.default_rng(rng.randrange(1 << 30)).normal(0, 1, n)
    x = x * env + 0.02 * noise * env * np.interp(t, key, [0.4, 1.0, 0.7, 0.4])
    return _fade((x / np.abs(x).max() * 0.85).astype(np.float32))


def play(kind="meow", times=1):
    """Play a cat sound out loud, `times` times. Returns a sentence for Mojo to use."""
    import sounddevice as sd
    kind = kind if kind in KINDS else "meow"
    files = clips(kind)
    if not files and kind != "meow":
        return f"Could not find a {kind} recording in the sounds folder, so I can't do that one."
    rng = random.Random()
    vol, played, problems, last = _volume(), 0, 0, None
    for i in range(times):
        x = None
        if files:
            pool = [f for f in files if f != last] or files
            last = rng.choice(pool)
            try:
                x = _read(last)
            except Exception as e:
                problems += 1
                print(f"  [cat] couldn't read {os.path.basename(last)}: {e}")
        if x is None:
            if kind != "meow":
                continue
            x = synth_meow(rng)
        print(f"  [cat] {os.path.basename(last) if (files and last and problems == 0) else kind} (volume {vol:.2f})")
        sd.play(x * vol, RATE)
        sd.wait()
        played += 1
        if i < times - 1:
            time.sleep(rng.uniform(0.8, 1.5))
    if not played:
        return f"Could not play any {kind} recordings from the sounds folder."
    return f"Played {kind} {played} time{'s' if played != 1 else ''}."
