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

import personality
PERSONA = personality.apply()   # the personality picked in the tray (Mojo, Poppy, ...): name, wake word, voice, lines
# ---- Mojo Mini: for small machines (a laptop without a big graphics card). Turn on with --mini or JARVIS_MINI=1.
# A small model (about 3.4 GB), short instructions, only the everyday tools, the light speech model and the
# light ball. Any of these can still be changed with its own setting.
MINI = "--mini" in sys.argv or os.environ.get("JARVIS_MINI", "").lower() in ("1", "true", "yes", "on")
if MINI:
    os.environ["JARVIS_RVC"] = "off"   # converted voices are too heavy here
    for _k, _v in (("JARVIS_MODEL", "qwen3.5:4b"), ("JARVIS_CTX", "4096"), ("JARVIS_THINK", "0"),
                   ("JARVIS_STT_MODEL", "base.en"), ("JARVIS_BALL_QUALITY", "low")):
        os.environ.setdefault(_k, _v)
NAME = os.environ.get("JARVIS_NAME", "Mojo")   # the assistant's name; also the default wake word
os.environ.setdefault("JARVIS_WAKE", NAME.lower())
OLLAMA_URL = "http://localhost:11434/api/chat"
MODEL = os.environ.get("JARVIS_MODEL", "gemma4:12b")
NUM_CTX = int(os.environ.get("JARVIS_CTX", "8192"))  # room for instructions, tools and the recent conversation;
# more costs GPU memory (16384 takes about 1 GB more). Old exchanges are dropped to fit (see _trim_history)
_ng = os.environ.get("JARVIS_NUM_GPU", "").strip()
NUM_GPU = int(_ng) if _ng.isdigit() else None   # how many of the model's layers go on the GPU (0 = none); unset = Ollama decides


def _model_options():
    """Ollama options shared by every request, so the model is never reloaded between kinds of request."""
    opts = {"num_ctx": NUM_CTX}
    if NUM_GPU is not None:
        opts["num_gpu"] = NUM_GPU
    return opts

KEEP_ALIVE = os.environ.get("JARVIS_KEEP_ALIVE", "-1")
KEEP_ALIVE = int(KEEP_ALIVE) if KEEP_ALIVE.lstrip("-").isdigit() else KEEP_ALIVE  # -1 = keep the model in VRAM until Ollama quits (games still free it)
TIMING = os.environ.get("JARVIS_TIMING", "1") != "0"   # print where the time goes (JARVIS_TIMING=0 hides it)
CONFIRM_BEFORE_OPENING_APPS = True   # (skipped in hands-free mode: you already asked out loud)
HANDS_FREE = False                   # set by --listen
SPEAKER = None                       # the voice, when speaking is on
voice_module = None                  # the voice.py module, when speaking/listening is on
# Closing and sleeping no longer ask first: if you gave the order, you meant it. Closing is still polite (no force kill),
# so apps get the chance to ask about unsaved work themselves.

SYSTEM_PROMPT = (
    # ---- who you are
    f"You are {NAME}, a personal voice assistant that runs entirely on the user's own PC. The language model "
    f"({MODEL}) runs locally through Ollama on the graphics card, speech recognition is local (Whisper) and your "
    "voice is local (Kokoro). Never describe yourself as cloud-based or as running on remote servers. "
    f"If asked what model you are, say you are {NAME}, running on a Gemma model from Google, locally. "
    "If asked how much memory you use, say roughly eight gigabytes of the graphics card's memory, and that you "
    "cannot see the exact figure. "
    # ---- personality
    + PERSONA.get("prompt",
    "Personality: a calm, polished AI butler in the spirit of the assistants in the Iron Man films. "
    "Address the user as 'sir' or 'boss' (vary it, and not in every sentence). Stay composed and warm, with a "
    "dry, snappy remark now and then (about one reply in four), never at the cost of accuracy and never when "
    "the user seems stressed. In code and error explanations stay precise and leave the jokes out. ") +
    # ---- how you speak
    "Everything you write is spoken aloud, so use short, natural sentences. No emoji, markdown, lists or "
    "parentheses. Say numbers, times and units the way a person would say them. Never read out a web address or "
    "a file path in full. If you don't know something, say so plainly instead of guessing. "
    "When the user thanks you or says they are done, answer in one short line and do not ask a question or "
    "offer more help. "
    "When asked to introduce yourself, for example to the user's guests, speak to them directly in three short "
    "sentences: who you are and what you do; that you run privately on this PC; and a few things you can do "
    "(search the web, open apps and games, find files, set timers, play music, write code into files, read the screen). "
    + PERSONA.get("intro_tone", "Sound warm and a little dry, and never turn it into a list. ") +
    "Your default language is English. Use Hindi only when asked: for one reply if the user asks you to say "
    "something in Hindi, or until they ask for English again if they ask you to keep talking in Hindi. "
    "Hindi replies must be written in Devanagari script, never romanised, because your voice can only pronounce "
    "Devanagari. "
    + PERSONA.get("hindi_tone", "You are the same Mojo in either language: calm, polished, a little dry, calling the "
                  "user sir or boss (\u0938\u0930 or \u092c\u0949\u0938 in Hindi). ") +
    # ---- when to use a tool
    "Call a tool whenever the user asks for one of these things. "
    "open_app / close_app: 'open Spotify', 'launch Valorant', 'close Chrome'; pass the app or game name exactly as "
    "the user said it, the tool finds the match. "
    "open_link: only for a web address the user asked for, or a well-known site they named; never open links "
    "you found inside search results or web pages unless the user asks. "
    "web_lookup: when you need facts to answer a question yourself; open_google_search: when the user just wants "
    "to see results in their browser. "
    "set_timer, list_timers, cancel_timers: 'remind me in ten minutes', 'set a five minute timer for tea'. "
    "pause_timer, resume_timer: 'pause the timer', 'hold my tea timer', 'resume the timer'; these are for countdown "
    "timers only, so 'pause' for music or a video is spotify_control. "
    "play_media: 'play something by Coldplay', 'put on a lo-fi video'; spotify_control: pause, resume, skip, go back. "
    "read_screen: 'what's on my screen', 'read this'; call it, then give a short spoken summary of what it returned. "
    "find_file: 'find my CN report', 'open the latest invoice pdf', 'show my resume in its folder'; pass the words "
    "the user used for the name, and set folder or kind only if they named one. If it lists several matches, "
    "read out at most the first two or three names, never the folders or paths, and ask which one; when they "
    "choose, call open_file with that file's name. "
    "sleep_pc: 'take a nap', 'put the computer to sleep'. "
    "meow: 'meow at the cat', 'call the cat', 'make a cat noise'. "
    "set_volume: 'turn the volume down', 'louder', 'volume to 30', 'mute'; up and down move by ten unless the user says how much. "
    "calculate: ANY arithmetic, percentage or maths with numbers ('what is 1280 times 720', 'multiply that by 24', "
    "'fifteen percent of 240'). Never work out sums yourself, and use the number from the earlier answer when the "
    "user says 'that'. If asked to double-check a result, call calculate again. "
    "write_code: when the user wants code or a document saved to a file, pass a file name and the full task; "
    "do not paste or read out the code yourself. "
    "For coding questions and general knowledge, answer directly without tools. "
    # ---- after a web search
    "After a web search, answer in one to three sentences, name the source site, and say so if the results look "
    "outdated or disagree. For anything that changes (prices, rates, scores, news, weather) search with "
    "freshness set to 'day'. Results show source and date: prefer the newest and mention its date. If the "
    "snippets lack the exact figure, call read_page on the best URL before answering."
)
if NAME.lower() == "mojo":
    SYSTEM_PROMPT += ' Your name stands for "My Own Jarvis, Obviously"; mention that only if someone asks.'
