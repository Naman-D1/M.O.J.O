"""
Mojo in the system tray: starts with Windows, runs hidden (no terminal window), controlled from the tray icon.

    python mojo_tray.py                 # start it now (an orange dot appears in the tray, near the clock)
    right-click the dot  ->  Pause / Resume / Restart / Personality / Colour / Shape / Follow-up listening /
                             Open log / Start with Windows / Quit

Personality switches between Mojo, Bella and any you add (see personality.py): name, wake word, voice, look and way of talking.
Each personality keeps its own shape and colours.

Pause stops Mojo completely (microphone and GPU are released); Resume brings him back.
Game mode still works by itself when running: Mojo sleeps while you play and wakes when you stop.

Needs the same things as jarvis.py (PySide6 is already installed for the ball).
Settings (environment variables, optional):
    MOJO_ARGS     what to start jarvis.py with, default "--listen --face"   (add --hindi if you want it)
"""

import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request

from PySide6.QtCore import QLockFile, QTimer, QDir
from PySide6.QtGui import QAction, QActionGroup, QColor, QDesktopServices, QIcon, QPainter, QPixmap, QRadialGradient
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

import personality

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "mojo.log")
ARGS = os.environ.get("MOJO_ARGS", "--listen --face").split()
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "Mojo"
SETTINGS = os.path.join(HERE, "mojo_settings.json")  # choices made in this menu; ball.py and jarvis.py read it
FOLLOWUP_SECONDS = 3
STATES = [("listening", "Listening"), ("thinking", "Thinking"), ("speaking", "Speaking"), ("idle", "Idle")]
SHAPE_NAMES = {"ball": "Ball", "hologram": "Hologram ball", "crystal": "Crystal", "dodecahedron": "Dodecahedron",
               "gem": "Gem", "constellation": "Constellation"}


def current_personality():
    key = load_settings().get("personality") or personality.DEFAULT
    return key if key in personality.PERSONALITIES else personality.DEFAULT


def switch_look(d, new):
    """Remember the outgoing personality's shape and colours, and put the incoming one's in place."""
    old = d.get("personality") or personality.DEFAULT
    looks = d.get("looks") if isinstance(d.get("looks"), dict) else {}
    looks[old] = {k: d[k] for k in ("shape", "colors") if d.get(k)}
    saved = looks.get(new) or personality.PERSONALITIES[new].get("look") or {}
    for k in ("shape", "colors"):
        if saved.get(k):
            d[k] = saved[k]
        else:
            d.pop(k, None)   # back to ball.py's own default
    d["looks"], d["personality"] = looks, new
    return d


def ball_shape():
    """(shapes to offer, the one in use now) - taken from ball.py."""
    shapes, now = list(SHAPE_NAMES), "ball"
    try:
        import ball
        shapes, now = list(ball.SHAPES), ball.SHAPE
    except Exception:
        pass
    chosen = load_settings().get("shape")
    return shapes, chosen if chosen in shapes else now


def load_settings():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(d):
    tmp = SETTINGS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=2)
    os.replace(tmp, SETTINGS)  # swapped in whole, so the ball never reads a half-written file


def ball_colors():
    """(colour names to offer, the colour each state has now) - taken from ball.py's colour panel."""
    names, now = ["original", "gold", "arc", "emerald", "crimson", "violet", "pink", "white"], {}
    try:
        import ball
        names, now = list(ball.PALETTE), dict(ball.STATE_COLOR)
    except Exception:
        pass
    now.update({k: v for k, v in (load_settings().get("colors") or {}).items() if isinstance(v, str)})
    return names, now


def _python_exe():
    """python.exe (not pythonw) next to us, so jarvis.py has a console to print to; we hide it and log to a file."""
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):
        cand = exe[:-len("pythonw.exe")] + "python.exe"
        if os.path.exists(cand):
            return cand
    return exe


