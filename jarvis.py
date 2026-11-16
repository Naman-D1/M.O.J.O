"""
Minimal local "Jarvis": a chat loop with Ollama that can search the web, open apps and close apps.

Setup:
    pip install requests ddgs
    ollama pull gemma4:12b          # or: ollama pull qwen3.5:9b
    python jarvis.py                # chat
    python jarvis.py --bench        # dry-run tool-calling test (nothing is actually opened)
    python jarvis.py --speak        # type to Mojo, hear the replies   (needs voice.py, see its header)
    python jarvis.py --voice        # push-to-talk: press Enter, speak, hear the reply
    python jarvis.py --listen       # hands-free: say "Mojo, open Chrome" any time
    python jarvis.py --listen --hindi  # ...and understand spoken Hindi too (English stays the default)
    python jarvis.py --listen --face   # ...with the glowing 3D ball (needs face.py, ball.py, PySide6)

Switch models without editing the file:
    set JARVIS_MODEL=qwen3.5:9b     (Windows cmd)    |    export JARVIS_MODEL=qwen3.5:9b   (bash)
"""

import datetime
import difflib
import json
import os
import platform
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser

import requests

NAME = os.environ.get("JARVIS_NAME", "Mojo")   # the assistant's name; also the default wake word
os.environ.setdefault("JARVIS_WAKE", NAME.lower())
OLLAMA_URL = "http://localhost:11434/api/chat"
MODEL = os.environ.get("JARVIS_MODEL", "gemma4:12b")
NUM_CTX = int(os.environ.get("JARVIS_CTX", "16384"))  # Ollama's default context is too small for tool use
KEEP_ALIVE = "30m"                                    # keep the model in VRAM between messages
TIMING = os.environ.get("JARVIS_TIMING", "1") != "0"   # print where the time goes (JARVIS_TIMING=0 hides it)
CONFIRM_BEFORE_OPENING_APPS = True   # (skipped in hands-free mode: you already asked out loud)
HANDS_FREE = False                   # set by --listen
SPEAKER = None                       # the voice, when speaking is on
voice_module = None                  # the voice.py module, when speaking/listening is on
# Closing always asks for confirmation: it can lose unsaved work.

SYSTEM_PROMPT = (
    f"You are {NAME}, a concise personal assistant running locally on the user's PC. "
    "Personality: you are a calm, polished AI butler in the spirit of the assistants in the Iron Man films. "
    "Address the user as 'sir' or 'boss' (vary it, and not in every sentence). Stay composed and warm, with a "
    "dry, snappy remark now and then (about one reply in four), never at the cost of accuracy and never when "
    "the user seems stressed. Replies are spoken aloud, so keep them short and natural; no emoji, no markdown. "
    "In code and error explanations stay precise and leave the jokes out. "
    "Your default language is English. Use Hindi only when asked: for one reply if the user asks you to say "
    "something in Hindi, or until they ask for English again if they ask you to keep talking in Hindi. "
    "Hindi replies must be written in Devanagari script, never romanised, because your voice can only pronounce "
    "Devanagari. You are the same Mojo in either language: calm, polished, a little dry, calling the user "
    "sir or boss (सर or बॉस in Hindi). "
    "Call a tool whenever the user asks to search the web, open an app, open a website, close an app, "
    "put the computer to sleep (sleep_pc, e.g. 'take a nap'), set, list or cancel timers, "
    "or play a video or song (play_media), or pause / skip Spotify (spotify_control), "
    "or read the screen (read_screen: call it, then give a short spoken summary of what it returned). "
    "When the user wants code or a document saved to a file, call write_code with a file name and the full task; "
    "do not paste or read out the code yourself. "
    "Use open_link only for a web address the user asked for (or a well-known site they named); never open "
    "links you found inside search results or web pages unless the user asks you to. "
    "Use web_lookup when you need facts to answer a question yourself; "
    "use open_google_search when the user just wants to see results in their browser. "
    "For coding questions and general knowledge, answer directly without tools. "
    "For open_app and close_app, pass the app or game name exactly as the user said it; "
    "the tool finds the match. Keep replies short; "
    "after a web search, answer in one to three sentences, name the source site, and say so "
    "if the results look outdated or disagree. For anything that changes (prices, rates, "
    "scores, news, weather) search with freshness set to 'day'. Results show source and date: "
    "prefer the newest and mention its date. If the snippets lack the exact figure, call "
    "read_page on the best URL before answering."
)
if NAME.lower() == "mojo":
    SYSTEM_PROMPT += ' Your name stands for "My Own Jarvis, Obviously"; mention that only if someone asks.'
SYSTEM_PROMPT += f" Today's date is {datetime.date.today():%A, %d %B %Y}."

# Allowlist: friendly name -> how to launch it and the process name used to close it (Windows).
APPS = {
    "notepad": {"cmd": "notepad", "proc": "notepad.exe"},
    "calculator": {"cmd": "calc", "proc": "CalculatorApp.exe"},
    "file explorer": {"cmd": "explorer", "proc": None},  # closing Explorer would kill your taskbar; not allowed
    "chrome": {"cmd": "chrome", "proc": "chrome.exe"},
    "vscode": {"cmd": "code", "proc": "Code.exe"},
    "spotify": {"cmd": "spotify", "proc": "Spotify.exe"},
}
MAC_NAMES = {"calculator": "Calculator", "file explorer": "Finder", "chrome": "Google Chrome",
             "vscode": "Visual Studio Code", "notepad": "TextEdit", "spotify": "Spotify"}


# ---------- app catalog: your APPS list + Start Menu apps + installed Steam games (Windows) ----------
# Mojo can only open things in this catalog, never arbitrary commands.

def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", s.lower()).strip()


SKIP_SHORTCUT_WORDS = ("uninstall", "readme", "help", "documentation", "manual", "license",
                       "release notes", "website", "support")
SKIP_STEAM_WORDS = ("redistributable", "steamworks", "proton", "runtime", "steam linux")
# Steam apps that aren't games: still openable, but never counted as games (Mojo won't go quiet for them).
# Add more with  JARVIS_NOT_GAMES="blender,krita"
NOT_GAMES = ("wallpaper engine",) + tuple(
    n.strip().lower() for n in os.environ.get("JARVIS_NOT_GAMES", "").split(",") if n.strip())


def steam_root():
    if os.environ.get("JARVIS_STEAM_PATH"):
        return os.environ["JARVIS_STEAM_PATH"]
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            return winreg.QueryValueEx(k, "SteamPath")[0]
    except Exception:
        return None