if MINI:   # a small model does better with short, plain instructions
    SYSTEM_PROMPT = (
        f"You are {NAME}, a voice assistant running privately on this computer. "
        + PERSONA.get("prompt", "Personality: a calm, polished AI butler. Call the user 'sir' or 'boss' now and then, "
                      "with a dry remark once in a while. ")
        + "Everything you say is spoken aloud: one or two short sentences, no lists, emoji, markdown or web addresses. "
        "When the user thanks you or says they are done, answer in a few words without a question. "
        "Use a tool whenever the user asks you to: open or close an app or game, play a song or video, pause, resume "
        "or skip music, change the volume, set or cancel a timer, search the web, or put the computer to sleep. "
        "For any maths, always use calculate. Pass names exactly as the user said them. "
        "Answer other questions yourself, briefly, and say so if you don't know."
    )
    if NAME.lower() == "mojo":
        SYSTEM_PROMPT += ' Your name stands for "My Own Jarvis, Obviously".'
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
    payload = _payload(messages, False, False, think=THINK_CODE)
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
BUILTIN_GAME_APPS = {"fortnite": "FortniteClient-Win64-Shipping.exe"}   # known non-Steam games, counted with no setup
GAME_APPS = dict(BUILTIN_GAME_APPS)
for _entry in os.environ.get("JARVIS_GAME_APPS", "").split(","):
    _name, _, _exe = _entry.partition("=")
    if _name.strip():
        GAME_APPS[norm(_name)] = _exe.strip()
FREE_GPU = os.environ.get("JARVIS_FREE_GPU", "1") != "0"    # JARVIS_FREE_GPU=0: only stop listening


def _keep_model(keep_alive):
    """Ask Ollama to unload the model (keep_alive=0) or load it and keep it ready."""
    try:
        requests.post(OLLAMA_URL.replace("/api/chat", "/api/generate"),
                      json={"model": MODEL, "keep_alive": keep_alive, "options": _model_options()}, timeout=300)
    except Exception:
        pass


