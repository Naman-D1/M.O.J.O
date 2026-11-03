# Mojo

A local, hands-free Jarvis-style desktop assistant. Runs on your own PC with [Ollama](https://ollama.com) (Gemma) — no cloud LLM.

Say **"Mojo"** and ask for something.

## What it does
- Hands-free wake word, spoken replies in a British butler voice (Kokoro "Daniel"), optional Hindi (`--hindi`)
- Web lookups, opens Google searches and links
- Opens and closes apps and games (Steam, Riot); sleeps while you play to free the GPU
- Writes code into real files (`.py`, `.cpp`, ...) and opens them in your editor
- A transparent Jarvis-style hologram ball that appears when you call its name, pulses as it speaks, turns blue while thinking
- System tray launcher that can start with Windows

## Setup (Windows, Python 3.12)
```
python -m venv venv
.\venv\Scripts\activate
pip install faster-whisper kokoro-onnx sounddevice numpy psutil pywin32 ddgs requests PySide6-Essentials
```
1. Install Ollama and pull the model used in `jarvis.py`.
2. Download the Kokoro files `kokoro-v1.0.int8.onnx` and `voices-v1.0.bin` from the [kokoro-onnx releases](https://github.com/thewh1teagle/kokoro-onnx/releases) into `voice_models/`.

## Run
```
python jarvis.py --listen --face      # hands-free with the ball
python mojo_tray.py                   # tray icon; tick "Start with Windows"
python ball.py --demo                 # preview the ball
```

## Files
| File | Purpose |
|---|---|
| `jarvis.py` | main assistant, tools, personality |
| `voice.py` | microphone, wake word, speech |
| `gamemode.py` | detects games so Mojo sleeps |
| `face.py`, `ball.py`, `ball_assets/` | the hologram ball overlay |
| `mojo_tray.py` | system tray launcher |

Ball visuals are built from a pair of Jarvis-style videos; the still rings are rebuilt in code so they can rotate.