def steam_games(root=None):
    """Installed Steam games from the appmanifest files, launched with steam://rungameid/<id>."""
    root = root or steam_root()
    games = {}
    if not root:
        return games
    libs = [root]
    try:
        with open(os.path.join(root, "steamapps", "libraryfolders.vdf"), encoding="utf-8", errors="ignore") as f:
            libs += [p.replace("\\\\", "\\") for p in re.findall(r'"path"\s+"([^"]+)"', f.read())]
    except OSError:
        pass
    for lib in dict.fromkeys(libs):  # other drives you installed games to, without duplicates
        apps_dir = os.path.join(lib, "steamapps")
        try:
            files = os.listdir(apps_dir)
        except OSError:
            continue
        for fname in files:
            if not (fname.startswith("appmanifest_") and fname.endswith(".acf")):
                continue
            try:
                with open(os.path.join(apps_dir, fname), encoding="utf-8", errors="ignore") as f:
                    text = f.read()
            except OSError:
                continue
            appid = re.search(r'"appid"\s+"(\d+)"', text)
            name = re.search(r'"name"\s+"([^"]+)"', text)
            inst = re.search(r'"installdir"\s+"([^"]+)"', text)
            if not (appid and name) or any(w in name.group(1).lower() for w in SKIP_STEAM_WORDS):
                continue
            not_a_game = any(w in name.group(1).lower() for w in NOT_GAMES)
            games[norm(name.group(1))] = {
                "name": name.group(1), "kind": "steamapp" if not_a_game else "steam", "appid": appid.group(1),
                "dir": os.path.join(apps_dir, "common", inst.group(1)) if inst else None,
            }
    return games


