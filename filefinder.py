"""
File finder for Mojo (Windows, also works on macOS/Linux).

  "find my CN report"        "open the latest invoice pdf"        "show my resume in the folder"
  "what's my newest download"   "find the photo from goa in pictures"

Mojo searches your Documents, Downloads, Desktop, Pictures, Videos and Music folders (and OneDrive copies of
them), ranks matches by how well the file name fits, and opens the best one when it is clearly the right one.
When it isn't clear he lists the closest few and asks which. Programs and scripts (.exe, .bat, .ps1 ...) are
never launched from here; they are only shown in their folder.

Add folders with:   JARVIS_FIND_ROOTS="D:\\Projects;E:\\Notes"      (separate with ; on Windows, : elsewhere)
"""

import difflib
import os
import platform
import re
import subprocess
import time

SEARCH_SECONDS = float(os.environ.get("JARVIS_FIND_SECONDS", "4"))
MAX_FILES = 200_000
SHOW_TOP = 5

KINDS = {
    "document": {".doc", ".docx", ".pdf", ".txt", ".md", ".rtf", ".odt"},
    "spreadsheet": {".xls", ".xlsx", ".csv", ".ods"},
    "presentation": {".ppt", ".pptx", ".key", ".odp"},
    "image": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".heic"},
    "video": {".mp4", ".mkv", ".mov", ".avi", ".webm"},
    "audio": {".mp3", ".wav", ".flac", ".m4a", ".ogg"},
    "code": {".py", ".js", ".ts", ".java", ".c", ".cpp", ".h", ".cs", ".html", ".css", ".json", ".ipynb", ".sql", ".go", ".rs"},
    "archive": {".zip", ".rar", ".7z", ".tar", ".gz"},
}
# Never launched from here, only revealed in their folder.
RISKY = {".exe", ".bat", ".cmd", ".com", ".msi", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".scr", ".lnk",
         ".reg", ".jar", ".dll", ".hta", ".cpl", ".msc", ".sh", ".command", ".appimage", ".apk"}
# Words that only describe the request ("find my latest report file").
STOP = {"my", "the", "a", "an", "file", "files", "doc", "document", "documents", "latest", "newest", "recent",
        "last", "find", "open", "show", "me", "of", "for", "called", "named", "folder", "please", "that", "i",
        "from", "in", "on", "to", "and", "one", "all", "any", "some", "new", "old"}
EXT_WORDS = {w: "." + w for w in ("pdf", "docx", "doc", "txt", "md", "xlsx", "xls", "csv", "pptx", "ppt", "png", "jpg",
                                    "jpeg", "gif", "mp4", "mkv", "mp3", "wav", "py", "js", "zip", "ipynb", "json")}
KIND_WORDS = {"photo": "image", "photos": "image", "picture": "image", "pictures": "image", "image": "image",
              "images": "image", "screenshot": "image", "screenshots": "image", "video": "video", "videos": "video",
              "song": "audio", "songs": "audio", "music": "audio", "audio": "audio", "spreadsheet": "spreadsheet",
              "presentation": "presentation", "slides": "presentation", "slide": "presentation",
              "script": "code", "code": "code", "archive": "archive"}
FOLDER_WORDS = {"downloads": "Downloads", "download": "Downloads", "documents": "Documents", "desktop": "Desktop",
                "pictures": "Pictures", "videos": "Videos", "music": "Music"}
SKIP_DIRS = {".git", ".svn", "node_modules", "__pycache__", "venv", ".venv", "env", "site-packages", ".idea",
             ".vscode", "appdata", "$recycle.bin", "system volume information", "windows", "program files",
             "program files (x86)", ".cache", "backups"}

# What the last search found, so jarvis.py can say it naturally. Also the only paths open_file will open.
LAST = {"kind": "", "name": "", "folder": "", "n": 0}
_offered = {}


def _roots(folder=None):
    home = os.path.expanduser("~")
    names = ["Documents", "Downloads", "Desktop", "Pictures", "Videos", "Music"]
    if folder:
        names = [FOLDER_WORDS.get(folder.lower(), folder)]
    roots = []
    for base in {home, os.path.join(home, "OneDrive")}:
        for n in names:
            p = os.path.join(base, n)
            if os.path.isdir(p) and p not in roots:
                roots.append(p)
    if not folder:
        for extra in os.environ.get("JARVIS_FIND_ROOTS", "").split(os.pathsep):
            if extra.strip() and os.path.isdir(extra.strip()) and extra.strip() not in roots:
                roots.append(extra.strip())
    return roots


def _words(s: str):
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)
    return [w for w in re.split(r"[^a-zA-Z0-9]+", s.lower()) if w]


def _tokens(query: str):
    """(search words, extension filter, kind filter, folder hint, wants newest)."""
    ws = _words(query)
    newest = any(w in ("latest", "newest", "recent", "last") for w in ws)
    exts, kind, folder, words = set(), None, None, []
    for w in ws:
        if w in STOP:
            continue
        if w in EXT_WORDS:
            exts.add(EXT_WORDS[w])
        elif w in FOLDER_WORDS and re.search(rf"\b(in|from)\s+(my\s+|the\s+)?{w}\b", query.lower()):
            folder = w
        elif w in KIND_WORDS:
            kind = kind or KIND_WORDS[w]
        else:
            words.append(w)
    if not folder and words and all(w in FOLDER_WORDS for w in words):   # "my latest download", "newest pdf downloads"
        folder, words = words[0], []
    return words, exts, kind, folder, newest