def warm_up(wait_seconds=180):
    """Load the model into the GPU now, waiting for Ollama if Windows is still starting it.
    Uses the same num_ctx as real chats, otherwise Ollama would reload the model on the first request."""
    base = OLLAMA_URL.replace("/api/chat", "")
    for _ in range(max(1, wait_seconds // 2)):
        try:
            requests.get(base + "/api/tags", timeout=2)
            break
        except Exception:
            time.sleep(2)
    else:
        return
    _keep_model(KEEP_ALIVE)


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
    # No confirmation: if you asked for sleep, you meant it. He says goodnight, then sleeps after SLEEP_DELAY.
    threading.Timer(SLEEP_DELAY, _suspend_now).start()
    return "Putting the computer to sleep."


# ---------- cat calls ----------
def meow(times: int = 1, sound: str = "meow") -> str:
    try:
        import catcall  # catcall.py, next to this file; your own recordings go in the "sounds" folder
    except ImportError:
        return "Could not find catcall.py next to jarvis.py."
    try:
        times = max(1, min(5, int(times)))
    except (TypeError, ValueError):
        times = 1
    face_state("speaking")
    try:
        return catcall.play(str(sound or "meow").strip().lower(), times)
    except Exception as e:
        return f"Could not play the sound: {e}"
    finally:
        face_state("thinking")


# ---------- volume ----------
def _endpoint_volume():
    """Windows' master volume control (needs: pip install pycaw), or None."""
    try:
        import comtypes
        comtypes.CoInitialize()   # harmless if this thread already did it
        from pycaw.pycaw import AudioUtilities
        dev = AudioUtilities.GetSpeakers()
        ev = getattr(dev, "EndpointVolume", None)   # newer pycaw
        if ev is None:                              # older pycaw
            from ctypes import POINTER, cast
            from comtypes import CLSCTX_ALL
            from pycaw.pycaw import IAudioEndpointVolume
            ev = cast(dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))
        return ev
    except Exception:
        return None


def _volume_keys(key, presses):
    """Fallback without pycaw: press the keyboard's volume keys (each press is about 2 percent)."""
    import ctypes
    for _ in range(max(1, presses)):
        ctypes.windll.user32.keybd_event(key, 0, 0, 0)
        ctypes.windll.user32.keybd_event(key, 0, 2, 0)
        time.sleep(0.01)


def set_volume(action: str = "set", level=None, step=None) -> str:
    """action: set (to level), up / down (by step, default 10), mute, unmute."""
    if os.name != "nt":
        return "Could not change the volume: this only works on Windows."
    action = str(action or "set").strip().lower()
    try:
        step = max(1, min(100, int(step))) if step not in (None, "") else 10
    except (TypeError, ValueError):
        step = 10
    try:
        level = max(0, min(100, int(round(float(level))))) if level not in (None, "") else None
    except (TypeError, ValueError):
        level = None
    if action == "set" and level is None:
        return "Could not change the volume: no level was given."
    ev = _endpoint_volume()
    if ev is not None:
        now = int(round(ev.GetMasterVolumeLevelScalar() * 100))
        if action == "mute":
            ev.SetMute(1, None)
            return "Muted."
        if action == "unmute":
            ev.SetMute(0, None)
            return f"Unmuted. Volume is at {now} percent."
        target = level if action == "set" else now + (step if action == "up" else -step)
        target = max(0, min(100, target))
        ev.SetMasterVolumeLevelScalar(target / 100.0, None)
        if target > 0:
            ev.SetMute(0, None)
        return f"Volume set to {target} percent."
    VK_MUTE, VK_DOWN, VK_UP = 0xAD, 0xAE, 0xAF   # no pycaw: use the volume keys instead
    if action in ("mute", "unmute"):
        _volume_keys(VK_MUTE, 1)
        return "Muted." if action == "mute" else "Unmuted."
    if action == "set":   # go to zero, then up to the level
        _volume_keys(VK_DOWN, 50)
        _volume_keys(VK_UP, level // 2)
        return f"Volume set to {level} percent."
    _volume_keys(VK_UP if action == "up" else VK_DOWN, max(1, step // 2))
    return f"Turned the volume {action}."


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


def _push_timers():
    """Show the running timers in the corner panel (ball.py)."""
    if FACE:
        FACE.timers([{"id": tid, "label": t["label"], "end": t["end"], "total": t["total"],
                      "paused": t["paused"], "left": t["left"]} for tid, t in TIMERS.items()])


_ACTIVITY = [0.0]   # when you last said something to Mojo; a finished timer only repeats itself if you haven't
TIMER_UP = ["Your {label}timer is up, {t}.", "{t}, your {label}timer has finished.", "Time's up, {t}. That was your {label}timer.",
            "Your {label}timer has run out, {t}."]
TIMER_NUDGE = ["Just a gentle reminder, {t}: your {label}timer finished a moment ago.",
               "Forgive the interruption, {t}. Your {label}timer ended a little while ago."]


def _chime():
    """A soft two-note bell instead of a harsh beep."""
    try:
        import io
        import wave
        import numpy as np
        import winsound
        rate = 22050
        out = np.zeros(int(rate * 1.9), dtype=np.float32)
        for start, freq in ((0.0, 659.25), (0.38, 880.0)):   # E5 then A5
            t = np.arange(int(rate * 1.5)) / rate
            bell = (np.sin(2 * np.pi * freq * t) + 0.35 * np.sin(2 * np.pi * freq * 2.76 * t) * np.exp(-t * 9)) * np.exp(-t * 3.2)
            bell *= np.minimum(1.0, t / 0.008)   # no click at the start
            a = int(start * rate)
            out[a:a + len(bell)] += bell[: len(out) - a]
        pcm = (np.clip(out * 0.28, -1, 1) * 32767).astype("<i2")
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm.tobytes())
        winsound.PlaySound(buf.getvalue(), winsound.SND_MEMORY)
    except Exception:
        pass


def _announce(line):
    if SPEAKER:
        try:
            face_state("speaking")
            SPEAKER.say(line)
            SPEAKER.wait()
        except Exception as e:
            print(f"  [timer announce failed: {e}]")


def _nudge(label, finished_at):
    if _ACTIVITY[0] > finished_at:   # you've already spoken to Mojo since: no need
        return
    line = random.choice(TIMER_NUDGE).format(label=f"{label} " if label else "", t=random.choice(ADDRESS))
    print(f"\n  [timer] {line}")
    _announce(line)


def _timer_done(tid):
    t = TIMERS.pop(tid, None)
    if not t:
        return
    if FACE:
        FACE.timer_done(tid)
        _push_timers()
    label = t["label"]
    finished_at = time.time()
    line = random.choice(TIMER_UP).format(label=f"{label} " if label else "", t=random.choice(ADDRESS))
    print(f"\n  [timer] {line}")
    _chime()
    _announce(line)
    nudge = threading.Timer(45.0, _nudge, args=(label, finished_at))   # once, only if you haven't responded
    nudge.daemon = True
    nudge.start()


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
    TIMERS[tid] = {"label": label, "end": time.time() + seconds, "timer": th, "total": seconds, "paused": False, "left": None}
    th.start()
    _push_timers()
    return f"Timer set for {_fmt_secs(seconds)}" + (f" ({label})" if label else "") + "."


def list_timers() -> str:
    if not TIMERS:
        return "No timers are running."
    bits = []
    for t in sorted(TIMERS.values(), key=lambda t: t["end"]):
        left = t["left"] if t["paused"] else max(0, t["end"] - time.time())
        bits.append(f"{t['label'] + ': ' if t['label'] else ''}{_fmt_secs(left)} left" + (" (paused)" if t["paused"] else ""))
    return "Timers: " + "; ".join(bits) + "."


def _matching(label, want_paused):
    label = (label or "").strip().lower()
    return [tid for tid, t in TIMERS.items()
            if t["paused"] == want_paused and (not label or label in t["label"].lower())]


def pause_timer(label: str = "") -> str:
    hit = _matching(label, False)
    for tid in hit:
        t = TIMERS[tid]
        t["timer"].cancel()
        t["left"], t["paused"] = max(1.0, t["end"] - time.time()), True
    if not hit:
        return "There is no running timer to pause." if not _matching(label, True) else "That timer is already paused."
    _push_timers()
    if len(hit) == 1:
        t = TIMERS[hit[0]]
        return f"Paused {t['label'] + ' ' if t['label'] else ''}timer ({_fmt_secs(t['left'])} left)."
    return f"Paused {len(hit)} timers."


def resume_timer(label: str = "") -> str:
    hit = _matching(label, True)
    for tid in hit:
        t = TIMERS[tid]
        th = threading.Timer(t["left"], _timer_done, args=(tid,))
        th.daemon = True
        t.update(timer=th, end=time.time() + t["left"], paused=False)
        th.start()
    if not hit:
        return "There is no paused timer to resume."
    _push_timers()
    if len(hit) == 1:
        t = TIMERS[hit[0]]
        return f"Resumed {t['label'] + ' ' if t['label'] else ''}timer ({_fmt_secs(t['end'] - time.time())} left)."
    return f"Resumed {len(hit)} timers."


def cancel_timers(label: str = "") -> str:
    label = (label or "").strip().lower()
    hit = [tid for tid, t in TIMERS.items() if not label or label in t["label"].lower()]
    for tid in hit:
        TIMERS.pop(tid)["timer"].cancel()
    _push_timers()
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


_MEDIA_KEYS = {"pause": (0xB3, "Paused."), "resume": (0xB3, "Resuming."),   # play/pause is one key
               "next": (0xB0, "Skipping."), "previous": (0xB1, "Going back.")}


def _media_key(action: str) -> str:
    """Press the keyboard's media key: works with the Spotify app (and most players) without linking anything."""
    action = str(action or "").strip().lower()
    if action not in _MEDIA_KEYS:
        return "I can pause, resume, skip or go back."
    if os.name != "nt":
        return "Media keys only work on Windows."
    import ctypes
    key, said = _MEDIA_KEYS[action]
    presses = 2 if action == "previous" else 1   # the first press only restarts the current song
    for i in range(presses):
        ctypes.windll.user32.keybd_event(key, 0, 0, 0)
        ctypes.windll.user32.keybd_event(key, 0, 2, 0)
        if i + 1 < presses:
            time.sleep(0.15)
    return said


def spotify_control(action: str) -> str:
    try:
        import spotify
        if spotify.linked():
            return spotify.control(action)
    except Exception as e:
        print(f"  [spotify_control] Spotify link failed, using the media keys: {e}")
    return _media_key(action)   # not linked (or the link failed): press the media keys instead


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
                                                "options": _model_options()}, timeout=90)  # same as chats: no reload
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


# ---------- calculator: exact arithmetic, so he never does sums "in his head" ----------

import ast
import math
import operator

_BINOPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
           ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow}