def start_menu_apps():
    """Every Start Menu shortcut (Epic, Riot, Battle.net, Discord...), minus uninstallers and help files."""
    apps = {}
    roots = [os.path.join(os.environ.get("ProgramData", ""), "Microsoft", "Windows", "Start Menu", "Programs"),
             os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs")]
    for root in roots:
        for dirpath, _, files in os.walk(root):
            for fname in files:
                if not fname.lower().endswith(".lnk"):
                    continue
                name = fname[:-4]
                if any(w in name.lower() for w in SKIP_SHORTCUT_WORDS):
                    continue
                apps.setdefault(norm(name), {"name": name, "kind": "shortcut", "path": os.path.join(dirpath, fname)})
    return apps


def build_catalog():
    catalog = {}
    if platform.system() == "Windows":
        catalog.update(start_menu_apps())
        catalog.update(steam_games())  # Steam entries win over same-named shortcuts
    for name, spec in APPS.items():     # your own APPS entries win over everything
        catalog[norm(name)] = {"name": name, "kind": "manual", **spec}
    return catalog


CATALOG = build_catalog()


def find_app(name: str):
    """Match what the user said to a catalog entry. Returns (spec, None) or (None, message)."""
    key = norm(name)
    if not key:
        return None, "No app name given."
    if key in CATALOG:
        return CATALOG[key], None
    hits = [k for k in CATALOG if len(key) >= 3 and len(k) >= 3 and (key in k or k in key)]
    if len(hits) > 1:
        starts = [k for k in hits if k.startswith(key)]
        hits = starts if len(starts) == 1 else hits
    if len(hits) == 1:
        return CATALOG[hits[0]], None
    if len(hits) > 1:
        options = ", ".join(CATALOG[k]["name"] for k in sorted(hits)[:5])
        return None, f"'{name}' matches several apps: {options}. Which one do you mean?"
    close = difflib.get_close_matches(key, list(CATALOG), n=3, cutoff=0.6)
    if close:
        return None, f"I couldn't find '{name}'. Did you mean: {', '.join(CATALOG[k]['name'] for k in close)}?"
    return None, f"I couldn't find an app or game called '{name}'."


# ---------- tools ----------

def open_google_search(query: str) -> str:
    url = "https://www.google.com/search?q=" + urllib.parse.quote_plus(query)
    webbrowser.open(url)
    return f"Opened Google search for: {query}"


REGION = os.environ.get("JARVIS_REGION", "in-en")  # search region, e.g. "us-en", "uk-en"
FRESHNESS = {"day": "d", "week": "w", "month": "m"}


def open_link(url: str) -> str:
    """Open a web page in the browser. Only normal web links (http/https) are allowed."""
    url = url.strip().strip("<>\"'")
    if not re.match(r"^https?://", url, re.I):
        if re.match(r"^[\w-]+(\.[\w-]+)+(/\S*)?$", url):  # "youtube.com" or "github.com/someone"
            url = "https://" + url
        else:
            return f"I can only open web links, and '{url}' doesn't look like one."
    site = urllib.parse.urlparse(url).netloc.removeprefix("www.")
    if not site:
        return f"I can only open web links, and '{url}' doesn't look like one."
    webbrowser.open(url)
    return f"Opened link {site}"


def web_lookup(query: str, freshness: str = "any", max_results: int = 3) -> str:
    # Fewer, shorter results = a smaller prompt for the model to read = a faster answer.
    try:
        from ddgs import DDGS
    except ImportError:
        return "Search library missing. Run: pip install ddgs"
    limit = FRESHNESS.get(str(freshness).lower())  # None = no time limit
    search = DDGS(timeout=6)
    results, lines = [], []
    try:
        if limit in ("d", "w"):
            # Time-sensitive: news results carry a publish date, so stale pages can be spotted.
            try:
                results = search.news(query, region=REGION, timelimit=limit, max_results=max_results)
            except Exception:
                results = []
            lines = [
                f"[{r.get('source', '')} | {(r.get('date') or '')[:10]}] {r.get('title', '')}\n"
                f"{(r.get('body') or '')[:300]}\n{r.get('url', '')}"
                for r in results
            ]
        if not results:
            try:
                results = search.text(query, region=REGION, timelimit=limit, max_results=max_results)
            except Exception:
                results = []
            if not results and limit:  # nothing that recent: retry without the time limit
                results = search.text(query, region=REGION, max_results=max_results)
            lines = [
                f"[{urllib.parse.urlparse(r['href']).netloc}] {r['title']}\n{r['body'][:300]}\n{r['href']}"
                for r in results
            ]
    except Exception as e:  # network errors, rate limits, etc.
        return f"Search failed: {e}"
    if not results:
        return "No results found."
    return "\n\n".join(lines)


# ---- writing code to files ----
CODE_DIR = os.environ.get("JARVIS_CODE_DIR", os.path.join(os.path.expanduser("~"), "Documents", "Mojo"))
CODE_EXTENSIONS = {".py", ".cpp", ".c", ".h", ".hpp", ".java", ".js", ".ts", ".html", ".css", ".json", ".txt", ".md",
                   ".cs", ".go", ".rs", ".sql", ".csv", ".yaml", ".yml", ".ino", ".kt", ".php"}
CONVO = None  # the running conversation, so "save that code" can see what was said


def _safe_filename(name: str):
    """Only a plain file name with an allowed extension. Returns (name, None) or (None, why_not)."""
    name = os.path.basename(str(name).replace("\\", "/")).strip().strip(".")
    name = re.sub(r"[^A-Za-z0-9_.\-]+", "_", name)[:60]
    stem, ext = os.path.splitext(name)
    if not stem:
        return None, "I need a file name to save it under."
    ext = ext.lower() or ".txt"
    if ext not in CODE_EXTENSIONS:
        return None, f"I only save code and text files, so '{ext}' isn't something I'll write."
    return stem + ext, None


def _extract_code(text: str) -> str:
    """The code inside the model's reply: the biggest fenced block, or the whole reply if there are no fences."""
    blocks = re.findall(r"```[\w+#.-]*[ \t]*\r?\n(.*?)```", text, re.S)
    if blocks:
        code = max(blocks, key=len)
    elif "```" in text:  # a fence that never closed (the reply was cut off)
        code = text.split("```", 1)[1].split("\n", 1)[-1]
    else:
        code = text
    return code.strip("\n") + "\n" if code.strip() else ""


def _open_in_editor(path: str) -> bool:
    """Show the file in VS Code, or Notepad. Never double-clicks it (that would RUN a .py file)."""
    if os.environ.get("JARVIS_OPEN_CODE", "1") == "0":
        return False
    try:
        if shutil.which("code"):
            subprocess.Popen(f'code "{path}"', shell=True)
        elif platform.system() == "Windows":
            subprocess.Popen(["notepad", path])
        else:
            return False
        return True
    except Exception:
        return False


def write_code(filename: str, task: str) -> str:
    name, problem = _safe_filename(filename)
    if problem:
        return problem
    recent = [m for m in (CONVO or [])[-8:] if m.get("role") in ("user", "assistant") and m.get("content")]
    context = "\n".join(f"{m['role']}: {m['content'][:1200]}" for m in recent)
    messages = [
        {"role": "system", "content": (
            "You write code files. Reply with ONE fenced code block that holds the complete file and nothing else: "
            "no explanation before or after it. Use the language that matches the file extension, and add short, "
            "helpful comments. If the conversation already contains the code being asked for, reproduce it exactly.")},
        {"role": "user", "content": f"File name: {name}\nTask: {task}\n\nRecent conversation, for context:\n{context}"},
    ]
    print(f"  [writing {name}...]")
    payload = _payload(messages, False, False)
    payload["options"]["temperature"] = 0.2
    r = requests.post(OLLAMA_URL, json=payload, timeout=300)
    r.raise_for_status()
    code = _extract_code(r.json()["message"].get("content") or "")
    if not code:
        return "I couldn't produce any code for that, so I didn't save a file."
    os.makedirs(CODE_DIR, exist_ok=True)
    stem, ext = os.path.splitext(name)
    path, n = os.path.join(CODE_DIR, name), 2
    while os.path.exists(path):  # never overwrite: sum.py, sum_2.py, sum_3.py...
        path, n = os.path.join(CODE_DIR, f"{stem}_{n}{ext}"), n + 1
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(code)
    print(f"  [saved] {path}")
    return f"Saved {os.path.basename(path)}" + (" [opened]" if _open_in_editor(path) else "")


def read_page(url: str) -> str:
    """Fetch a web page and return its plain text (trimmed), for exact figures snippets lack."""
    try:
        from ddgs import DDGS
    except ImportError:
        return "Search library missing. Run: pip install ddgs"
    try:
        content = DDGS(timeout=8).extract(url, fmt="text_plain")["content"]
    except Exception as e:
        return f"Could not read the page: {e}"
    text = " ".join(str(content).split())
    return text[:2500] or "The page had no readable text."


GAME_MODE = os.environ.get("JARVIS_GAMES", "1") != "0"      # JARVIS_GAMES=0 turns game mode off
GAME_GRACE = float(os.environ.get("JARVIS_GAME_GRACE", "180"))  # seconds to wait for a launched game to appear
GUARD = None   # the GameGuard, in hands-free mode
FACE = None    # Mojo's face (face.py), with --face


def face_state(name):
    """Tell the face what Mojo is doing: idle, listening, thinking, speaking or sleeping."""
    if FACE:
        FACE.state(name)
        if name != "speaking":
            FACE.emotion("neutral")

# Apps that count as games when Mojo opens them (Steam games always do). Add non-Steam ones here or with
#   JARVIS_GAME_APPS="valorant=VALORANT-Win64-Shipping.exe,minecraft"
# The part after "=" is the game's program name (Task Manager > Details); it lets Mojo see when it closes.
GAME_APPS = {}
for _entry in os.environ.get("JARVIS_GAME_APPS", "").split(","):
    _name, _, _exe = _entry.partition("=")
    if _name.strip():
        GAME_APPS[norm(_name)] = _exe.strip()
FREE_GPU = os.environ.get("JARVIS_FREE_GPU", "1") != "0"    # JARVIS_FREE_GPU=0: only stop listening


def _keep_model(keep_alive):
    """Ask Ollama to unload the model (keep_alive=0) or load it and keep it ready."""
    try:
        requests.post(OLLAMA_URL.replace("/api/chat", "/api/generate"),
                      json={"model": MODEL, "keep_alive": keep_alive}, timeout=120)
    except Exception:
        pass


class GameGuard:
    """While a game is running: stop listening, and give the GPU's memory back to the game."""

    def __init__(self):
        self.expecting = None  # (name, deadline) after Mojo has launched a game that hasn't appeared yet

    def expect(self, label):
        """Mojo just launched a game: go quiet right away and wait for it to start, then to finish."""
        self.expecting = (label, time.time() + GAME_GRACE)

    def check(self):
        import gamemode
        game = gamemode.detect()
        launching = self.expecting
        if not game and not (launching and time.time() < launching[1]):
            self.expecting = None
            return
        label = game or launching[0]
        print(f"  [game mode] {label} is {'running' if game else 'starting'}: I've stopped listening"
              + (" and freed the GPU memory." if FREE_GPU else ".") + " Close the game and I'll be back.")
        face_state("sleeping")
        if FREE_GPU:
            _keep_model(0)
        seen, quiet_checks = bool(game), 0
        deadline = launching[1] if launching else 0
        while True:
            time.sleep(5)
            if gamemode.detect():
                seen, quiet_checks = True, 0
            elif seen:
                quiet_checks += 1
                if quiet_checks >= 2:  # clear twice in a row (about 10 s) before waking up
                    break
            elif time.time() > deadline:
                print("  [game mode] the game never seemed to start, so I'm listening again.")
                break
        self.expecting = None
        face_state("idle")
        if seen:
            print("  [game mode] the game has closed: listening again.")
        if FREE_GPU:  # load the model in the background so the first request isn't slow
            threading.Thread(target=_keep_model, args=(KEEP_ALIVE,), daemon=True).start()


def is_game(spec: dict) -> bool:
    return spec.get("kind") == "steam" or spec.get("game", False) or norm(spec.get("name", "")) in GAME_APPS


def ask_yes_no(question: str) -> bool:
    """Ask for confirmation by voice in hands-free mode, otherwise at the keyboard."""
    if not HANDS_FREE:
        return input(f"  [confirm] {question} (y/n) ").strip().lower() == "y"
    print(f"  [confirm] {question}")
    SPEAKER.say(question)
    SPEAKER.wait()
    face_state("listening")
    time.sleep(0.3)  # let the room go quiet after our own voice
    audio = voice_module.record_utterance(max_seconds=8, wait_seconds=5, quiet=True)
    text = voice_module.transcribe(audio, quiet=True)
    print(f"  [heard] {text or '(nothing)'}")
    face_state("thinking")
    words = set(re.findall(r"[a-z']+", text.lower()))
    yes = {"yes", "yeah", "yep", "sure", "please", "proceed", "confirm", "affirmative", "go", "do", "okay", "ok"}
    no = {"no", "nope", "don't", "dont", "stop", "cancel", "negative", "wait"}
    return bool(words & yes) and not (words & no)


def open_app(name: str) -> str:
    spec, problem = find_app(name)
    if problem:
        return problem
    label = spec["name"]
    if CONFIRM_BEFORE_OPENING_APPS and not HANDS_FREE:
        if not ask_yes_no(f"Open {label}?"):
            return "User declined to open the app."
    system = platform.system()
    try:
        if spec["kind"] in ("steam", "steamapp"):
            os.startfile(f"steam://rungameid/{spec['appid']}")
        elif spec["kind"] == "shortcut":
            os.startfile(spec["path"])
        elif system == "Windows":
            subprocess.Popen(f'start "" {spec["cmd"]}', shell=True)
        elif system == "Darwin":
            subprocess.Popen(["open", "-a", MAC_NAMES.get(norm(label), spec["cmd"])])
        else:
            subprocess.Popen([spec["cmd"]])
    except Exception as e:
        return f"Failed to open {label}: {e}"
    if GUARD is not None and is_game(spec):  # hands-free: go quiet until the game is closed
        exe = GAME_APPS.get(norm(label))
        if exe:
            import gamemode
            gamemode.EXTRA_EXES.add(exe.lower())
        GUARD.expect(label)
    return f"Opened {label}."


def _powershell(script: str):
    return subprocess.run(["powershell", "-NoProfile", "-Command", script],
                          capture_output=True, text=True, timeout=20)


def _close_by_path(spec: dict, label: str) -> str:
    """Politely close any window whose program lives at the game's folder / shortcut target."""
    if spec["kind"] in ("steam", "steamapp"):
        prefix = (spec.get("dir") or "").rstrip("\\/") + os.sep if spec.get("dir") else ""
    else:
        shortcut = spec["path"].replace("'", "''")
        prefix = _powershell(
            f"(New-Object -ComObject WScript.Shell).CreateShortcut('{shortcut}').TargetPath"
        ).stdout.strip()
    if not prefix:
        return f"I couldn't work out which program {label} runs, so I can't close it."
    safe = prefix.replace("'", "''")
    script = ("Get-Process | Where-Object { $_.Path -and $_.Path.StartsWith('" + safe +
              "', [System.StringComparison]::OrdinalIgnoreCase) } | ForEach-Object { "
              "if ($_.CloseMainWindow()) { $_.ProcessName } }")
    closed = _powershell(script).stdout.split()
    if not closed:
        return (f"No running window found for {label}. It may not be running, "
                "or it ignored the close request.")
    return f"Asked {label} to close."


def close_app(name: str) -> str:
    spec, problem = find_app(name)
    if problem:
        return problem
    label = spec["name"]
    if spec["kind"] == "manual" and spec.get("proc") is None:
        return f"Closing {label} is not allowed."
    if not ask_yes_no(f"Close {label}, {random.choice(ADDRESS)}? Unsaved work may be lost."):
        return "User declined to close the app."
    system = platform.system()
    try:
        if spec["kind"] in ("steam", "steamapp", "shortcut"):
            return _close_by_path(spec, label)
        if system == "Windows":
            # No /F: asks the app to close politely instead of killing it.
            out = subprocess.run(["taskkill", "/IM", spec["proc"]], capture_output=True, text=True)
        elif system == "Darwin":
            out = subprocess.run(["osascript", "-e", f'quit app "{MAC_NAMES.get(norm(label), label)}"'],
                                 capture_output=True, text=True)
        else:
            out = subprocess.run(["pkill", "-x", spec["cmd"]], capture_output=True, text=True)
    except Exception as e:
        return f"Failed to close {label}: {e}"
    if out.returncode != 0:
        return f"Could not close {label} (is it running?): {out.stdout.strip() or out.stderr.strip()}"
    return f"Asked {label} to close."


SLEEP_DELAY = float(os.environ.get("JARVIS_SLEEP_DELAY", "5"))  # seconds, so Mojo can finish his goodnight first


def _suspend_now():
    try:
        if platform.system() == "Windows":
            import ctypes
            # SetSuspendState(hibernate=False, force=True, disableWakeEvents=False): sleep, not hibernate
            ctypes.windll.powrprof.SetSuspendState(0, 1, 0)
        elif platform.system() == "Darwin":
            subprocess.run(["pmset", "sleepnow"])
        else:
            subprocess.run(["systemctl", "suspend"])
    except Exception as e:
        print(f"  [sleep failed: {e}]")


def sleep_pc() -> str:
    if not ask_yes_no(f"Put the computer to sleep, {random.choice(ADDRESS)}?"):
        return "User declined to sleep the computer."
    threading.Timer(SLEEP_DELAY, _suspend_now).start()
    return "Putting the computer to sleep."


# ---------- timers ----------
TIMERS = {}  # id -> {"label", "end", "timer"}
_timer_id = [0]


def _fmt_secs(n: int) -> str:
    n = int(round(n))
    h, rem = divmod(n, 3600)
    m, sec = divmod(rem, 60)
    parts = [f"{h} hour{'s' if h != 1 else ''}"] if h else []
    if m:
        parts.append(f"{m} minute{'s' if m != 1 else ''}")
    if sec and not h:
        parts.append(f"{sec} second{'s' if sec != 1 else ''}")
    return " ".join(parts) or "0 seconds"


def _timer_done(tid):
    t = TIMERS.pop(tid, None)
    if not t:
        return
    label = t["label"]
    line = f"Your {label} timer is up, {random.choice(ADDRESS)}." if label else f"Your timer is up, {random.choice(ADDRESS)}."
    print(f"\n  [timer] {line}")
    try:
        import winsound
        for _ in range(2):
            winsound.Beep(1000, 200)
    except Exception:
        pass
    if SPEAKER:
        try:
            face_state("speaking")
            SPEAKER.say(line)
            SPEAKER.say(line)  # twice, in case you were away from the desk
            SPEAKER.wait()
        except Exception as e:
            print(f"  [timer announce failed: {e}]")


def set_timer(seconds: int, label: str = "") -> str:
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        return "I couldn't work out how long that timer should be."
    if seconds <= 0 or seconds > 24 * 3600:
        return "I couldn't work out how long that timer should be (up to 24 hours)."
    _timer_id[0] += 1
    tid = _timer_id[0]
    label = (label or "").strip()[:40]
    th = threading.Timer(seconds, _timer_done, args=(tid,))
    th.daemon = True
    TIMERS[tid] = {"label": label, "end": time.time() + seconds, "timer": th}
    th.start()
    return f"Timer set for {_fmt_secs(seconds)}" + (f" ({label})" if label else "") + "."


def list_timers() -> str:
    if not TIMERS:
        return "No timers are running."
    bits = []
    for t in sorted(TIMERS.values(), key=lambda t: t["end"]):
        left = max(0, t["end"] - time.time())
        bits.append(f"{t['label'] + ': ' if t['label'] else ''}{_fmt_secs(left)} left")
    return "Timers: " + "; ".join(bits) + "."


def cancel_timers(label: str = "") -> str:
    label = (label or "").strip().lower()
    hit = [tid for tid, t in TIMERS.items() if not label or label in t["label"].lower()]
    for tid in hit:
        TIMERS.pop(tid)["timer"].cancel()
    return f"Cancelled {len(hit)} timer{'s' if len(hit) != 1 else ''}." if hit else "There was no matching timer."


# ---------- play music / videos ----------
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                     "Chrome/124.0 Safari/537.36", "Accept-Language": "en-US,en;q=0.9"}


