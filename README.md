# Mojo

**My Own Jarvis, Obviously.** A hands-free, Jarvis-style voice assistant for a Windows PC. It runs entirely on your
own machine with [Ollama](https://ollama.com): no cloud model, no subscription, nothing leaves your PC.
Say **"Mojo"** and ask for something.

[Watch the intro](docs/mojo_intro.mp4) · Built and tested on Windows 11 with an RTX 5070 (12 GB).

![The Mojo hologram ball: idle, speaking, thinking, summoned](docs/ball-states.png)

## What it can do

| | |
|---|---|
| **Talk** | Wake word, spoken replies in a calm British butler voice, follow-up questions without repeating the name, optional Hindi |
| **Apps and games** | Opens and closes Start Menu apps and Steam games; goes quiet and frees the GPU while you play |
| **Files** | "Find my CN report", "open the latest invoice pdf", "show my resume in its folder" |
| **Web** | Searches the web and answers from live results, opens links and Google searches |
| **Media** | Plays YouTube and Spotify songs; pause, resume, skip and go back with the media keys (no setup), or real Spotify playback with Premium |
| **Personalities** | Switch from the tray: **Mojo**, the calm butler, or **Poppy**, cheeky and bubbly, with her own voice, lines and look. Add your own |
| **Everyday** | Timers on a glowing HUD clock in the corner (pause, resume, a soft chime when done), volume control ("turn it down", "volume to 30", "mute"), exact maths ("what is 1280 times 720"), puts the PC to sleep, calls the cat |
| **Screen** | "Summarise this page": reads your screen with the model's vision or OCR, only when asked |
| **Code** | Writes code into real files (`.py`, `.cpp`, ...) and opens them in your editor |
| **Look** | A transparent hologram (ball, crystal, gem, constellation and more, in your colours) that appears only when you call |
| **Mojo Mini** | `--mini` runs a lighter Mojo for laptops and PCs without a big graphics card: a 3.4 GB model, about 4 to 5 GB of memory in total, CPU-only if needed ([details](#mojo-mini-for-smaller-machines)) |
| **Always on** | System tray launcher that can start with Windows and loads the model onto the GPU at boot |

## Quick start

You need Windows 10/11, a microphone and speakers, about 10 GB of free disk, and a GPU with around 12 GB of VRAM
(on a smaller machine, use [Mojo Mini](#mojo-mini-for-smaller-machines)). Use **Python 3.12**, not a newer one: newer versions have no packages
for `onnxruntime` and `kokoro-onnx`, and `av` fails to build.

**1. Get the code and install the packages**
```
git clone https://github.com/Naman-D1/M.O.J.O.git
cd M.O.J.O
py -3.12 -m venv venv
.\venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

**2. Install Ollama and the model**
Install Ollama from <https://ollama.com/download>, then:
```
ollama pull gemma4:12b
```
Any Ollama model that supports tool calling works. For a smaller GPU, pull a smaller one and set
`$env:JARVIS_MODEL="<name from ollama list>"`.

**3. Download the voice files**
Create a `voice_models` folder in the project and put these two files in it, from the
[kokoro-onnx releases](https://github.com/thewh1teagle/kokoro-onnx/releases) (*model-files-v1.0*, about 120 MB):
```
voice_models\kokoro-v1.0.int8.onnx
voice_models\voices-v1.0.bin
```
Without them Mojo falls back to a built-in Windows voice.

**4. Run it**
```
python jarvis.py --listen --face
```
Say **"Mojo, open Chrome"**. The first run downloads the speech-recognition model; the Hugging Face warnings about
symlinks are harmless.

Other ways to run: `python jarvis.py` (type to him), `--speak` (type, hear replies), `--listen` (no ball),
`--hindi` (understand spoken Hindi), `--bench` (a quick dry run of the tools).

**5. Keep him running (optional)**
```
.\venv\Scripts\python.exe mojo_tray.py
```
An icon appears in the system tray. Right-click it to pause or restart Mojo, open the log, tick **Start with
Windows**, and change the ball's shape and colours or the follow-up listening time. Choices are saved in
`mojo_settings.json`.

## Things to say

*"Mojo, open Spotify."* · *"launch Valorant"* · *"close Chrome"* · *"find my resume"* · *"play something by Coldplay"* ·
*"set a ten minute timer for tea"* · *"what is fifteen percent of 240?"* · *"what's the latest on the F1 season?"* ·
*"write a python script that renames files and save it as rename.py"* · *"what's on my screen?"* ·
*"pause the tea timer"* · *"turn the volume down a bit"* · *"take a nap"* · *"thank you"* or *"that's all"* (he answers briefly and stops listening)

Closing an app or sleeping the PC happens straight away, with no yes-or-no question. Apps are closed politely, so
they can still ask you to save.

## Personalities

Right-click the tray icon, then **Personality**. Switching restarts the assistant as someone else. Mojo is *My Own
Jarvis, Obviously*; **POPPY** is his bubbly counterpart, *Personal Overly Peppy Pal, Yay*.

| | Mojo | Poppy |
|---|---|---|
| Say | "Mojo, ..." | "Poppy, ..." |
| Voice | Calm British male (`bm_daniel`) | Bright American female (`af_bella`) |
| Way of talking | Polished butler, "sir" and "boss" | Cheeky and bubbly: "Ta-da! Spotify is open!" |
| Look | Your choice of shape and colours | A crimson constellation globe whose side discs act like ears: hops, head tilts, little tricks when idle |

Each personality keeps its own shape and colours. Everything about them is in `personality.py`; to add one, copy
the `poppy` entry. Personalities you keep to yourself can go in `personalities_local.py` (not tracked by git; see
the top of `personality.py`).

**Custom voices (optional):** a personality can speak through an RVC v2 voice model exported to ONNX. Kokoro speaks
and the model converts it. Put `<name>.onnx` (and its `.index`, if it has one) plus a ContentVec encoder
(`contentvec_768l12.onnx`) in `voice_models`, run `pip install pyworld scipy faiss-cpu`, and set `JARVIS_RVC=<name>`
in that personality's settings. The other `JARVIS_RVC_*` settings (pitch, expressiveness, index strength, smoothing)
are described at the top of `rvc_voice.py`. It runs on the CPU, or on the GPU with `onnxruntime-directml` or
`onnxruntime-gpu` installed instead of `onnxruntime`. Only use voice models you have the rights to.

## Mojo Mini (for smaller machines)

A lighter Mojo for a laptop or a PC without a big graphics card: about **4 to 5 GB of memory** in total instead of
about 12 GB of VRAM. Start it with `--mini` (or set `JARVIS_MINI=1`):
```
ollama pull qwen3.5:4b
python jarvis.py --listen --mini
```
| | Full Mojo | Mojo Mini |
|---|---|---|
| Model | gemma4:12b (about 8 GB) | qwen3.5:4b (about 3.4 GB) |
| Instructions + tools sent with every request | about 3,500 tokens | about 1,300 tokens |
| Context | 8192 | 4096 |
| Thinking | on for hard questions | off |
| Speech recognition | small.en | base.en |
| Ball | medium | low |
| Converted (RVC) voices | yes | off |

Mini keeps the everyday tools: open and close apps, play music and videos, pause and skip, volume, timers, maths,
web answers, Google search and sleep. It leaves out writing code, reading pages or the screen, and finding files;
those need the bigger model. Every setting above can still be changed on its own (for example
`JARVIS_MODEL=gemma4:e4b`), and `JARVIS_NUM_GPU=0` runs the model on the CPU only. Without a graphics card, expect
a few seconds per answer.

## Make it yours

Settings are environment variables. In PowerShell `$env:NAME="value"` lasts for that window; use `setx NAME "value"`
to keep it, then restart Mojo from the tray. `MOJO_ARGS` sets what the tray starts him with (default
`--listen --face`).

| What | Setting |
|---|---|
| Name and wake word | `JARVIS_NAME`, `JARVIS_WAKE` (extra spellings), `JARVIS_WAKE_MATCH` (1.0 = exact, lower = looser) |
| What he calls you | `JARVIS_ADDRESS="sir,sir,boss"` |
| Model | `JARVIS_MODEL`, `JARVIS_CTX` (default 8192; old exchanges are dropped to fit), `JARVIS_NUM_GPU` (0 = run the model on the CPU only), `JARVIS_KEEP_ALIVE` (default -1 = stay on the GPU) |
| Thinking | `JARVIS_THINK`: `auto` (default: only for hard questions), `0` never, `1` always |
| Voice | `JARVIS_VOICE` (`bm_daniel`, `bf_emma`, `am_adam`, ...), `JARVIS_VOICE_SPEED` (default 0.92), `JARVIS_HINDI_VOICE` (personalities set their own) |
| Microphone | `JARVIS_MIC_SENSITIVITY` (default 1.6; raise it if he misses quiet speech), `JARVIS_MIC_GAIN`, `JARVIS_SILENCE` |
| Listening | `JARVIS_FOLLOWUP` (seconds he keeps listening after an answer), `JARVIS_STT_MODEL` (`small.en` default, `small` for more accuracy) |
| Games (Fortnite is built in) | `JARVIS_GAME_APPS="valorant=VALORANT-Win64-Shipping.exe"`, `JARVIS_NOT_GAMES`, `JARVIS_GAMES=0` to turn game mode off |
| File search | `JARVIS_FIND_ROOTS="D:\Projects;E:\Notes"` adds folders (Documents, Downloads, Desktop, Pictures, Videos and Music are searched already) |
| Timer panel | `JARVIS_TIMER_STYLE` (`hud` default, or `nixie`), `JARVIS_TIMER_COLOR` (`ball` default, a name like `arc` or `crimson`, or a hex code), `JARVIS_TIMER_POS` (`bottom-right` default), `JARVIS_TIMER_SCALE` (1.0), `JARVIS_TIMER_UI=0` to turn it off |
| Ball | `JARVIS_BALL_SIZE`, `JARVIS_BALL_POS` (`bottom-right`, `top-left`, ...), `JARVIS_BALL_LINGER`, `JARVIS_BALL_QUALITY`; shape and colours from the tray |
| Search region and code folder | `JARVIS_REGION="in-en"`, `JARVIS_CODE_DIR` (default `Documents\Mojo`) |

**Mojo's personality and replies** live in `jarvis.py`: `SYSTEM_PROMPT` is how he talks in free-form answers,
and the canned lines (`OPENED`, `CLOSED`, `WAKE_ACKS`, `GOODBYES`, ...) are his instant replies after actions.
`{t}` stands for how he addresses you. Other personalities override these in `personality.py`. **Apps** he can't find go in the `APPS` dictionary.

**Cat calls:** *"Mojo, meow at the cat."* Drop your own recordings in a `sounds` folder (files starting with `meow`,
`purr` or `call`); without any he makes a synthetic meow.

## Optional: real Spotify playback (needs Premium)

Without this, "play X on Spotify" finds the song on the web, and pause, resume, next and back press your keyboard's
media keys (works with the Spotify app). With it, he starts the song directly in Spotify.

1. In the [Spotify developer dashboard](https://developer.spotify.com/dashboard) create an app with the Redirect
   URI exactly `http://127.0.0.1:8888/callback` and the *Web API* ticked.
2. `setx JARVIS_SPOTIFY_CLIENT_ID "your-client-id"`, open a new PowerShell window, then
   `python spotify.py login`.
3. Restart Mojo.

Your sign-in is saved in `.spotify_token.json` (git-ignored; never share it).

## Troubleshooting

| Symptom | Fix |
|---|---|
| `pip install` fails on `av`, `onnxruntime` or `kokoro-onnx` | Wrong Python. Use a 3.12 venv |
| `No module named 'PySide6'` | You ran it outside the venv. Use `.\venv\Scripts\python.exe` |
| First answer is slow | Keep Ollama running; the tray loads the model at startup. Check `JARVIS_KEEP_ALIVE` hasn't been changed |
| He misses you or hears noise | Adjust `JARVIS_MIC_SENSITIVITY` up or down; pick a name that isn't an everyday word |
| Silent after installing `onnxruntime-directml` | Update `voice.py`: Kokoro now always runs on the CPU (set `JARVIS_TTS_GPU=1` to try the GPU) |
| Volume control is rough | `pip install pycaw` for exact levels; without it he presses the volume keys |
| Windows shows the mic as always in use | That is the persistent mic stream; set `JARVIS_MIC_KEEP_OPEN=0` to reopen it for each request |
| `unexpected keyword argument 'game_check'` | An old `voice.py`. Replace all the `.py` files together |
| Ollama or model downloads crawl | It's the connection. Retry later, use a hotspot, or download with a multi-connection tool |

## Project layout

| File | Purpose |
|---|---|
| `jarvis.py` | The assistant: model, tools, personality, game mode |
| `voice.py` | Microphone, wake word, speech recognition, speech |
| `ball.py`, `face.py` | The hologram overlay and the state it follows |
| `mojo_tray.py` | System tray launcher, personality switch and start-with-Windows |
| `personality.py` | The personalities: name, wake word, voice, look, lines |
| `rvc_voice.py` | Optional custom voices (RVC models) |
| `gamemode.py` | Detects running and full-screen games |
| `filefinder.py` | Finds and opens files by name |
| `timerpanel.py` | The timer panel in the corner (HUD or nixie style) |
| `catcall.py` | Cat sounds |
| `spotify.py` | Optional Spotify playback |
| `docs/` | Screenshots and the intro video |

Not built yet: sending WhatsApp messages.