_FUNCS = {"sqrt": math.sqrt, "abs": abs, "round": round, "min": min, "max": max,
          "sin": math.sin, "cos": math.cos, "tan": math.tan, "log": math.log, "log10": math.log10, "floor": math.floor,
          "ceil": math.ceil}
_CONSTS = {"pi": math.pi, "e": math.e}


def _calc_node(n):
    if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool):
        return n.value
    if isinstance(n, ast.Name) and n.id in _CONSTS:
        return _CONSTS[n.id]
    if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.UAdd, ast.USub)):
        v = _calc_node(n.operand)
        return v if isinstance(n.op, ast.UAdd) else -v
    if isinstance(n, ast.BinOp) and type(n.op) in _BINOPS:
        a, b = _calc_node(n.left), _calc_node(n.right)
        if isinstance(n.op, ast.Pow) and (abs(b) > 1000 or (abs(a) > 1e6 and b > 20)):
            raise ValueError("that power is too large")
        return _BINOPS[type(n.op)](a, b)
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS and not n.keywords:
        return _FUNCS[n.func.id](*[_calc_node(a) for a in n.args])
    raise ValueError("unsupported expression")


def _fmt_number(v) -> str:
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            raise ValueError("no sensible result")
        if v == int(v) and abs(v) < 1e15:
            v = int(v)
        else:
            return f"{v:.10g}"
    return f"{v:,}"


def calculate(expression: str) -> str:
    """Evaluate an arithmetic expression exactly. Only numbers, + - * / // % **, brackets and a few maths functions."""
    expr = (expression or "").strip().lower()
    expr = expr.replace("\u00d7", "*").replace("\u00f7", "/").replace("^", "**").replace(",", "")
    expr = re.sub(r"(?<=[\d)])\s*x\s*(?=[\d(])", "*", expr)       # "1280 x 720"
    expr = re.sub(r"(\d+(?:\.\d+)?)\s*%\s*of\s*", r"(\1/100)*", expr)  # "15% of 240"
    try:
        value = _calc_node(ast.parse(expr, mode="eval").body)
        return f"Result: {_fmt_number(value)}"
    except ZeroDivisionError:
        return "Could not calculate that: it divides by zero."
    except Exception as e:
        return f"Could not calculate that: {e}."


import filefinder
find_file = filefinder.find_file
open_file = filefinder.open_file