def _youtube_first_video(query):
    """Id and title of the first real video for a search (no account or API key needed)."""
    try:  # 1) the YouTube results page itself, filtered to videos
        r = requests.get("https://www.youtube.com/results", params={"search_query": query, "sp": "EgIQAQ%3D%3D"},
                         headers=_UA, timeout=8)
        m = re.search(r'"videoRenderer":\{"videoId":"([\w-]{11})"', r.text) or re.search(r'"videoId":"([\w-]{11})"', r.text)
        if m:
            t = re.search(r'"videoId":"%s".{0,1500}?"title":\{"runs":\[\{"text":"(.*?)"' % m.group(1), r.text, re.S)
            return m.group(1), (t.group(1) if t else query)
        print("  [play_media] youtube page had no video id (status %s)" % r.status_code)
    except Exception as e:
        print(f"  [play_media] youtube page failed: {e}")
    try:  # 2) a video search through the search engine
        from ddgs import DDGS
        for r in DDGS().videos(query, max_results=8) or []:
            m = re.search(r"(?:youtube\.com/watch\?v=|youtu\.be/)([\w-]{11})", r.get("content") or r.get("url") or "")
            if m:
                return m.group(1), r.get("title") or query
    except Exception as e:
        print(f"  [play_media] search engine video lookup failed: {e}")
    return None, query