def _pythonw_exe():
    exe = sys.executable
    if exe.lower().endswith("python.exe"):
        cand = exe[:-len("python.exe")] + "pythonw.exe"
        if os.path.exists(cand):
            return cand
    return exe


# ---------------------------------------------------------------- start with Windows (registry, no admin needed)
def startup_enabled():
    if os.name != "nt":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_NAME)
            return True
    except OSError:
        return False


def set_startup(on):
    if os.name != "nt":
        return
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            cmd = f'"{_pythonw_exe()}" "{os.path.join(HERE, "mojo_tray.py")}" --boot'
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except OSError:
                pass


def ollama_up():
    try:
        urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=1.5).read()
        return True
    except Exception:
        return False


def make_icon(color):
    pm = QPixmap(64, 64)
    pm.fill(QColor(0, 0, 0, 0))
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    g = QRadialGradient(32, 32, 28)
    g.setColorAt(0.0, QColor(255, 244, 200))
    g.setColorAt(0.35, color)
    g.setColorAt(1.0, color.darker(260))
    p.setBrush(g)
    p.setPen(QColor(0, 0, 0, 0))
    p.drawEllipse(4, 4, 56, 56)
    p.end()
    return QIcon(pm)


class Tray:
    def __init__(self, app, boot):
        self.app, self.proc, self.paused, self.crashes, self.started_at = app, None, False, 0, 0.0
        self.waiting_for_ollama = boot  # at Windows start, Ollama may still be loading: wait for it
        self.icon_off = make_icon(QColor(110, 110, 110))
        self.set_persona_icon()
        self.tray = QSystemTrayIcon(self.icon_off, app)
        menu = QMenu()
        self.status = QAction(f"{self.label()}: starting...")
        self.status.setEnabled(False)
        self.toggle = QAction("Pause Mojo")
        self.toggle.triggered.connect(self.on_toggle)
        restart = QAction("Restart")
        restart.triggered.connect(self.restart)
        self.persona_menu = QMenu("Personality")
        self.persona_group = QActionGroup(self.persona_menu)
        self.persona_group.setExclusive(True)
        for key, p in personality.PERSONALITIES.items():
            a = self.persona_menu.addAction(p.get("label", key.capitalize()))
            a.setCheckable(True)
            a.setData(key)
            a.setChecked(key == current_personality())
            self.persona_group.addAction(a)
        self.persona_group.triggered.connect(self.on_personality)
        self.shapes = QMenu("Shape")
        self.shape_group = QActionGroup(self.shapes)
        self.shape_group.setExclusive(True)
        shapes, shape_now = ball_shape()
        for sh in shapes:
            a = self.shapes.addAction(SHAPE_NAMES.get(sh, sh.capitalize()))
            a.setCheckable(True)
            a.setData(sh)
            a.setChecked(sh == shape_now)
            self.shape_group.addAction(a)
        self.shape_group.triggered.connect(self.on_shape)
        self.colors = QMenu("Colour")
        self.color_groups = {}
        names, now = ball_colors()
        for key, label in [("all", "Everything")] + STATES:
            sub = self.colors.addMenu(label)
            group = QActionGroup(sub)
            group.setExclusive(True)
            for n in names:
                a = sub.addAction(n.capitalize())
                a.setCheckable(key != "all")
                a.setData((key, n))
                group.addAction(a)
                if key != "all" and now.get(key) == n:
                    a.setChecked(True)
            group.triggered.connect(self.on_color)
            self.color_groups[key] = group
            if key == "all":
                self.colors.addSeparator()
        self.follow = QAction(f"Follow-up listening ({FOLLOWUP_SECONDS}s)")
        self.follow.setCheckable(True)
        self.follow.setChecked(float(load_settings().get("followup_seconds") or 0) > 0)
        self.follow.toggled.connect(self.on_follow)
        log = QAction("Open log")
        log.triggered.connect(lambda: QDesktopServices.openUrl(f"file:///{LOG.replace(os.sep, '/')}"))
        self.auto = QAction("Start with Windows")
        self.auto.setCheckable(True)
        self.auto.setChecked(startup_enabled())
        self.auto.toggled.connect(self.on_auto)
        quit_ = QAction("Quit Mojo")
        quit_.triggered.connect(self.quit)
        for a in (self.status, None, self.toggle, restart, None, self.persona_menu, self.colors, self.shapes, self.follow,
                  None, log, self.auto, None, quit_):
            if a is None:
                menu.addSeparator()
            elif isinstance(a, QMenu):
                menu.addMenu(a)
            else:
                menu.addAction(a)
        self.keep = (restart, log, quit_)  # hold on to these, or Qt drops them from the menu
        self.menu = menu
        self.tray.setContextMenu(menu)
        self.tray.setToolTip(self.label())
        self.tray.show()
        self.timer = QTimer()
        self.timer.timeout.connect(self.poll)
        self.timer.start(1500)
        self.waited_since = time.time()
        self.poll()

    # --- the child process
    def start(self):
        if self.proc and self.proc.poll() is None:
            return
        cmd = [_python_exe(), "-u", os.path.join(HERE, "jarvis.py")] + ARGS
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)  # the group lets us ask it to stop politely
        logf = open(LOG, "a", encoding="utf-8", errors="replace")
        logf.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} starting: {' '.join(cmd)}\n")
        logf.flush()
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        self.proc = subprocess.Popen(cmd, cwd=HERE, stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
                                     creationflags=flags, env=env)
        self.started_at = time.time()

    def stop(self):
        if self.proc and self.proc.poll() is None:
            try:  # ask Mojo to shut down cleanly first (stop speaking, release mic, close the ball)...
                if os.name == "nt":
                    self.proc.send_signal(signal.CTRL_BREAK_EVENT)
                else:
                    self.proc.terminate()
                self.proc.wait(timeout=2.5)
            except Exception:  # ...and only force it if it doesn't leave quickly (Windows won't wait long at shutdown)
                try:
                    self.proc.kill()
                except Exception:
                    pass
        self.proc = None

    def poll(self):
        if self.paused:
            return
        if self.waiting_for_ollama:
            if ollama_up() or time.time() - self.waited_since > 180:
                self.waiting_for_ollama = False
            else:
                self.show(f"{self.label()}: waiting for Ollama...", off=True)
                return
        if self.proc is None or self.proc.poll() is not None:
            if self.proc is not None:  # it died by itself
                self.crashes = self.crashes + 1 if time.time() - self.started_at < 60 else 0
                if self.crashes >= 3:
                    self.paused = True
                    self.proc = None
                    self.toggle.setText("Resume Mojo")
                    self.show(f"{self.label()}: stopped (kept crashing - see log)", off=True)
                    self.tray.showMessage("Mojo", "Mojo keeps crashing on start. Right-click the tray icon > Open log.",
                                          QSystemTrayIcon.Warning, 8000)
                    return
            self.start()
        self.show(f"{self.label()}: running", off=False)

    def show(self, text, off):
        self.status.setText(text)
        self.tray.setIcon(self.icon_off if off else self.icon_on)
        self.tray.setToolTip(text)

    # --- menu actions
    def on_toggle(self):
        if self.paused:
            self.paused, self.crashes = False, 0
            self.toggle.setText("Pause Mojo")
            self.poll()
        else:
            self.paused = True
            self.stop()
            self.toggle.setText("Resume Mojo")
            self.show(f"{self.label()}: paused", off=True)

    def restart(self):
        self.paused, self.crashes = False, 0
        self.toggle.setText("Pause Mojo")
        self.stop()
        self.poll()

    def on_color(self, action):
        key, name = action.data()
        d = load_settings()
        colors = d.get("colors") if isinstance(d.get("colors"), dict) else {}
        for st, _ in STATES:
            if key in ("all", st):
                colors[st] = name
        d["colors"] = colors
        try:
            save_settings(d)  # the ball notices within a second and shows the new colour
        except OSError as e:
            self.tray.showMessage("Mojo", f"Couldn't save the colour: {e}", QSystemTrayIcon.Warning, 6000)
            return
        for st, _ in STATES:  # keep the ticks in the other submenus in step
            for a in self.color_groups[st].actions():
                a.setChecked(a.data()[1] == colors.get(st))

    def label(self):
        return personality.PERSONALITIES[current_personality()].get("label", "Mojo")

    def set_persona_icon(self):
        self.icon_on = make_icon(QColor(*personality.PERSONALITIES[current_personality()].get("icon", (255, 150, 20))))

    def on_personality(self, action):
        new = action.data()
        if new == current_personality():
            return
        try:
            save_settings(switch_look(load_settings(), new))
        except OSError as e:
            self.tray.showMessage("Mojo", f"Couldn't switch personality: {e}", QSystemTrayIcon.Warning, 6000)
            return
        _, shape_now = ball_shape()  # keep the Shape and Colour ticks in step with the new look
        for a in self.shape_group.actions():
            a.setChecked(a.data() == shape_now)
        _, colors = ball_colors()
        for st, _ in STATES:
            for a in self.color_groups[st].actions():
                a.setChecked(a.data()[1] == colors.get(st))
        self.set_persona_icon()
        self.restart()  # the new name, voice and lines take effect when the assistant starts again

    def on_shape(self, action):
        d = load_settings()
        d["shape"] = action.data()
        try:
            save_settings(d)  # the ball notices within a second and shows the new shape
        except OSError as e:
            self.tray.showMessage("Mojo", f"Couldn't save the shape: {e}", QSystemTrayIcon.Warning, 6000)

    def on_follow(self, on):
        d = load_settings()
        d["followup_seconds"] = FOLLOWUP_SECONDS if on else 0
        try:
            save_settings(d)
        except OSError as e:
            self.tray.showMessage("Mojo", f"Couldn't save the setting: {e}", QSystemTrayIcon.Warning, 6000)
            return
        if not self.paused:
            self.restart()  # Mojo reads this when he starts

    def on_auto(self, on):
        try:
            set_startup(on)
        except OSError as e:
            self.tray.showMessage("Mojo", f"Couldn't change startup setting: {e}", QSystemTrayIcon.Warning, 6000)

    def quit(self):
        self.stop()
        self.tray.hide()
        self.app.quit()


