"""
Is a game running right now? (Windows). Used by jarvis.py to stop listening and free the GPU while you play.

It counts as a game when any of these is true:
  * a program is running from a Steam library folder (...\\steamapps\\common\\...)
  * a program from your own list is running:   JARVIS_GAME_EXES="VALORANT-Win64-Shipping.exe,eldenring.exe"
    (Fortnite is already on the list)
  * Windows reports a full-screen DirectX app (the same signal Windows uses to hold back notifications)

Things from Steam that are not games are ignored (Wallpaper Engine, Blender and so on), by program name and by
folder, so every helper process of those apps is skipped too. Add more with
    JARVIS_GAME_IGNORE="krita.exe,someapp.exe"          (program names)
    JARVIS_GAME_IGNORE_DIRS="wallpaper_engine,krita"    (any part of the folder path)
Needs:  pip install psutil   (without it only the full-screen check and your own list can work)
"""

import ctypes
import os
import sys

# non-Steam games that are counted with no setup (add your own with JARVIS_GAME_EXES)
BUILTIN_EXES = {"fortniteclient-win64-shipping.exe"}
EXTRA_EXES = BUILTIN_EXES | {n.strip().lower() for n in os.environ.get("JARVIS_GAME_EXES", "").split(",") if n.strip()}
IGNORE = {
    "wallpaper32.exe", "wallpaper64.exe", "wallpaperservice32.exe", "webwallpaper32.exe",  # Wallpaper Engine
    "blender.exe", "blender-launcher.exe", "aseprite.exe", "krita.exe", "obs64.exe",
    "steamwebhelper.exe", "steam.exe", "gameoverlayui.exe", "crashhandler.exe", "crashhandler64.exe",
    "unitycrashhandler64.exe", "unitycrashhandler32.exe", "vc_redist.x64.exe", "dxsetup.exe",
} | {n.strip().lower() for n in os.environ.get("JARVIS_GAME_IGNORE", "").split(",") if n.strip()}

# a program living in a folder whose path contains one of these is never a game (covers ui32.exe, launcher.exe, helpers...)
IGNORE_DIRS = {"wallpaper_engine", "wallpaper engine", "wallpaperengine", "\\blender foundation\\", "\\obs-studio\\"} | {
    n.strip().lower() for n in os.environ.get("JARVIS_GAME_IGNORE_DIRS", "").split(",") if n.strip()}
# when the "full-screen game" signal is on but THIS is what you're looking at, it isn't a game
SHELL_FOREGROUND = {"explorer.exe", "searchhost.exe", "searchapp.exe", "startmenuexperiencehost.exe", "shellexperiencehost.exe",
                    "applicationframehost.exe", "textinputhost.exe", "lockapp.exe"}

_warned = [False]


def _ignored_path(exe: str) -> bool:
    return any(d in exe for d in IGNORE_DIRS)


def _foreground_process():
    """(name, exe) of the program in front, lower-cased, or None."""
    if sys.platform != "win32":
        return None
    try:
        import psutil
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        pid = ctypes.c_ulong(0)
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        p = psutil.Process(pid.value)
        return (p.name() or "").lower(), (p.exe() or "").lower().replace("/", "\\")
    except Exception:
        return None


def _fullscreen_directx() -> bool:
    """True when Windows says a full-screen DirectX app (a game) is running."""
    if sys.platform != "win32":
        return False
    try:
        state = ctypes.c_int(0)
        if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) != 0:
            return False
        return state.value == 3  # QUNS_RUNNING_D3D_FULL_SCREEN
    except Exception:
        return False


def detect():
    """Name of the game that seems to be running, or None."""
    try:
        import psutil
    except ImportError:
        psutil = None
        if not _warned[0]:
            _warned[0] = True
            print("  [game mode] install psutil (pip install psutil) so Steam games can be detected")
    if psutil:
        for proc in psutil.process_iter(["name", "exe"]):
            try:
                name = (proc.info.get("name") or "").lower()
                exe = (proc.info.get("exe") or "").lower().replace("/", "\\")
            except Exception:
                continue
            if not name or name in IGNORE or _ignored_path(exe):
                continue
            if name in EXTRA_EXES or "\\steamapps\\common\\" in exe:
                return os.path.splitext(proc.info.get("name") or name)[0]
    if _fullscreen_directx():
        fg = _foreground_process()
        if fg and (fg[0] in IGNORE or fg[0] in SHELL_FOREGROUND or _ignored_path(fg[1])):
            return None  # Windows says "full-screen", but you're looking at the desktop or a wallpaper: not a game
        return "a full-screen game"
    return None