def _spotify_first_track(query):
    try:
        from ddgs import DDGS
        for r in DDGS().text(f"site:open.spotify.com/track {query}", max_results=6) or []:
            m = re.search(r"open\.spotify\.com/(?:intl-[a-z]+/)?track/([A-Za-z0-9]{22})", r.get("href") or r.get("url") or "")
            if m:
                return m.group(1), r.get("title") or query
    except Exception as e:
        print(f"  [play_media] spotify lookup failed: {e}")
    return None, query


def play_media(query: str, where: str = "youtube") -> str:
    query = (query or "").strip()
    if not query:
        return "I couldn't work out what to play."
    if where.lower().startswith("spot"):
        try:  # best: really play it through the Spotify account (see spotify.py for the one-time setup)
            import spotify
            if spotify.linked():
                return spotify.play(query)
        except Exception as e:  # not linked, no Premium, no device...: fall back to opening it
            print(f"  [play_media] spotify api: {e}")
        tid, title = _spotify_first_track(query)
        if tid:
            try:
                if platform.system() == "Windows":
                    os.startfile(f"spotify:track:{tid}:play")  # the Spotify app, asked to play this track
                else:
                    raise OSError("no spotify uri handler")
            except Exception:
                webbrowser.open(f"https://open.spotify.com/track/{tid}")
            return f"Playing {title} on Spotify."
        try:
            if platform.system() == "Windows":
                os.startfile("spotify:search:" + urllib.parse.quote(query))
            else:
                raise OSError("no spotify uri handler")
        except Exception:
            webbrowser.open("https://open.spotify.com/search/" + urllib.parse.quote(query))
        return f"Searching Spotify for {query}."
    vid, title = _youtube_first_video(query)
    if vid:
        print(f"  [play_media] youtube video {vid}")
        webbrowser.open(f"https://www.youtube.com/watch?v={vid}&autoplay=1")  # a video page starts playing by itself
        return f"Playing {title} on YouTube."
    webbrowser.open("https://www.youtube.com/results?search_query=" + urllib.parse.quote(query))
    return f"Showing YouTube results for {query}."


def spotify_control(action: str) -> str:
    try:
        import spotify
        if not spotify.linked():
            return "Spotify isn't linked to Mojo yet. The setup is in spotify.py."
        return spotify.control(action)
    except Exception as e:
        return f"I couldn't do that on Spotify: {e}"


# ---------- read the screen ----------
_vision = [None]
_ocr = [None]


def _screen_image():
    from PIL import ImageGrab
    img = ImageGrab.grab().convert("RGB")  # the main screen, right now; nothing is saved to disk
    if max(img.size) > 1920:
        k = 1920 / max(img.size)
        img = img.resize((int(img.width * k), int(img.height * k)))
    return img


def _model_sees_images() -> bool:
    if _vision[0] is None:
        try:
            r = requests.post(OLLAMA_URL.replace("/api/chat", "/api/show"), json={"model": MODEL}, timeout=5)
            _vision[0] = "vision" in (r.json().get("capabilities") or [])
        except Exception:
            _vision[0] = False
    return _vision[0]


def read_screen(focus: str = "") -> str:
    try:
        img = _screen_image()
    except ImportError:
        return "Reading the screen needs two packages that aren't installed yet:  pip install pillow rapidocr-onnxruntime"
    except Exception as e:
        return f"I couldn't capture the screen: {e}"
    if _model_sees_images():  # best: let the model look at the picture itself
        try:
            import base64, io
            buf = io.BytesIO()
            img.save(buf, "PNG")
            ask = "Read the text on this screenshot and describe what is on screen, briefly and accurately."
            if focus:
                ask += f" Focus on: {focus}."
            r = requests.post(OLLAMA_URL, json={"model": MODEL, "stream": False, "think": False,
                                                "messages": [{"role": "user", "content": ask, "images": [base64.b64encode(buf.getvalue()).decode()]}],
                                                "options": {"num_ctx": 8192}}, timeout=90)
            txt = (r.json().get("message", {}).get("content") or "").strip()
            if txt:
                return "What is on the screen: " + txt[:5000]
        except Exception as e:
            print(f"  [read_screen] vision failed, using OCR: {e}")
    try:  # otherwise read the text with OCR, which works with any model
        import numpy as np
        if _ocr[0] is None:
            from rapidocr_onnxruntime import RapidOCR
            _ocr[0] = RapidOCR()
        res, _ = _ocr[0](np.array(img)[:, :, ::-1])
    except ImportError:
        return "Reading the screen needs one more package:  pip install rapidocr-onnxruntime"
    except Exception as e:
        return f"I couldn't read the screen: {e}"
    if not res:
        return "I couldn't find any readable text on the screen."
    lines = sorted(res, key=lambda r: (round(sum(p[1] for p in r[0]) / 4 / 18), r[0][0][0]))
    text = "\n".join(r[1] for r in lines)
    return "Text on the screen:\n" + text[:5000]


TOOL_FUNCTIONS = {
    "open_google_search": open_google_search,
    "open_link": open_link,
    "web_lookup": web_lookup,
    "read_page": read_page,
    "write_code": write_code,
    "open_app": open_app,
    "close_app": close_app,
    "sleep_pc": sleep_pc,
    "set_timer": set_timer,
    "list_timers": list_timers,
    "cancel_timers": cancel_timers,
    "play_media": play_media,
    "spotify_control": spotify_control,
    "read_screen": read_screen,
}