def warm_up_gpu(wait_seconds=240):
    """As soon as the tray starts (it runs at Windows start-up), wait for Ollama and load the model into VRAM,
    so Mojo's first answer doesn't pay the loading time. Same model and context size as jarvis.py."""
    model = os.environ.get("JARVIS_MODEL", "gemma4:12b")
    ctx = int(os.environ.get("JARVIS_CTX", "16384"))
    keep = os.environ.get("JARVIS_KEEP_ALIVE", "-1")
    keep = int(keep) if keep.lstrip("-").isdigit() else keep
    for _ in range(wait_seconds // 2):
        try:
            urllib.request.urlopen("http://localhost:11434/api/tags", timeout=2).read()
            break
        except Exception:
            time.sleep(2)
    else:
        return
    try:
        body = json.dumps({"model": model, "prompt": "", "keep_alive": keep, "options": {"num_ctx": ctx}}).encode()
        req = urllib.request.Request("http://localhost:11434/api/generate", body, {"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=300).read()
    except Exception:
        pass


def main():
    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    lock = QLockFile(os.path.join(QDir.tempPath(), "mojo_tray.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        return  # already running: one Mojo is enough
    if not QSystemTrayIcon.isSystemTrayAvailable():
        print("No system tray found on this system.")
        return
    threading.Thread(target=warm_up_gpu, daemon=True).start()
    tray = Tray(app, boot="--boot" in sys.argv)
    app.aboutToQuit.connect(tray.stop)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
