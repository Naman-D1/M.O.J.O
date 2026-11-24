"""
Mojo's face, as seen from jarvis.py: it starts the hologram ball (ball.py) and tells it what Mojo is doing.

    python jarvis.py --listen --face

The ball is a separate small program that draws a see-through window. This file only sends it short
messages (idle / listening / thinking / speaking / sleeping, and how loud the voice is). Nothing leaves
your computer: the messages go through a pipe to a process that jarvis.py started itself.

Settings: see the top of ball.py. JARVIS_FACE_NOWINDOW=1 skips starting the window (used for testing).
"""

import atexit
import json
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
STATES = {"idle", "listening", "thinking", "speaking", "sleeping"}


def envelope_from_samples(samples, rate, fps=25):
    """Loudness of the speech over time (0..1, one value per frame) so the ball can swell with the voice."""
    import numpy as np
    x = np.asarray(samples, dtype=np.float32)
    hop = max(1, int(rate / fps))
    n = len(x) // hop
    if n == 0:
        return []
    rms = np.sqrt(np.mean(x[: n * hop].reshape(n, hop) ** 2, axis=1))
    peak = float(np.percentile(rms, 95))
    if peak < 1e-6:
        return [0.0] * n
    level = np.clip(rms / peak, 0, 1) ** 0.75
    level = np.convolve(level, [0.25, 0.5, 0.25], mode="same")
    return [float(v) for v in level]


class Face:
    def __init__(self, name="Mojo"):
        self.name = name
        self.sent = []  # every message sent (kept only when JARVIS_FACE_NOWINDOW is set, for tests)
        self._proc, self._lock = None, threading.Lock()
        self._speech_stop = threading.Event()
        self._started = False

    # ---- starting the overlay ----
    def open_window(self):
        """Start the ball. It stays invisible until Mojo is called."""
        if os.environ.get("JARVIS_FACE_NOWINDOW"):
            self._started = True
            return "test mode: no window"
        try:
            self._proc = subprocess.Popen(
                [sys.executable, os.path.join(HERE, "ball.py")], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                text=True, bufsize=1)
        except OSError as e:
            return f"couldn't start ball.py ({e})"
        atexit.register(self.close)
        time.sleep(1.5)
        if self._proc.poll() is not None:
            self._proc = None
            return ("the ball didn't start. Install what it needs with:  pip install PySide6-Essentials numpy "
                    "(and make sure ball.py is in this folder)")
        self._started = True
        return "the ball appears when you call me"

    def close(self):
        proc, self._proc = self._proc, None
        if proc and proc.poll() is None:
            try:
                proc.stdin.close()
                proc.wait(timeout=2)
            except Exception:
                proc.kill()

    # ---- sending changes ----
    def _emit(self, **msg):
        if os.environ.get("JARVIS_FACE_NOWINDOW"):
            with self._lock:
                self.sent.append(msg)
            return
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                return
            try:
                self._proc.stdin.write(json.dumps(msg) + "\n")
                self._proc.stdin.flush()
            except (OSError, ValueError):
                self._proc = None

    def state(self, name):
        if name in STATES:
            self._emit(state=name)

    def emotion(self, name):
        pass  # the ball doesn't use moods; kept so jarvis.py can call it

    def timers(self, items):
        """The running timers, for the corner panel: [{"id", "label", "end" (epoch seconds), "total" (seconds)}]."""
        self._emit(timers=items)

    def timer_done(self, tid):
        self._emit(timer_done=tid)

    def mouth(self, level):
        self._emit(mouth=round(max(0.0, min(1.0, float(level))), 3))

    # ---- talking: the ball swells with the voice ----
    def begin_speech(self, envelope=None, text=None):
        """Start following the voice. With an envelope (from the real audio) it matches the speech exactly."""
        self._speech_stop.set()  # stop the previous sentence's animation
        stop = self._speech_stop = threading.Event()
        self.state("speaking")

        def run():
            if envelope:
                fps, t0 = 25, time.time()
                for i, level in enumerate(envelope):
                    if stop.is_set():
                        break
                    self.mouth(level)
                    time.sleep(max(0.0, t0 + (i + 1) / fps - time.time()))
            else:  # no audio to follow (the Windows voice): a believable rhythm
                import random
                v = 0.0
                while not stop.is_set():
                    v += ((random.uniform(0.2, 0.95) if random.random() < 0.8 else 0.05) - v) * 0.6
                    self.mouth(v)
                    time.sleep(0.07)
            self.mouth(0.0)

        threading.Thread(target=run, daemon=True).start()

    def end_speech(self):
        self._speech_stop.set()