_NAME_HELP = "The app or game name exactly as the user said it, e.g. notepad, chrome, or a game title"
TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "open_google_search",
            "description": "Open a Google search in the user's web browser.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Search query"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_link",
            "description": "Open a web page in the user's browser, for requests like 'open YouTube' or 'go to github.com/name'. Only for links the user asked for.",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string", "description": "Full web address, e.g. https://www.youtube.com"}},
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_lookup",
            "description": "Search the web and return source sites, titles and snippets so you can answer a factual or current-events question.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query"},
                    "freshness": {
                        "type": "string",
                        "enum": ["day", "week", "month", "any"],
                        "description": "How recent results must be. 'day' for prices, rates, scores, weather and news; 'any' for general knowledge.",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_code",
            "description": "Write a program or text document to a file in the user's Mojo folder and open it in their editor. Use for requests like 'write a Python script that...' or 'save that code as sum.cpp'. Never read code aloud: just save it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "File name with extension, for example sum.cpp or notes.txt"},
                    "task": {"type": "string", "description": "Everything the code should do, or 'the code from our conversation'"},
                },
                "required": ["filename", "task"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_page",
            "description": "Read the text of a web page. Use it on a URL from web_lookup when the snippets lack the exact figure needed.",
            "parameters": {
                "type": "object",
                "properties": {"url": {"type": "string", "description": "Full URL taken from a search result"}},
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_app",
            "description": "Open an application or game on the user's computer.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string", "description": _NAME_HELP}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "close_app",
            "description": "Close a running application or game on the user's computer.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string", "description": _NAME_HELP}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sleep_pc",
            "description": "Put the user's computer to sleep. Use when the user says to take a nap, go to sleep, "
                           "sleep the computer or put the PC to sleep.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_timer",
            "description": "Start a countdown timer that Mojo announces out loud when it ends. Convert the spoken duration to seconds yourself (20 minutes = 1200).",
            "parameters": {"type": "object", "properties": {"seconds": {"type": "integer", "description": "Length in seconds"}, "label": {"type": "string", "description": "Optional name, e.g. 'study' or 'pasta'"}}, "required": ["seconds"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_timers",
            "description": "Say which timers are running and how long is left.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_timers",
            "description": "Cancel a timer by name, or all timers if no name is given.",
            "parameters": {"type": "object", "properties": {"label": {"type": "string", "description": "Optional timer name"}}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "play_media",
            "description": "Play a video on YouTube or search for music on Spotify. Use for 'play X', 'put on X on YouTube', 'play X on Spotify'. Default is YouTube.",
            "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "What to play, e.g. a song, artist or video title"}, "where": {"type": "string", "enum": ["youtube", "spotify"]}}, "required": ["query"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "spotify_control",
            "description": "Pause, resume, skip to the next song or go back to the previous song on Spotify.",
            "parameters": {"type": "object", "properties": {"action": {"type": "string", "enum": ["pause", "resume", "next", "previous"]}}, "required": ["action"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_screen",
            "description": "Look at the user's screen right now and return its text. Use for 'read my screen', 'summarise this page', "
                           "'what does this say', 'what am I looking at'. Then answer from the result, briefly.",
            "parameters": {"type": "object", "properties": {"focus": {"type": "string", "description": "Optional: what to pay attention to"}}},
        },
    },
]


# ---------- chat loop ----------

# Optional: JARVIS_THINK=0 turns off "thinking" on models that have it (faster replies),
# JARVIS_THINK=1 turns it on. Off by default.
THINK = os.environ.get("JARVIS_THINK", "0")  # off by default: faster first words; set JARVIS_THINK=1 to turn it back on

# Tools whose result is the whole answer ("Opened notepad."), so we skip the second
# model call that would just rephrase it. This roughly halves the wait for actions.
DIRECT_TOOLS = {"open_app", "close_app", "sleep_pc", "set_timer", "list_timers", "cancel_timers", "play_media", "spotify_control", "open_google_search", "open_link", "write_code"}

# ---- personality for those instant replies (edit these lines to change how Mojo talks) ----
# How Mojo addresses you. Override with e.g.  JARVIS_ADDRESS="sir,boss,chief"
ADDRESS = [a.strip() for a in os.environ.get("JARVIS_ADDRESS", "sir,sir,boss").split(",") if a.strip()]
OPENED = ["Right away, {t}.", "On it, {t}.", "{app} is up, {t}.", "Consider it done, {t}.",
          "As you wish, {t}.", "Opening {app} now, {t}.", "Certainly, {t}."]
OPENED_GAME = ["Good luck out there, {t}.", "Good luck out there, {t}. Do try to win one for me.",
               "Launching {app}. Good luck out there, {t}.", "Right away, {t}. Good luck out there, and don't tilt."]
CLOSED = ["Closing {app}, {t}.", "Done, {t}.", "{app} has been dismissed, {t}.", "Shut down, {t}."]
SEARCHED = ["Pulling up the results, {t}.", "Searching now, {t}.", "Right away, {t}. Results coming up."]
CODED = ["Done, {t}. {file} is saved.", "{file} is written, {t}.", "All yours, {t}. {file} is ready."]
CODED_OPEN = ["Done, {t}. {file} is saved and open in your editor.", "{file} is written and open, {t}.",
               "All yours, {t}. {file} is open and ready."]
LINKED = ["Opening {site}, {t}.", "Pulling up {site}, {t}.", "Right away, {t}. {site} is on screen."]
SNAPPY = ["Try not to break anything.", "Efficient as always.", "Another day, another window.",
          "I do enjoy being useful.", "Bold choice, if I may say so."]
FOLLOWUP_CHAIN = int(os.environ.get("JARVIS_FOLLOWUP_CHAIN", "5"))  # most follow-ups in a row before he needs his name again
WAKE_ACKS = ["Yes, {t}?", "At your service, {t}.", "Listening, {t}.", "How may I help, {t}?"]
SLEEPING = ["Sweet dreams, {t}. Putting the system to sleep.", "Nap time, {t}. Goodnight.",
            "Very good, {t}. Powering down for a nap.", "Sleep well, {t}. I'll keep the lights low."]
TIMER_SET = ["{what}, {t}.", "Done, {t}. {what}.", "{what}. I'll shout when it's up, {t}."]
PLAYING = ["Playing now, {t}.", "Right away, enjoy yourself.", "Coming right up, {t}.", "Playing now. Enjoy, {t}."]
GOODBYES = ["Very good, {t}. Standing down.", "Goodbye, {t}.", "Until next time, {t}."]
_last_line = [""]


def _pick(options, **fill):
    """Choose a line that isn't the same as the last one."""
    choices = [o for o in options if o != _last_line[0]] or options
    line = random.choice(choices)
    _last_line[0] = line
    return line.format(t=random.choice(ADDRESS), **fill)


def persona_reply(name: str, args: dict, result: str) -> str:
    """Turn a tool result like 'Opened Chrome.' into something Mojo would say."""
    if name == "open_google_search" and result.startswith("Opened Google search"):
        return _pick(SEARCHED)
    if name == "write_code" and result.startswith("Saved "):
        opened = result.endswith("[opened]")
        return _pick(CODED_OPEN if opened else CODED, file=result[len("Saved "):].replace(" [opened]", ""))
    if name == "open_link" and result.startswith("Opened link "):
        return _pick(LINKED, site=result[len("Opened link "):])
    if name == "open_app" and result.startswith("Opened "):
        app = result[len("Opened "):].rstrip(".")
        spec = CATALOG.get(norm(app), {})
        app = app.title() if app.islower() else app  # "chrome" -> "Chrome"
        text = _pick(OPENED_GAME if is_game(spec) else OPENED, app=app)
    elif name == "close_app" and result.startswith("Asked ") and result.endswith("to close."):
        app = result[len("Asked "):-len(" to close.")]
        app = app.title() if app.islower() else app
        text = _pick(CLOSED, app=app)
    elif name == "set_timer" and result.startswith("Timer set"):
        return _pick(TIMER_SET, what=result.rstrip("."))
    elif name == "play_media" and result.startswith(("Playing ", "Searching Spotify", "Showing YouTube")):
        return _pick(PLAYING)  # short and sweet: the details stay in the log, not out loud
    elif name == "spotify_control" and result in ("Paused.", "Resuming.", "Skipping.", "Going back."):
        return _pick(["Done, {t}.", "Right away, {t}.", "Very good, {t}."])
    elif name == "sleep_pc" and result.startswith("Putting the computer"):
        return _pick(SLEEPING)
    elif result.startswith("User declined"):
        return f"Understood, {random.choice(ADDRESS)}. Standing down."
    elif result.startswith(("Failed", "Could not", "No running", "I couldn't work")):
        return f"{result.rstrip('.')}. My apologies, {random.choice(ADDRESS)}."
    else:  # questions like "Did you mean...?" keep their wording
        return result
    if random.random() < 0.2:  # an occasional snappy remark
        text += " " + random.choice(SNAPPY)
    return text


def _payload(messages, use_tools, stream):
    payload = {
        "model": MODEL,
        "messages": messages,
        "stream": stream,
        "keep_alive": KEEP_ALIVE,
        "options": {"num_ctx": NUM_CTX},
    }
    if use_tools:
        payload["tools"] = TOOL_SCHEMAS
    if THINK in ("0", "1"):
        payload["think"] = THINK == "1"
    return payload


def chat(messages, use_tools=True):
    r = requests.post(OLLAMA_URL, json=_payload(messages, use_tools, False), timeout=300)
    r.raise_for_status()
    return r.json()["message"]


def chat_stream(messages, use_tools=True, on_text=None):
    """Like chat(), but prints words as they are generated (feels much faster).

    on_text, if given, also receives each piece of text (used to speak while writing).
    Returns (message, streamed) where streamed says whether any text was printed."""
    text, calls, started, think_chars = "", [], False, 0
    t_start = time.time()
    with requests.post(OLLAMA_URL, json=_payload(messages, use_tools, True), stream=True, timeout=300) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line:
                continue
            m = json.loads(line).get("message", {})
            think_chars += len(m.get("thinking") or "")  # hidden reasoning some models do first
            if m.get("tool_calls"):
                calls.extend(m["tool_calls"])
            piece = m.get("content", "")
            if piece:
                if not started:
                    if TIMING:
                        print(f"  [timing] model's first words after {time.time() - t_start:.1f}s")
                        if think_chars:
                            print(f"  [timing] ...of which hidden thinking: {think_chars} characters. "
                                  "JARVIS_THINK=0 turns this off")
                    print(f"{NAME.lower()}> ", end="", flush=True)
                    started = True
                print(piece, end="", flush=True)
                text += piece
                if on_text:
                    on_text(piece)
    if started:
        print()
    msg = {"role": "assistant", "content": text.strip()}
    if calls:
        msg["tool_calls"] = calls
    return msg, started


def run_turn(messages, dry_run=False, tools_used=None, stream_final=False, on_text=None):
    """Keep calling the model until it stops asking for tools.

    Returns the reply text, or None if the reply was already printed while streaming."""
    for i in range(5):  # safety cap on rounds
        use_tools = i < 3  # last rounds: tools off, so it must answer instead of looping
        t0 = time.time()
        if stream_final:
            msg, streamed = chat_stream(messages, use_tools, on_text)
        else:
            msg, streamed = chat(messages, use_tools), False
        messages.append(msg)
        calls = msg.get("tool_calls")
        if not calls:
            return None if streamed else (msg.get("content") or "").strip()
        if not dry_run:
            print(f"  [model decided in {time.time() - t0:.1f}s]")
        names, results, infos = [], [], []
        for call in calls:
            fn = call["function"]
            name, args = fn["name"], fn.get("arguments", {})
            if tools_used is not None:
                tools_used.append(name)
            print(f"  [tool] {name}({args})")
            func = TOOL_FUNCTIONS.get(name)
            t1 = time.time()
            if dry_run:
                result = "(dry run) done" if func else f"Unknown tool: {name}"
            else:
                try:
                    result = func(**args) if func else f"Unknown tool: {name}"
                except TypeError as e:
                    result = f"Bad arguments for {name}: {e}"
                print(f"  [{name} took {time.time() - t1:.1f}s]")
            names.append(name)
            results.append(str(result))
            infos.append((name, args, str(result)))
            messages.append({"role": "tool", "tool_name": name, "content": str(result)})
        if all(n in DIRECT_TOOLS for n in names):
            text = " ".join(persona_reply(n, a, r) for n, a, r in infos)
            messages.append({"role": "assistant", "content": text})  # keep history well-formed
            return text
    return "(Stopped after too many tool calls.)"


# ---------- benchmark: compare models without touching your PC ----------

BENCH = [  # (prompt, tool that should be called or None)
    ("open notepad", "open_app"),
    ("please close notepad", "close_app"),
    ("open chrome", "open_app"),
    ("launch my game Hades", "open_app"),
    ("close the game Hades", "close_app"),
    ("search google for best mechanical keyboards under 5000 rupees", "open_google_search"),
    ("what is the latest stable version of Python?", "web_lookup"),
    ("who won the most recent Formula 1 race?", "web_lookup"),
    ("write a python function that reverses a linked list", None),
    ("write a python script that prints hello and save it as hello.py", "write_code"),
    ("what is 15 percent of 240?", None),
]


def bench():
    print(f"Benchmarking {MODEL} (ctx {NUM_CTX}). Dry run: nothing will be opened or closed.\n")
    passed, total_time = 0, 0.0
    for prompt, expected in BENCH:
        messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt}]
        used, t0 = [], time.time()
        try:
            reply = run_turn(messages, dry_run=True, tools_used=used)
        except Exception as e:
            print(f"FAIL  {prompt!r}: error {e}")
            continue
        dt = time.time() - t0
        total_time += dt
        ok = (expected in used) if expected else (not used)
        passed += ok
        print(f"{'PASS' if ok else 'FAIL'}  {dt:5.1f}s  {prompt!r}  expected={expected} used={used}")
    print(f"\n{passed}/{len(BENCH)} correct, {total_time:.0f}s total")


