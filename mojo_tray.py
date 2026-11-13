"""
Mojo in the system tray: starts with Windows, runs hidden (no terminal window), controlled from the tray icon.

    python mojo_tray.py                 # start it now (an orange dot appears in the tray, near the clock)
    right-click the dot  ->  Pause / Resume / Restart / Open log / Start with Windows / Quit

Pause stops Mojo completely (microphone and GPU are released); Resume brings him back.
Game mode still works by itself when running: Mojo sleeps while you play and wakes when you stop.

Needs the same things as jarvis.py (PySide6 is already installed for the ball).
Settings (environment variables, optional):
    MOJO_ARGS     what to start jarvis.py with, default "--listen --face"   (add --hindi if you want it)
"""

import os
import signal
import subprocess
import sys
import time
import urllib.request

from PySide6.QtCore import QLockFile, QTimer, QDir
from PySide6.QtGui import QAction, QColor, QDesktopServices, QIcon, QPainter, QPixmap, QRadialGradient
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "mojo.log")
ARGS = os.environ.get("MOJO_ARGS", "--listen --face").split()
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "Mojo"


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
        self.icon_on = make_icon(QColor(255, 150, 20))
        self.icon_off = make_icon(QColor(110, 110, 110))
        self.tray = QSystemTrayIcon(self.icon_off, app)
        menu = QMenu()
        self.status = QAction("Mojo: starting...")
        self.status.setEnabled(False)
        self.toggle = QAction("Pause Mojo")
        self.toggle.triggered.connect(self.on_toggle)
        restart = QAction("Restart")
        restart.triggered.connect(self.restart)
        log = QAction("Open log")
        log.triggered.connect(lambda: QDesktopServices.openUrl(f"file:///{LOG.replace(os.sep, '/')}"))
        self.auto = QAction("Start with Windows")
        self.auto.setCheckable(True)
        self.auto.setChecked(startup_enabled())
        self.auto.toggled.connect(self.on_auto)
        quit_ = QAction("Quit Mojo")
        quit_.triggered.connect(self.quit)
        for a in (self.status, None, self.toggle, restart, log, self.auto, None, quit_):
            menu.addSeparator() if a is None else menu.addAction(a)
        self.menu = menu
        self.tray.setContextMenu(menu)
        self.tray.setToolTip("Mojo")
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
                self.show("Mojo: waiting for Ollama...", off=True)
                return
        if self.proc is None or self.proc.poll() is not None:
            if self.proc is not None:  # it died by itself
                self.crashes = self.crashes + 1 if time.time() - self.started_at < 60 else 0
                if self.crashes >= 3:
                    self.paused = True
                    self.proc = None
                    self.toggle.setText("Resume Mojo")
                    self.show("Mojo: stopped (kept crashing - see log)", off=True)
                    self.tray.showMessage("Mojo", "Mojo keeps crashing on start. Right-click the tray icon > Open log.",
                                          QSystemTrayIcon.Warning, 8000)
                    return
            self.start()
        self.show("Mojo: running", off=False)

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
            self.show("Mojo: paused", off=True)

    def restart(self):
        self.paused, self.crashes = False, 0
        self.toggle.setText("Pause Mojo")
        self.stop()
        self.poll()

    def on_auto(self, on):
        try:
            set_startup(on)
        except OSError as e:
            self.tray.showMessage("Mojo", f"Couldn't change startup setting: {e}", QSystemTrayIcon.Warning, 6000)

    def quit(self):
        self.stop()
        self.tray.hide()
        self.app.quit()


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
    tray = Tray(app, boot="--boot" in sys.argv)
    app.aboutToQuit.connect(tray.stop)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
