# Mojo

A local, hands-free, Jarvis-style assistant for a Windows PC. It runs on your own machine with
[Ollama](https://ollama.com): no cloud LLM, no subscription. Say **"Mojo"** and ask for something.

- Hands-free wake word, spoken replies in a calm British butler voice ("sir", "boss", a dry remark now and then)
- Web search and reading pages, opens links and Google searches
- Plays a YouTube video or plays a song on Spotify (with Premium), sets timers (announced out loud), puts the PC to sleep when you say "take a nap"
- Opens and closes apps and games (Steam, Riot, Start Menu apps)
- Game mode: goes quiet while you play so it doesn't waste your GPU, wakes when you stop
- Reads your screen and summarises it ("Mojo, summarise this page"): uses the model's vision if it has it, otherwise OCR. Only looks when you ask; nothing is saved
- Writes code into real files (`.py`, `.cpp`, ...) and opens them in your editor
- A transparent Jarvis-style hologram ball that appears only when you call its name
- System tray launcher that can start with Windows
- Optional Hindi (`--hindi`), with English as the default

**Demo:** [mojo_intro.mp4](mojo_intro.mp4): Mojo introduces himself (41 s).

![The Mojo hologram ball: idle, speaking, thinking, summoned](docs/ball-states.png)

*The ball in four states: resting, speaking (bigger and brighter), thinking (blue), and the ring that bursts out when you call his name.*

Everything marked **PERSONALISE THIS** is a place where you can make the assistant yours: its name, voice,
personality, apps, games and look.

---

## 0. What you need

| Thing | Notes |
|---|---|
| Windows 10/11 | Several parts (app launching, game detection, tray startup) are Windows-only |
| A GPU with ~12 GB VRAM | Built on an RTX 5070 12 GB. A smaller GPU works with a smaller model (see step 3) |
| A microphone and speakers | Wake word and replies |
| **Python 3.12** | Use 3.12, **not** the newest Python. Newer versions had no wheels for `onnxruntime` / `kokoro-onnx` and `av` failed to build |
| ~10 GB free disk | Model, voices, speech recognition |

---

## 1. Get the code

```
git clone https://github.com/Naman-D1/M.O.J.O.git
cd M.O.J.O
```

(or download the ZIP from GitHub and extract it). The rest of this guide runs from inside this folder.

---

## 2. Make a Python 3.12 virtual environment

```
py -3.12 -m venv venv
.\venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

If `py -3.12` says it can't find 3.12, install Python 3.12 from python.org first. You do **not** need to remove your
newer Python; the `py -3.12` launcher picks the right one. Use this venv for everything below.

What each package does: `faster-whisper` hears you, `kokoro-onnx` speaks, `sounddevice` is the mic/speaker,
`psutil` + `pywin32` find apps and games, `ddgs` is web search, `PySide6-Essentials` draws the ball and the tray
icon (`av`, used by the ball, comes with `faster-whisper`).

---

## 3. Install Ollama and the model

1. Download and install Ollama from <https://ollama.com/download> (the Windows installer).
2. Pull the model Mojo uses:
   ```
   ollama pull gemma4:12b
   ```
3. Check it answers: `ollama run gemma4:12b`, say hi, then `/bye`.

**PERSONALISE THIS: the model.** Mojo defaults to `gemma4:12b`, which fit a 12 GB card comfortably and supports tool
calling. Use any Ollama model that supports tools. For a smaller GPU, pull a smaller tool-capable model from the Ollama library and point Mojo at it:
```
$env:JARVIS_MODEL="<name of the model you pulled>"   # check it with: ollama list
```
Ollama starts with Windows by default, which is what the startup feature relies on.

> **Slow download?** If Ollama or the model crawls (tens of KB/s), it was the connection to ollama.com / GitHub, not
> your PC. What worked: retry later, try a phone hotspot, or download with a multi-connection tool (aria2 with
> `-x16`) and install the `.exe` by hand.

---

## 4. Download the voice files

Mojo's speech uses Kokoro. Create a `voice_models` folder next to `jarvis.py` and put these two files in it
(from the [kokoro-onnx releases page](https://github.com/thewh1teagle/kokoro-onnx/releases), under *model-files-v1.0*):

```
voice_models\kokoro-v1.0.int8.onnx
voice_models\voices-v1.0.bin
```

These are about 120 MB, which is why they're not in the repo (`voice_models/` is git-ignored).

**PERSONALISE THIS: the voice.** The default is the British male voice `bm_daniel` at speed `0.92`:
```
$env:JARVIS_VOICE="bm_daniel"      # other Kokoro voices work: bf_emma, am_adam, af_heart, ...
$env:JARVIS_VOICE_SPEED="0.92"     # lower = calmer and slower
$env:JARVIS_HINDI_VOICE="hm_omega" # Hindi: hm_omega, hm_psi (male); hf_alpha, hf_beta (female)
```
If Kokoro isn't set up yet, Mojo falls back to a built-in Windows voice (set a different one with
`JARVIS_SAPI_VOICE`, for example `Zira`, and `JARVIS_SAPI_RATE` from -10 to 10).

---

## 5. First run: type to him, then talk to him

With the venv active:

```
python jarvis.py --bench        # a quick dry run of the tools and model
python jarvis.py                # type to Mojo
python jarvis.py --speak        # type to Mojo, hear replies
python jarvis.py --listen       # hands-free: say "Mojo", then your request
```
The first `--listen` run downloads the speech-recognition model (`small.en`). The Hugging Face warnings about
symlinks and unauthenticated downloads are harmless.

Try: *"Mojo, open Chrome."*, *"Mojo, what's the latest on ...?"*, *"Mojo, write a Python script that renames files."*

**PERSONALISE THIS: the wake word.** The name is also the wake word:
```
$env:JARVIS_NAME="Mojo"
$env:JARVIS_WAKE="mojo,mo jo"      # extra spellings Whisper may produce for your name
$env:JARVIS_WAKE_MATCH="0.8"       # 1.0 = exact only; lower = more forgiving
```
A short, distinctive name works best. Names that collide with common words or names in your household get
triggered by ordinary conversation, which is why Mojo was chosen over a few other names.

**Tuning the listening:** `JARVIS_SILENCE` (seconds of silence before it stops recording your request, default
3), `JARVIS_FOLLOWUP` (seconds it keeps listening after a reply, default 0 = it only answers when you say its name),
`JARVIS_STT_MODEL` (use `small` or a bigger one for better accuracy; `small.en` is English-only and fast).

---

## 6. Make it yours: personality

Open `jarvis.py` and edit these:

- **`SYSTEM_PROMPT`** (near the top): Mojo's personality. **PERSONALISE THIS**: it's written as a calm, polished
  butler in the spirit of the Iron Man assistants, who calls you "sir" or "boss" and makes a dry remark about one
  reply in four. Change the tone (formal, friendly, sarcastic), the nicknames, how often the jokes appear.
- **`ADDRESS`** (or `$env:JARVIS_ADDRESS="sir,sir,boss"`): what he calls you. **PERSONALISE THIS**:
  put your own nickname.
- **Canned lines** (`OPENED`, `OPENED_GAME`, `CLOSED`, `SNAPPY`, `WAKE_ACKS`, `GOODBYES`):
  the instant replies when it opens an app, wishes you luck, or acknowledges its name. **PERSONALISE THIS**:
  rewrite them in your own voice. `{t}` is how it addresses you, `{app}` is the app name.
- **Search region:** `$env:JARVIS_REGION="in-en"` (use `us-en`, `uk-en`, ...). **PERSONALISE THIS.**
- **Where code files go:** `JARVIS_CODE_DIR` (default `Documents\Mojo`); `JARVIS_OPEN_CODE=0` stops it opening
  the file in your editor after writing it.

---

## 7. Make it yours: apps and games

Mojo finds apps by reading your Start Menu shortcuts and your Steam library, so most things work with no setup:
*"Mojo, open Spotify."*, *"Mojo, launch <any Steam game>."*

- **Add apps it can't find:** edit the `APPS = { ... }` dictionary in `jarvis.py`. **PERSONALISE THIS.**
- **Non-Steam games (Riot / Valorant, Minecraft, ...):** tell game mode which ones count as games, and the
  program name to watch (find it in Task Manager > Details):
  ```
  $env:JARVIS_GAME_APPS="valorant=VALORANT-Win64-Shipping.exe,minecraft"
  ```
  For Riot games, opening the Riot Client (already in your Start Menu) is the simplest fit.
- **Apps that aren't games:** `JARVIS_NOT_GAMES="blender,krita"` (Wallpaper Engine is excluded by default).
- **Steam in a custom location:** `JARVIS_STEAM_PATH`.
- **Game mode:** when Mojo launches a game, or a fullscreen game is running, it stops listening and frees the
  GPU, then wakes when you quit. Turn off with `JARVIS_GAMES=0`; keep the model loaded with `JARVIS_FREE_GPU=0`.
  `JARVIS_GAME_GRACE` (default 180 s) is how long it waits for a launched game to appear.

---

## 8. The hologram face

```
python ball.py --demo               # preview: summon, think, talk, fade, in a loop
python jarvis.py --listen --face    # the real thing
```
The ball is invisible until you say its name, turns from gold to blue while it thinks, swells and shrinks as it
speaks, and fades out a moment after it finishes. It never takes focus or mouse clicks. It is drawn entirely in
code: a swirling cloud of light streaks around a bright core, an equator ring that spins and tips toward you, an
outermost circle that turns the other way, and two inner circles that counter-rotate.

(Optional) `ball.py` can also play a video-based ball if a `ball_assets/` folder is present. That folder isn't
part of this repo, because the animation it was made from belongs to someone else. Without it, the generated ball
above is used automatically.

**PERSONALISE THIS: the look.**
```
$env:JARVIS_BALL_SIZE="420"          # window size in pixels
$env:JARVIS_BALL_POS="bottom-right"  # bottom-left, top-right, top-left, center
$env:JARVIS_BALL_LINGER="2.5"        # seconds it stays after speaking
$env:JARVIS_BALL_QUALITY="medium"    # low | medium | high
$env:JARVIS_RING_SPIN="0.7"          # equator ring speed (radians/s; negative = other way)
$env:JARVIS_OUTER_SPIN="-0.45"       # outermost circle speed
```
The ball colours are the `GOLD` and `ICE` palettes near the top of `ball.py`. **PERSONALISE THIS:** pick your own colours.

---

## 9. Run it all the time: system tray + start with Windows

```
python mojo_tray.py
```
An orange dot appears in the system tray near the clock (click the `^` arrow if hidden; drag it out to pin it).
Right-click it:

- **Pause / Resume**: stops Mojo completely (frees mic and GPU) or brings him back
- **Restart**, **Open log** (output goes to `mojo.log` because there's no terminal window)
- **Start with Windows**: tick this and Mojo launches hidden at every login

Run it from the venv so Windows remembers the right Python:
```
.\venv\Scripts\python.exe mojo_tray.py
```
At boot it waits (up to 3 minutes) for Ollama before starting, and stops retrying with a warning if it crashes
three times in a row. **PERSONALISE THIS:** `$env:MOJO_ARGS="--listen --face --hindi"` changes what it starts with.
(Environment variables set in a PowerShell window only last for that window. To make a setting permanent,
use Windows' *Edit environment variables for your account*, or `setx NAME "value"`, then restart Mojo from the tray.)

---

## 10. Optional

- **Hindi:** `python jarvis.py --listen --hindi`. English stays the default; say *"say that in Hindi"* for one
  reply, or *"keep talking in Hindi"*. Hindi replies are written in Devanagari because the voice can only read that.
  It uses the slower multilingual speech model.
- **Faster replies:** hidden "thinking" is **off** by default (it added ~4-5 s before the first word). Turn it back
  on with `$env:JARVIS_THINK="1"`.
- **Hide the timing lines:** `JARVIS_TIMING=0`.
- **Context size:** `JARVIS_CTX` (default 16384; the Ollama default is too small for tool use).

### Spotify: really play songs (optional, needs Premium)
Without this, "play X on Spotify" just opens a search. With it, Mojo finds the song and starts it playing, and
"pause", "next song" and "go back" work too. Spotify only allows playback control for **Premium** accounts.

1. Go to the [Spotify developer dashboard](https://developer.spotify.com/dashboard) and create an app.
   Set the Redirect URI to exactly `http://127.0.0.1:8888/callback` (`localhost` is rejected) and tick *Web API*.
2. Copy the app's Client ID, then in PowerShell (venv active):
   ```
   setx JARVIS_SPOTIFY_CLIENT_ID "your-client-id"
   ```
   Open a **new** PowerShell window, then link your account once:
   ```
   python spotify.py login
   python spotify.py play "blinding lights"      # test it
   ```
3. Restart Mojo. If Spotify isn't open on any device, Mojo starts the desktop app first.

The sign-in is saved in `.spotify_token.json` (git-ignored: never share or commit it). If anything fails, Mojo
falls back to opening the track.

---

## Troubleshooting (things that actually went wrong)

| Symptom | Fix |
|---|---|
| `pip install` fails building `av`, or no matching `onnxruntime` / `kokoro-onnx` | You're on a too-new Python. Use a 3.12 venv (step 2) |
| `ModuleNotFoundError: No module named 'PySide6'` | You ran it outside the venv. Run `.\venv\Scripts\python.exe ...` |
| `TypeError ... unexpected keyword argument 'game_check'` | Old copy of `voice.py`. Replace all the `.py` files together |
| It talks Hindi as text but stays silent | Update to the current `voice.py` (Devanagari is now spoken) |
| It answers to random conversation | Keep `JARVIS_FOLLOWUP` at 0 and pick a name that isn't a common word |
| It won't respond while recording a video on the same machine | Screen recorders can take over the microphone; use a separate mic or record without audio |
| Search answers look outdated | It reads live search results; ask for a specific source, or name the date you care about |
| Ollama / downloads are very slow | See the note in step 3 |

---

## Files

| File | Purpose |
|---|---|
| `jarvis.py` | The assistant: model, tools (apps, web, code, timers, media, sleep), personality, game mode |
| `voice.py` | Microphone, wake word, speech recognition and speech |
| `gamemode.py` | Detects running and fullscreen games |
| `face.py` | Sends state (listening / thinking / speaking) to the ball |
| `ball.py` | The hologram overlay |
| `mojo_tray.py` | System tray launcher and start-with-Windows |
| `spotify.py` | Optional: real Spotify playback through your Premium account |
| `requirements.txt` | Python packages |
| `mojo_intro.mp4`, `docs/` | Demo video and screenshots |

Not built yet: sending WhatsApp messages.