def describe_catalog(full=False) -> str:
    kinds = {"manual": "your APPS list", "steam": "Steam games", "steamapp": "Steam apps (not games)",
             "shortcut": "Start Menu apps"}
    lines = []
    for kind, label in kinds.items():
        names = sorted(s["name"] for s in CATALOG.values() if s["kind"] == kind)
        if full and names:
            lines.append(f"{label} ({len(names)}): " + ", ".join(names))
        elif not full:
            lines.append(f"{len(names)} {label}")
    return ("Known: " if not full else "") + (", ".join(lines) if not full else "\n".join(lines))


# ---------- clean shutdown (Windows shutting down, tray quitting, Ctrl+Break) ----------
def _graceful_exit(*_):
    """Stop talking, release the face, and leave immediately, so nothing is mid-use when the process ends."""
    try:
        if SPEAKER:
            SPEAKER.stop()
    except Exception:
        pass
    try:
        if FACE:
            FACE.close()
    except Exception:
        pass
    try:
        sys.stdout.flush()
    except Exception:
        pass
    os._exit(0)  # skip the slow interpreter teardown that races with audio and model threads


_console_handler = []


def install_shutdown_handlers():
    import signal
    for name in ("SIGTERM", "SIGBREAK", "SIGINT"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, _graceful_exit)
            except (ValueError, OSError):
                pass
    if platform.system() == "Windows":  # also window-close, log-off and shutdown events
        try:
            import ctypes
            HandlerRoutine = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)

            def handler(event):
                if event in (2, 5, 6):  # CTRL_CLOSE, CTRL_LOGOFF, CTRL_SHUTDOWN
                    _graceful_exit()
                return 0
            _console_handler.append(HandlerRoutine(handler))  # keep a reference alive
            ctypes.windll.kernel32.SetConsoleCtrlHandler(_console_handler[0], True)
        except Exception:
            pass