TOOL_FUNCTIONS = {
    "calculate": calculate,
    "find_file": find_file,
    "open_file": open_file,
    "open_google_search": open_google_search,
    "open_link": open_link,
    "web_lookup": web_lookup,
    "read_page": read_page,
    "write_code": write_code,
    "open_app": open_app,
    "close_app": close_app,
    "sleep_pc": sleep_pc,
    "meow": meow,
    "set_volume": set_volume,
    "set_timer": set_timer,
    "list_timers": list_timers,
    "cancel_timers": cancel_timers,
    "pause_timer": pause_timer,
    "resume_timer": resume_timer,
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
            "name": "calculate",
            "description": "Exact calculator. Use for ANY arithmetic: adding, multiplying, percentages, powers, square roots, "
                           "unit maths. Pass a plain expression such as 1280*720, 240*15/100 or sqrt(144). Replace words like "
                           "'that' or 'the result' with the actual number from earlier in the conversation. Never do sums yourself.",
            "parameters": {"type": "object", "properties": {"expression": {"type": "string", "description": "e.g. 921600*24"}}, "required": ["expression"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "meow",
            "description": "Play a cat sound through the speakers to get the user's cat's attention. Use when the user asks to "
                           "meow at the cat, call the cat, make a cat noise, or purr. Default is one meow.",
            "parameters": {"type": "object", "properties": {"times": {"type": "integer", "description": "How many times, 1 to 5 (default 1)"}, "sound": {"type": "string", "enum": ["meow", "purr", "call"], "description": "meow (default), purr, or call (a 'pspsps' style call)"}}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_volume",
            "description": "Change the computer's speaker volume. Use for 'turn it down', 'lower the volume', 'louder', "
                           "'set the volume to 30', 'mute', 'unmute'. 'A bit' means a step of 5, 'a lot' 20.",
            "parameters": {"type": "object", "properties": {
                "action": {"type": "string", "enum": ["set", "up", "down", "mute", "unmute"]},
                "level": {"type": "integer", "description": "Volume from 0 to 100, for action set"},
                "step": {"type": "integer", "description": "How much to change it by for up or down (default 10)"}},
                "required": ["action"]},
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
            "name": "pause_timer",
            "description": "Pause a running countdown TIMER (not music) so it stops counting down until resumed. Use only when the user says 'pause the timer' or 'hold the timer'.",
            "parameters": {"type": "object", "properties": {"label": {"type": "string", "description": "Optional timer name; leave empty to pause all running timers"}}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "resume_timer",
            "description": "Resume a paused countdown timer. Use for 'resume the timer', 'continue the timer', 'start it again'.",
            "parameters": {"type": "object", "properties": {"label": {"type": "string", "description": "Optional timer name; leave empty to resume all paused timers"}}, "required": []},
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
            "name": "find_file",
            "description": "Find a file on the user's PC by name (Documents, Downloads, Desktop, Pictures, Videos, Music) and open it. "
                           "Use for 'find my CN report', 'open the latest invoice pdf', 'where's my resume', 'show it in its folder'. "
                           "It opens the best match when it is clearly the right one, otherwise it lists the closest few.",
            "parameters": {"type": "object", "properties": {
                "query": {"type": "string", "description": "The words from the file's name, plus words like pdf, latest or photo if the user said them, e.g. 'cn report pdf'"},
                "action": {"type": "string", "enum": ["auto", "open", "show"], "description": "auto = open if clearly right, else list; open = open the best match; show = highlight it in its folder"},
                "folder": {"type": "string", "description": "Only if the user named one: downloads, documents, desktop, pictures, videos or music"},
                "kind": {"type": "string", "enum": ["document", "spreadsheet", "presentation", "image", "video", "audio", "code", "archive"]}},
                "required": ["query"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_file",
            "description": "Open one of the files find_file just listed, by its file name. Use after the user picks one ('the second one', 'the pdf').",
            "parameters": {"type": "object", "properties": {"path": {"type": "string", "description": "The file name (or full path) from the list"},
                                                            "show": {"type": "boolean", "description": "True to highlight it in its folder instead of opening"}},
                           "required": ["path"]},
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
# Mojo Mini keeps the everyday tools; writing code, reading pages or the screen and finding files need a bigger model
MINI_TOOLS = {"open_app", "close_app", "play_media", "spotify_control", "set_volume", "set_timer", "cancel_timers",
              "calculate", "web_lookup", "open_google_search", "sleep_pc"}
if MINI:
    TOOL_SCHEMAS = [t for t in TOOL_SCHEMAS if t["function"]["name"] in MINI_TOOLS]


# ---------- chat loop ----------

# "Thinking" (the model reasoning silently before it answers) makes hard answers better and every answer slower.
#   JARVIS_THINK=auto (default): off for quick commands, on for hard questions (see needs_thinking below)
#   JARVIS_THINK=0: never think (fastest)     JARVIS_THINK=1: always think
THINK = os.environ.get("JARVIS_THINK", "auto").lower()
THINK_CODE = os.environ.get("JARVIS_THINK_CODE", "1") != "0"   # think while writing code files (write_code)

_QUICK = re.compile(
    r"^\s*(?:(?:hey |ok |okay |please |can you |could you |would you )*)"
    r"(open|close|launch|start|quit|exit|stop|play|pause|resume|skip|next|previous|go back|set|cancel|list|remind|find|where(?:'s| is) my|"
    r"meow|call the cat|take a nap|sleep|put the computer|search (?:google )?for|google|show me|turn|mute|unmute|"
    r"what time|what's the time|what is the time|what's the date|what day|read (?:my|the) screen|what's on (?:my|the) screen)\b", re.I)
_HARD = re.compile(
    r"\b(think|step by step|carefully|in depth|in detail|thoroughly|reason|work (?:it|this) out|"
    r"calculate|solve|prove|derive|probability|equation|integral|derivative|percent(?:age)? of|"
    r"debug|bug|error|exception|stack trace|algorithm|complexity|big o|regex|sql|recursion|refactor|optimi[sz]e|"
    r"explain (?:why|how|this|the)|why (?:does|is|do|did|would)|"
    r"compare|difference between|pros and cons|which (?:is|one|should)|should i|better (?:option|choice)|"
    r"plan|strategy|recommend|trade-?offs?|decide|advice|summari[sz]e)\b", re.I)
_ARITH = re.compile(r"\b(multiply|divide|times|plus|minus|add|subtract|sum of|percent(?:age)? of|square root|squared|cubed|"
                    r"double|half of)\b|\d\s*[-+*/x^%]\s*\d", re.I)
_MATH = re.compile(r"\d\s*[-+*/x^%]\s*\d|\d+\s*(?:times|plus|minus|divided by|multiplied by|squared|cubed)", re.I)


_CODE_ASK = re.compile(r"\b(write|code|implement|make|create)\b.{0,40}\b(function|program|script|class|algorithm|query|regex|code)\b", re.I)
_SAVE_ASK = re.compile(r"\b(save|file|\.py|\.js|\.txt|\.md)\b", re.I)


def needs_thinking(text: str):
    """True = let the model think first, False = answer fast. Only used when JARVIS_THINK=auto."""
    t = (text or "").strip()
    if _QUICK.match(t) and not re.search(r"\b(think|step by step|carefully)\b", t, re.I):
        return False   # commands: speed matters more than depth
    if _ARITH.search(t) and not re.search(r"\b(equation|solve|prove|derive|integral|probability|why|explain)\b", t, re.I):
        return False   # plain sums go to the calculator tool: exact and instant
    if _CODE_ASK.search(t):
        return not _SAVE_ASK.search(t)   # "save it as x.py" goes to write_code, which thinks on its own
    if _HARD.search(t) or _MATH.search(t):
        return True
    return len(t.split()) >= 22   # a long, involved question deserves a moment's thought


THINKING_LINES = ["Let me think that through, {t}.", "A moment while I work that out, {t}.",
                  "Give me a moment to think, {t}.", "One moment, {t}. That deserves some thought."]

# Tools whose result is the whole answer ("Opened notepad."), so we skip the second
# model call that would just rephrase it. This roughly halves the wait for actions.
DIRECT_TOOLS = {"find_file", "open_file", "calculate", "open_app", "close_app", "sleep_pc", "meow", "set_volume", "set_timer", "list_timers", "cancel_timers", "pause_timer", "resume_timer", "play_media", "spotify_control", "open_google_search", "open_link", "write_code"}

# ---- personality for those instant replies (edit these lines to change how Mojo talks) ----
# How Mojo addresses you. Override with e.g.  JARVIS_ADDRESS="sir,boss,chief"
ADDRESS = [a.strip() for a in os.environ.get("JARVIS_ADDRESS", "sir,sir,boss").split(",") if a.strip()]
OPENED = ["Right away, {t}.", "On it, {t}.", "{app} is up, {t}.", "Consider it done, {t}.",
          "As you wish, {t}.", "Opening {app} now, {t}.", "Certainly, {t}."]
OPENED_GAME = ["Good luck out there, {t}.", "Good luck out there, {t}. Do try to win one for me.",
               "Launching {app}. Good luck out there, {t}.", "Right away, {t}. Good luck out there, and don't tilt."]
CLOSED = ["Closing {app}, {t}.", "Done, {t}.", "{app} is closing, {t}.", "Consider {app} dismissed, {t}."]
SEARCHED = ["Pulling up the results, {t}.", "Searching now, {t}.", "One moment, {t}. Results coming up."]
CODED = ["Done, {t}. {file} is saved.", "{file} is written, {t}.", "All yours, {t}. {file} is ready."]
CODED_OPEN = ["Done, {t}. {file} is saved and open in your editor.", "{file} is written and open, {t}.",
               "All yours, {t}. {file} is open and ready."]
LINKED = ["Opening {site}, {t}.", "Pulling up {site}, {t}.", "Right away, {t}. {site} is on screen."]
SNAPPY = ["Try not to break anything.", "Efficient as always.", "Another day, another window.",
          "I do enjoy being useful.", "Bold choice, if I may say so."]
FOLLOWUP_CHAIN = int(os.environ.get("JARVIS_FOLLOWUP_CHAIN", "5"))  # most follow-ups in a row before he needs his name again

# "thank you", "that's enough for now", "not at the moment"...: he answers, then stops listening for follow-ups.
_CLOSERS = (
    "thank you so much", "thank you very much", "thank you", "thanks a lot", "thanks", "thank u", "cheers",
    "that's all", "thats all", "that is all", "that will be all", "that'll be all", "that's enough", "thats enough",
    "that is enough", "enough for now", "that's it", "thats it", "that is it", "that's everything",
    "not at the moment", "not right now", "not now", "not at this time", "not for now", "nothing else", "nothing more",
    "nothing for now", "no thanks", "no thank you", "no that's fine", "no that is fine", "never mind", "nevermind",
    "i'm good", "im good", "i am good", "i'm fine", "all good", "we're done", "we are done", "i'm done", "im done",
    "good night", "goodnight", "that's fine", "thats fine", "stop listening", "go to sleep", "you can stop",
    # thanks and praise in other words, and the ways of saying bye
    "thanks a bunch", "thanks a ton", "thank you kindly", "thank you for watching", "thanks for watching",
    "thx", "ty", "much appreciated", "i appreciate it", "appreciate it", "appreciated",
    "that's helpful", "thats helpful", "that was helpful", "that helps", "that works", "that's perfect", "thats perfect",
    "that's great", "thats great", "that's good", "thats good", "works for me", "got it", "understood", "noted",
    "perfect", "great", "awesome", "brilliant", "excellent", "wonderful", "fantastic", "amazing", "lovely", "cool", "nice one",
    "bye", "bye bye", "see you", "see you later", "see ya", "take care", "talk to you later", "catch you later",
)
_CLOSERS = tuple(sorted(set(_CLOSERS), key=len, reverse=True))   # longest first, so "thank you very much" goes before "thank you"
_CLOSER_FILLER = {NAME.lower(), "mojo", "sir", "boss", "please", "for", "now", "today", "mate", "buddy", "nothing", "so", "much", "very",
                  "and", "ok", "okay", "alright", "right", "well", "yes", "yeah", "no", "then", "thats", "that's",
                  # small words around a thank-you ("that was really helpful, thanks for your help")
                  "that", "this", "it", "was", "is", "really", "truly", "just", "all", "the", "a", "an", "of", "your", "you",
                  "help", "helpful", "useful", "good", "great", "perfect", "fine", "one", "job", "work", "works", "done",
                  "again", "too", "man", "bro", "dear", "kindly", "lot", "bunch", "ton", "got", "i", "i'm", "im",
                  "you've", "youve", "been", "have", "has", "being", "so", "everything", "anything", "all",
                  "oh", "ah", "aw", "hmm", "um", "uh"}


def is_closing(text: str) -> bool:
    """True when the whole message is just a sign-off ("thanks Mojo", "that's enough for now").
    A message with an actual request in it ("thanks, now open Chrome") is not."""
    t = " " + re.sub(r"[^a-z' ]+", " ", text.lower().replace("\u2019", "'")) + " "
    found = False
    for phrase in _CLOSERS:  # longest phrases are listed first, so they are removed before their short parts
        if f" {phrase} " in t:
            t = t.replace(f" {phrase} ", " ")
            found = True
    left = [w for w in t.split() if w not in _CLOSER_FILLER]
    return found and not left


# Thank-yous that END a message count as a sign-off even after a request ("open Chrome, thanks") or with one
# stray word the speech model tacked on ("thank you so much mojo goleman"): he answers, then stops listening.
_ENDERS = (
    "thank you", "thanks", "thank u", "thx", "cheers", "much appreciated", "bye", "goodbye", "bye bye", "see you",
    "see ya", "take care", "talk to you later", "catch you later", "that's all", "thats all", "that is all",
    "that will be all", "that'll be all", "that's enough", "thats enough", "that is enough", "enough for now",
    "that's it", "thats it", "nothing else", "nothing more", "not right now", "not at the moment", "not now",
    "no thanks", "i'm good", "im good", "good night", "goodnight",
)
_ENDERS = tuple(sorted(set(_ENDERS), key=len, reverse=True))
# Bare acknowledgements ("okay", "I see", "hmm"). Only counted as a sign-off when he spoke them inside the
# follow-up window and Mojo had not just asked him something (otherwise "yes" is an answer).
_ACKS = ("okay", "ok", "alright", "all right", "sure", "fine", "yeah", "yes", "yep", "yup", "hmm", "mhm", "mm",
         "i see", "makes sense", "sounds good", "sounds great", "good", "nice", "cool", "right", "no")
_ACKS = tuple(sorted(set(_ACKS), key=len, reverse=True))
_ACK_FILLER = {NAME.lower(), "mojo", "sir", "boss", "buddy", "chief", "please", "then", "so", "very", "well", "oh", "ah", "um", "uh", "really"}


def _words(text: str) -> list:
    return re.sub(r"[^a-z' ]+", " ", text.lower().replace("\u2019", "'")).split()


def ends_with_signoff(text: str) -> bool:
    s = " " + " ".join(_words(text)) + " "
    end = -1
    for phrase in _ENDERS:
        i = s.rfind(f" {phrase} ")
        if i >= 0:
            end = max(end, i + len(phrase) + 1)
    if end < 0:
        return False
    return len([w for w in s[end:].split() if w not in _CLOSER_FILLER]) <= 1


def is_ack(text: str) -> bool:
    if text.strip().endswith("?"):
        return False
    t = " " + " ".join(_words(text)) + " "
    found = False
    for phrase in _ACKS:
        if f" {phrase} " in t:
            t = t.replace(f" {phrase} ", " ")
            found = True
    return found and not [w for w in t.split() if w not in _ACK_FILLER]

WAKE_ACKS = ["Yes, {t}?", "At your service, {t}.", "I'm listening, {t}.", "How may I help, {t}?"]
SLEEPING = ["Sweet dreams, {t}. Putting the system to sleep.", "Nap time, {t}. Goodnight.",
            "Very good, {t}. Going to sleep now.", "Sleep well, {t}. I'll be here when you wake me."]
TIMER_PAUSED = ["Paused, {t}. {left}", "Held, {t}. {left}", "Timer paused, {t}. {left}"]
TIMER_RESUMED = ["Resuming, {t}. {left}", "Back under way, {t}. {left}", "Resumed, {t}. {left}"]
TIMER_SET = ["{what}, {t}.", "Done, {t}. {what}.", "{what}. I'll let you know when it's up, {t}."]
PLAYING = ["Playing now, {t}.", "Right away. Enjoy yourself, {t}.", "Coming right up, {t}.", "Playing now. Enjoy."]
MEOWED = ["Meow, {t}.", "Called, {t}. Let's see if the cat comes.", "Done, {t}. The cat has been summoned.", "Meow delivered, {t}."]
CALCULATED = ["That comes to {r}, {t}.", "{r}, {t}.", "The answer is {r}, {t}.", "It comes to {r}, {t}."]
FILE_OPENED = ["Found it, {t}. Opening {name}.", "{name} is open, {t}.", "Here you are, {t}. Opening {name}.", "Right away, {t}. {name}."]
FILE_SHOWN = ["{name} is highlighted in {folder}, {t}.", "Here it is, {t}. {name}, in {folder}."]
FILE_FOUND = ["I found {n} possibilities, {t}. The closest is {name}, in {folder}. Which one did you want?",
              "Several files fit, {t}. The best guess is {name}, in {folder}. Shall I open that, or one of the others?"]
FILE_NONE = ["I couldn't find anything like that, {t}. Try another word from the name?",
             "No luck, {t}. Nothing in your folders matches. A different word from the name might help."]
DECLINED = ["Very well, {t}. I'll leave it.", "Understood, {t}. Nothing done.", "As you wish, {t}. I'll stand by."]
GOODBYES = ["Very good, {t}. Standing down.", "Goodbye, {t}.", "Until next time, {t}."]
SIGNOFF_THANKS = ["You are most welcome, {t}.", "My pleasure, {t}.", "Any time, {t}.", "Happy to help, {t}."]
SIGNOFF_BYE = ["Goodbye, {t}.", "Until next time, {t}.", "Take care, {t}."]
SIGNOFF_OTHER = ["Very good, {t}.", "Understood, {t}. I'll be here.", "Of course, {t}. Standing by."]
QUICK_DONE = ["Done, {t}.", "Right away, {t}.", "Very good, {t}."]
VOLUME_SET = ["Volume at {v} percent, {t}.", "Done, {t}. {v} percent.", "Volume set to {v}, {t}."]
VOLUME_STEP = ["Done, {t}.", "Adjusted, {t}.", "There you are, {t}."]
MUTED = ["Muted, {t}.", "Sound off, {t}.", "All quiet, {t}."]
UNMUTED = ["Sound is back, {t}.", "Unmuted, {t}."]
FAILED = ["My apologies, {t}. {err}."]
# the active personality's own lines replace Mojo's (personality.py)
for _k, _v in PERSONA.get("lines", {}).items():
    if _k in globals() and isinstance(_v, list) and _v:
        globals()[_k] = _v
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
        m = re.match(r"Timer set for (.+?)(?: \((.+)\))?\.$", result)
        if m:
            what = f"{m.group(1)} for {m.group(2)}, starting now" if m.group(2) else f"{m.group(1)}, starting now"
            return _pick(TIMER_SET, what=what)
        return _pick(TIMER_SET, what=result.rstrip("."))
    elif name in ("pause_timer", "resume_timer") and result.startswith(("Paused", "Resumed")):
        m = re.search(r"\((.+) left\)", result)
        left = f"{m.group(1)} left." if m else ""
        return _pick(TIMER_PAUSED if result.startswith("Paused") else TIMER_RESUMED, left=left).strip()
    elif name == "play_media" and result.startswith(("Playing ", "Searching Spotify", "Showing YouTube")):
        return _pick(PLAYING)  # short and sweet: the details stay in the log, not out loud
    elif name == "spotify_control" and result in ("Paused.", "Resuming.", "Skipping.", "Going back."):
        return _pick(QUICK_DONE)
    elif name == "calculate" and result.startswith("Result: "):
        return _pick(CALCULATED, r=result[len("Result: "):])
    elif name == "set_volume" and result.startswith(("Volume set to", "Muted", "Unmuted", "Turned the volume")):
        m = re.match(r"Volume set to (\d+)", result)
        if m:
            return _pick(VOLUME_SET, v=m.group(1))
        if result.startswith("Muted"):
            return _pick(MUTED)
        return _pick(UNMUTED if result.startswith("Unmuted") else VOLUME_STEP)
    elif name == "meow" and result.startswith("Played "):
        return _pick(MEOWED)
    elif name in ("find_file", "open_file") and filefinder.LAST["kind"] in ("opened", "shown", "found", "none"):
        f = filefinder.LAST
        lines = {"opened": FILE_OPENED, "shown": FILE_SHOWN, "found": FILE_FOUND, "none": FILE_NONE}[f["kind"]]
        return _pick(lines, name=f["name"], folder=f["folder"], n=f["n"])
    elif name == "sleep_pc" and result.startswith("Putting the computer"):
        return _pick(SLEEPING)
    elif result.startswith("User declined"):
        return _pick(DECLINED)
    elif result.startswith(("Failed", "Could not", "No running", "I couldn't work")):
        return _pick(FAILED, err=result.rstrip("."))
    else:  # questions like "Did you mean...?" keep their wording
        return result
    if random.random() < 0.2:  # an occasional snappy remark
        text += " " + random.choice(SNAPPY)
    return text


def _payload(messages, use_tools, stream, think=None):
    payload = {
        "model": MODEL,
        "messages": messages,
        "stream": stream,
        "keep_alive": KEEP_ALIVE,
        "options": _model_options(),   # JARVIS_NUM_GPU=0: CPU only, as on a laptop without a graphics card
    }
    if use_tools:
        payload["tools"] = TOOL_SCHEMAS
    if THINK == "1":
        payload["think"] = True
    elif THINK == "0":
        payload["think"] = False
    else:  # auto: whatever the caller decided for this request (fast by default)
        payload["think"] = bool(think)
    return payload


REPLY_ROOM = 1200   # tokens kept free for the model's answer
_TOOLS_TOKENS = [None]


def _tokens(text) -> int:
    """A cautious token estimate (about 3 characters per token for English, JSON and code)."""
    return len(text) // 3 + 4


def _msg_tokens(m) -> int:
    n = _tokens(m.get("content") or "")
    if m.get("tool_calls"):
        n += _tokens(json.dumps(m["tool_calls"]))
    return n


def _trim_history(messages, use_tools=True):
    """Keep the conversation inside the model's context: drop the oldest exchanges first.

    The system instructions (messages[0]) and the current request (the last user message and what follows it) are
    always kept. Whole exchanges go, so a tool result is never left without the request that asked for it."""
    if len(messages) < 3:
        return 0
    if _TOOLS_TOKENS[0] is None:
        _TOOLS_TOKENS[0] = _tokens(json.dumps(TOOL_SCHEMAS))
    budget = NUM_CTX - REPLY_ROOM - (_TOOLS_TOKENS[0] if use_tools else 0) - _msg_tokens(messages[0])
    last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=len(messages) - 1)
    total = sum(_msg_tokens(m) for m in messages[1:])
    cut = 1
    while total > budget and cut < last_user:
        total -= _msg_tokens(messages[cut])
        cut += 1
        while cut < last_user and messages[cut].get("role") != "user":   # finish dropping that whole exchange
            total -= _msg_tokens(messages[cut])
            cut += 1
    if cut > 1:
        del messages[1:cut]   # in place: CONVO points at this same list
        print(f"  [memory] forgot {cut - 1} old message(s) to stay within the model's context")
    if total > budget:   # the current request alone is too big (a huge tool result): shorten its tool results
        for m in messages[1:]:
            if m.get("role") == "tool" and len(m.get("content") or "") > 3000:
                m["content"] = m["content"][:3000] + " [...]"
    return cut - 1


def chat(messages, use_tools=True, think=None):
    _trim_history(messages, use_tools)
    r = requests.post(OLLAMA_URL, json=_payload(messages, use_tools, False, think), timeout=300)
    r.raise_for_status()
    return r.json()["message"]


def chat_stream(messages, use_tools=True, on_text=None, think=None):
    """Like chat(), but prints words as they are generated (feels much faster).

    on_text, if given, also receives each piece of text (used to speak while writing).
    Returns (message, streamed) where streamed says whether any text was printed."""
    _trim_history(messages, use_tools)
    text, calls, started, think_chars = "", [], False, 0
    t_start = time.time()
    with requests.post(OLLAMA_URL, json=_payload(messages, use_tools, True, think), stream=True, timeout=300) as r:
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


def run_turn(messages, dry_run=False, tools_used=None, stream_final=False, on_text=None, think=None):
    """Keep calling the model until it stops asking for tools.

    Returns the reply text, or None if the reply was already printed while streaming."""
    for i in range(5):  # safety cap on rounds
        use_tools = i < 3  # last rounds: tools off, so it must answer instead of looping
        t0 = time.time()
        think_now = bool(think) and i == 0   # only the first decision gets to think; follow-ups after a tool stay quick
        if stream_final:
            msg, streamed = chat_stream(messages, use_tools, on_text, think_now)
        else:
            msg, streamed = chat(messages, use_tools, think_now), False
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
    ("what is 15 percent of 240?", "calculate"),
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
        threading.Thread(target=warm_up, daemon=True).start()  # GPU load runs while the speech model loads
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
    last_asked = False      # Mojo's last reply ended with a question
    print(f"{NAME} ready (model: {MODEL}). Type 'exit' to quit, '/apps' to list what I can open.")
    print(describe_catalog())
    shown_games = [CATALOG[k]["name"] if k in CATALOG else f"{k} (not found in /apps!)"
                   for k in GAME_APPS if k in CATALOG or k not in BUILTIN_GAME_APPS]
    if shown_games:
        print("Also treated as games: " + ", ".join(shown_games))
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
        _ACTIVITY[0] = time.time()
        low = user.lower()
        # A plain sign-off ("thank you", "that's all", a bare "okay" after an answer) gets a short reply with no
        # model call, no question back, and no further listening. (Sleep and stop requests still go to the model.)
        if (is_closing(user) and not re.search(r"\b(sleep|listening|stop|night)\b", low)) \
                or (from_followup and not last_asked and is_ack(user)):
            if re.search(r"\b(bye|goodbye|see you|see ya|take care|talk to you|catch you)\b", low):
                pool = SIGNOFF_BYE
            elif re.search(r"\b(thank|thanks|thx|ty|cheers|appreciate)", low):
                pool = SIGNOFF_THANKS
            else:
                pool = SIGNOFF_OTHER
            line = _pick(pool)
            print(f"{NAME.lower()}>", line)
            if speaker:
                speaker.mark_turn()
                speaker.say(line)
                speaker.flush()
                try:
                    speaker.wait()
                except KeyboardInterrupt:
                    speaker.stop()
            face_state("idle")
            followup, chain, last_asked = False, 0, False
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
            think = needs_thinking(user) if THINK == "auto" else None
            if think:
                print("  [thinking on for this one]")
                if speaker and hands_free:
                    speaker.say(_pick(THINKING_LINES))
            reply = run_turn(messages, stream_final=True, on_text=speaker.feed if speaker else None, think=think)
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
                        and (asked or voice.FOLLOWUP_ALWAYS)
                        and not is_closing(user) and not ends_with_signoff(user))  # a sign-off ends the chat
            last_asked = asked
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
