"""
Is a game running right now? (Windows). Used by jarvis.py to stop listening and free the GPU while you play.

It counts as a game when any of these is true:
  * a program is running from a Steam library folder (...\\steamapps\\common\\...)
  * a program from your own list is running:   JARVIS_GAME_EXES="VALORANT-Win64-Shipping.exe,eldenring.exe"
  * Windows reports a full-screen DirectX app (the same signal Windows uses to hold back notifications)

Things from Steam that are not games are ignored (Wallpaper Engine, Blender and so on). Add more with
    JARVIS_GAME_IGNORE="krita.exe,someapp.exe"
Needs:  pip install psutil   (without it only the full-screen check and your own list can work)
"""

import ctypes
import os
import sys

EXTRA_EXES = {n.strip().lower() for n in os.environ.get("JARVIS_GAME_EXES", "").split(",") if n.strip()}
IGNORE = {
    "wallpaper32.exe", "wallpaper64.exe", "wallpaperservice32.exe", "webwallpaper32.exe",  # Wallpaper Engine
    "blender.exe", "blender-launcher.exe", "aseprite.exe", "krita.exe", "obs64.exe",
    "steamwebhelper.exe", "steam.exe", "gameoverlayui.exe", "crashhandler.exe", "crashhandler64.exe",
    "unitycrashhandler64.exe", "unitycrashhandler32.exe", "vc_redist.x64.exe", "dxsetup.exe",
} | {n.strip().lower() for n in os.environ.get("JARVIS_GAME_IGNORE", "").split(",") if n.strip()}

_warned = [False]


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
            if not name or name in IGNORE:
                continue
            if name in EXTRA_EXES or "\\steamapps\\common\\" in exe:
                return os.path.splitext(proc.info.get("name") or name)[0]
    if _fullscreen_directx():
        return "a full-screen game"
    return None