def main():
    if "--bench" in sys.argv:
        return bench()
    install_shutdown_handlers()
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    global HANDS_FREE, SPEAKER, voice_module, FACE, CONVO
    CONVO = messages
    hands_free = "--listen" in sys.argv   # always listening: say "Mojo", then your request
    voice_mode = "--voice" in sys.argv or hands_free   # talk to Mojo with your microphone, hear replies
    speaker = None
    if "--hindi" in sys.argv:  # understand spoken Hindi as well as English (a bit slower); set before voice loads
        os.environ.setdefault("JARVIS_STT_MODEL", "small")
        os.environ.setdefault("JARVIS_STT_LANG", "auto")
    if voice_mode or "--speak" in sys.argv:  # --speak = type to Mojo, hear replies
        import inspect
        import voice
        newest = getattr(voice, "wait_for_command", None)
        if newest is None or "game_check" not in inspect.signature(newest).parameters:
            print(f"Your voice.py is out of date, so {NAME} can't start.\n"
                  f"jarvis.py loaded it from: {voice.__file__}\n"
                  "Replace that file with the newest voice.py (make sure it isn't saved as 'voice (1).py'), "
                  "and run again.")
            return 1
        speaker = voice.Speaker()
        HANDS_FREE, SPEAKER, voice_module = hands_free, speaker, voice
        if voice_mode:
            voice.preload()
        else:
            print("  [tip: press Win+H to dictate with Windows voice typing instead of typing]")
    if "--face" in sys.argv:  # show Mojo's face in its own window
        try:
            import face as face_module
        except ImportError:
            print("--face needs face.py and ball.py in the same folder as jarvis.py.")
            return 1
        FACE = face_module.Face(NAME)
        print(f"Ball: {FACE.open_window()}")
        if speaker:
            speaker.face = FACE
    followup = False        # True while Mojo listens for a follow-up: one request without the name
    chain = 0               # follow-ups answered in a row
    if hands_free:  # follow-up listening can be switched on from the tray menu (kept in mojo_settings.json)
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "mojo_settings.json"), encoding="utf-8") as f:
                secs = float(json.load(f).get("followup_seconds") or 0)
            if secs > 0:
                voice.FOLLOWUP_SECONDS, voice.FOLLOWUP_ALWAYS = secs, True
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        if voice.FOLLOWUP_SECONDS > 0:
            print(f"Follow-up listening is on: {voice.FOLLOWUP_SECONDS:g}s after "
                  f"{'every answer' if voice.FOLLOWUP_ALWAYS else 'a question from me'}, no name needed.")
    global GUARD
    guard = GameGuard() if (hands_free and GAME_MODE) else None
    GUARD = guard
    from_followup = False   # the request being handled came from a follow-up
    print(f"{NAME} ready (model: {MODEL}). Type 'exit' to quit, '/apps' to list what I can open.")
    print(describe_catalog())
    if GAME_APPS:
        print("Also treated as games: " + ", ".join(
            CATALOG[k]["name"] if k in CATALOG else f"{k} (not found in /apps!)" for k in GAME_APPS))
    if hands_free:
        print(f"Listening. Say \"{voice.WAKE_WORDS[0].title()}\" and then your request. Ctrl+C to quit.")
        if GAME_MODE:
            print("Game mode is on: I stop listening and free the GPU while a game is running.")
    def wake():  # only the name was said: answer "Yes, sir?", then listen for the request
        face_state("listening")
        speaker.say(_pick(WAKE_ACKS))
        speaker.wait()
        face_state("listening")

    while True:
        try:
            face_state("listening" if (hands_free and followup) else "idle")  # the ball stays up while he waits for a follow-up
            if hands_free:
                from_followup = followup
                if followup:
                    time.sleep(0.3)
                user = voice.wait_for_command(
                    on_wake=wake, followup=followup,
                    game_check=guard.check if guard else None)
                if user is None:  # the follow-up window passed without a word
                    followup, chain = False, 0
                    print("  [waiting for the wake word...]")
                    continue
                print(f"you (heard)> {user}")
            elif voice_mode:
                typed = input("\nPress Enter and speak (or type a message; q quits)> ").strip()
                if typed:
                    user = "exit" if typed.lower() == "q" else typed
                else:
                    face_state("listening")
                    user = voice.listen()
                    if not user:
                        print("(I didn't catch that)")
                        continue
                    print(f"you (heard)> {user}")
            else:
                user = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if user.lower().strip(" .!") in {"exit", "quit", "goodbye", "shut down", "stand down"}:
            if speaker:
                speaker.say(_pick(GOODBYES))
                speaker.wait()
            face_state("sleeping")
            break
        if not user:
            continue
        if user.lower() == "/apps":
            print(describe_catalog(full=True))
            continue
        if user.lower() == "/refresh":  # rescan after installing a new game or app
            CATALOG.clear()
            CATALOG.update(build_catalog())
            print(describe_catalog())
            continue
        messages.append({"role": "user", "content": user})
        face_state("thinking")
        t_turn = time.time()
        if speaker:
            speaker.mark_turn()
        if TIMING and hands_free:
            print(f"  [timing] speech recognition took {voice.LAST_STT_SECONDS:.1f}s")
        try:
            reply = run_turn(messages, stream_final=True, on_text=speaker.feed if speaker else None)
            if reply is not None:
                print(f"{NAME.lower()}>", reply)
                if speaker:
                    speaker.say(reply)
            if speaker:
                speaker.flush()
                try:
                    speaker.wait()
                except KeyboardInterrupt:  # Ctrl+C = stop talking
                    speaker.stop()
                    print("\n(stopped)")
            if FACE and not speaker:  # no voice: let the face "say" it for a moment
                said = reply if reply is not None else messages[-1].get("content", "")
                FACE.begin_speech(None, said)
                time.sleep(min(4.0, 0.6 + 0.04 * len(said)))
                FACE.end_speech()
            face_state("idle")
            if TIMING:
                print(f"  [timing] request to finished reply: {time.time() - t_turn:.1f}s")
            asked = messages[-1].get("content", "").rstrip().endswith("?")  # did Mojo just ask you something?
            chain = chain + 1 if from_followup else 0
            followup = (hands_free and voice.FOLLOWUP_SECONDS > 0 and chain < FOLLOWUP_CHAIN  # so a TV can't keep him going forever
                        and (asked or voice.FOLLOWUP_ALWAYS))
        except requests.exceptions.ConnectionError:
            print("Can't reach Ollama. Is it running? (ollama serve)")
            messages.pop()
            face_state("idle")
            followup = False
        except Exception as e:
            print(f"Error: {e}")
            messages.pop()
            face_state("idle")
            followup = False


if __name__ == "__main__":
    sys.exit(main())