def _score(words, stem_words, stem, path_words):
    total = 0.0
    for t in words:
        if t in stem_words:
            total += 3
        elif t in stem:
            total += 2
        elif len(t) >= 4 and difflib.get_close_matches(t, stem_words, n=1, cutoff=0.82):
            total += 1.5
        elif t in path_words:
            total += 0.7
        else:
            return 0.0                      # every word has to turn up somewhere
    if " ".join(words) == " ".join(stem_words):
        total += 2
    return total


def search(query: str, folder: str = "", kind: str = ""):
    """Ranked [(score, mtime, path)] for the query, plus the parsed (words, newest)."""
    words, exts, qkind, qfolder, newest = _tokens(query)
    kind = (kind or qkind or "").lower()
    if kind and kind not in KINDS:
        kind = KIND_WORDS.get(kind, "")
    allowed = set(exts) or (KINDS[kind] if kind else None)
    hits, seen, t0, count = [], set(), time.time(), 0
    for root in _roots(folder or qfolder):
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS and not d.startswith(".")]
            depth = dirpath[len(root):].count(os.sep)
            path_words = set(_words(os.path.basename(dirpath)))
            for fn in files:
                count += 1
                if fn.startswith((".", "~$")):
                    continue
                ext = os.path.splitext(fn)[1].lower()
                if allowed is not None and ext not in allowed:
                    continue
                full = os.path.join(dirpath, fn)
                key = os.path.normcase(os.path.realpath(full))
                if key in seen:
                    continue
                stem = os.path.splitext(fn)[0]
                sw = _words(stem)
                if words:
                    s = _score(words, sw, " ".join(sw), path_words)
                    if s <= 0:
                        continue
                    s -= 0.05 * depth
                else:
                    s = 1.0
                try:
                    m = os.path.getmtime(full)
                except OSError:
                    continue
                seen.add(key)
                hits.append((s, m, full))
            if count > MAX_FILES or time.time() - t0 > SEARCH_SECONDS:
                break
        if count > MAX_FILES or time.time() - t0 > SEARCH_SECONDS:
            break
    if newest or not words:   # the newest wins, among names that fit about equally well
        hits.sort(key=lambda h: (-round(h[0]) if words else 0, -h[1]))
    else:
        hits.sort(key=lambda h: (-h[0], -h[1]))
    return hits, words, newest


def _say_name(path: str) -> str:
    stem = os.path.splitext(os.path.basename(path))[0]
    return re.sub(r"\s+", " ", re.sub(r"[_\-.]+", " ", stem)).strip()[:60]


def _folder_name(path: str) -> str:
    return os.path.basename(os.path.dirname(path)) or "its folder"


def _reveal(path: str):
    system = platform.system()
    if system == "Windows":
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    elif system == "Darwin":
        subprocess.Popen(["open", "-R", path])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(path)])


def _launch(path: str):
    system = platform.system()
    if system == "Windows":
        os.startfile(path)   # noqa: the file's own default app, never a command line
    elif system == "Darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def _open_or_show(path: str, show: bool = False) -> str:
    risky = os.path.splitext(path)[1].lower() in RISKY
    try:
        if show or risky:
            _reveal(path)
            LAST.update(kind="shown", name=_say_name(path), folder=_folder_name(path), n=1)
            note = " (programs and scripts are only shown, never launched)" if risky and not show else ""
            return f"Showed {path} in its folder{note}."
        _launch(path)
    except Exception as e:
        LAST.update(kind="error", name=_say_name(path), folder="", n=0)
        return f"Could not open {os.path.basename(path)}: {e}"
    LAST.update(kind="opened", name=_say_name(path), folder=_folder_name(path), n=1)
    return f"Opened {path}."


def find_file(query: str, action: str = "auto", folder: str = "", kind: str = "") -> str:
    """Search, then open the best match when it is clearly the one."""
    if not (query or "").strip() and not kind:
        LAST.update(kind="none", name="", folder="", n=0)
        return "No file name was given. Ask what to look for."
    hits, words, newest = search(query, folder, kind)
    if not hits:
        LAST.update(kind="none", name="", folder="", n=0)
        return f"No files matched '{query}'."
    _offered.clear()
    top = hits[:SHOW_TOP]
    for _, _, p in top:
        _offered[os.path.normcase(p)] = p
    lines = [f"{i}. {os.path.basename(p)}  [{os.path.dirname(p)}]  modified {time.strftime('%d %b %Y', time.localtime(m))}"
             for i, (_, m, p) in enumerate(top, 1)]
    best = hits[0]
    clear = (len(hits) == 1 or best[0] - hits[1][0] >= 1.0 or newest or not words)
    if action in ("open", "show") or (action == "auto" and clear):
        opened = _open_or_show(best[2], show=(action == "show"))
        extra = f" {len(hits) - 1} other match(es) were found." if len(hits) > 1 and not newest else ""
        return opened + extra
    LAST.update(kind="found", name=_say_name(best[2]), folder=_folder_name(best[2]), n=len(hits))
    return f"Found {len(hits)} possible files; none is clearly the one. Closest first:\n" + "\n".join(lines)


def open_file(path: str, show: bool = False) -> str:
    """Open one of the files find_file just listed (nothing else can be opened this way)."""
    p = _offered.get(os.path.normcase(os.path.normpath(path or "")))
    if p is None:   # also accept a bare file name from the list
        base = os.path.basename(path or "").lower()
        p = next((v for v in _offered.values() if os.path.basename(v).lower() == base), None)
    if p is None or not os.path.exists(p):
        LAST.update(kind="none", name="", folder="", n=0)
        return "That file wasn't in the list I just found. Search for it again."
    return _open_or_show(p, show)
