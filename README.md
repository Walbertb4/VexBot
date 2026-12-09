<div align="center">

# VE.X. (`VexBot`)

**Self-hosted Discord voice assistant, YouTube music player, real-time TTS overlay, and server-aware Discord agent powered by Gemini 3.8 Live and local `sherpa-onnx` wake-word detection.**

[![Hits](https://hits.sh/github.com/Walbertb4/VexBot.svg?style=flat-square&label=views&color=5865F2)](https://hits.sh/github.com/Walbertb4/VexBot/)
[![Stars](https://img.shields.io/github/stars/Walbertb4/VexBot?style=flat-square&color=5865F2)](https://github.com/Walbertb4/VexBot/stargazers)
[![Last Commit](https://img.shields.io/github/last-commit/Walbertb4/VexBot?style=flat-square&color=2ea043)](https://github.com/Walbertb4/VexBot/commits/main)
[![Repo Size](https://img.shields.io/github/repo-size/Walbertb4/VexBot?style=flat-square&color=6e7681)](https://github.com/Walbertb4/VexBot)
[![License: MIT](https://img.shields.io/github/license/Walbertb4/VexBot?style=flat-square&color=blue)](LICENSE)

[![Python](https://img.shields.io/badge/Python-3.12--3.14-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![discord.py](https://img.shields.io/badge/discord.py-2.7.1-5865F2?style=flat-square&logo=discord&logoColor=white)](https://discordpy.readthedocs.io/)
[![Gemini Live](https://img.shields.io/badge/Gemini-3.8%20Live%20%26%204%20Hydrogen-4285F4?style=flat-square&logo=google&logoColor=white)](https://ai.google.dev/)
[![sherpa-onnx](https://img.shields.io/badge/Wake--Word-sherpa--onnx-005CED?style=flat-square)](https://github.com/k2-fsa/sherpa-onnx)

</div>

---

## Overview

VE.X. is a modular Discord voice and music bot designed to run cleanly on both Windows desktops and lightweight 2 GB RAM Ubuntu servers. It combines local, zero-cost wake-word spotting (`"Vex"`) with bidirectional **Gemini 3.8 Live** voice conversations, YouTube audio streaming, instant `edge-tts` voice overlays, Discord server tools, and a full-width persistent **Components V2** control panel.

### Core Capabilities

- **Local Wake-Word & Continuous Live Voice**
  - On-device `sherpa-onnx` 3M Zipformer keyword spotter (`"Vex"`) with per-speaker streams and Discord DAVE end-to-end voice decryption (`davey==0.1.7`).
  - Switch between low-overhead wake-word standby and hands-free continuous **Gemini 3.8 Live** sessions with sliding-window context compression.
- **Single Voice Owner & FIFO AI Queue**
  - Centralized `VoiceCoordinator` prevents cross-cog voice collisions.
  - `WakeWord`, `LiveSession`, and `/askvoice` share a strict per-guild FIFO speech queue; `/read` TTS bypasses the queue and mixes immediately over active audio.
- **Independent Live Volume Mixing (0–1000%)**
  - `MixingAudioSource` automatically ducks music while VE.X. or TTS speaks, with separate live-adjustable volumes for **Music**, **AI Voice**, **Wake Chime**, and **TTS** persisted in `settings.json`.
- **Full-Width Persistent Control Panel (`/setup-panel`)**
  - Built with Discord Components V2 (`LayoutView` + `Container` + `Section` + `Thumbnail`).
  - Displays live voice status, current track with cover thumbnail, grouped session/music/settings controls, direct multi-line memory editor modal, `24/7 Stay` auto-rejoin toggle, and a `Restart` button.
  - Enforces single-message discipline by automatically removing extra messages posted in the panel channel.
- **Dedicated Public Log Channel (`/setup-log`)**
  - Optional open chat channel where users can converse while VE.X. posts public Now Playing embeds, playlist updates, `/askvoice` transcripts, and voice-triggered action logs.
- **Permission-Checked Discord Agent Tools**
  - Control music, inspect channels/voice members, read recent channel messages, post messages, or move/mute/disconnect voice members by voice command — enforced against both bot and speaker Discord permissions.

---

## Architecture

```text
VexBot/
├── main.py                      # Entry point (intents, cog loading, persistent view, 24/7 auto-rejoin, restart loop)
├── requirements.txt             # Pinned top-level dependencies (davey==0.1.7)
├── .env.example                 # Environment variable template
├── docs/
│   ├── ARCHITECTURE.md          # System design, invariants, and permission matrix
│   ├── PLAN.md                  # Rewrite plan and completion log
│   └── vex.service              # Production Ubuntu systemd unit
├── src/vex/
│   ├── settings.py              # Per-guild persistent GuildSettings (settings.json)
│   ├── memory.py                # Selective long-term fact store (memory.json)
│   ├── audio.py                 # MixingAudioSource, StreamingPCMAudioSource, chime, resampler
│   ├── wake_word.py             # Shared sherpa-onnx VexWakeWord + per-speaker VexWakeStream
│   ├── voice_coordinator.py     # Single VoiceRecvClient owner, FIFO AI queue, live volumes, log helper
│   ├── tools.py                 # 14 Gemini Live NON_BLOCKING Discord & music tools
│   ├── live_sessions.py         # DaveGeminiSink, WakeWordSession, LiveSession
│   ├── panel.py                 # Components V2 VexPanelView & modals
│   └── cogs/
│       ├── music.py             # YouTube playback, queue, prefetch, music slash commands
│       ├── tts.py               # /read immediate edge-tts overlay
│       ├── ai.py                # /ask (gemini-4-hydrogen) & /askvoice (FIFO voice reply)
│       ├── live.py              # /join, /live start|stop, /memory
│       └── panel.py             # /setup-panel, /setup-log, panel channel cleaner
└── tests/                       # Unit test suite (38 tests)
```

---

## Prerequisites

- **Python** 3.12, 3.13, or 3.14
- **FFmpeg** installed and available in `PATH` (`libopus0` required on Linux)
- **Discord Bot Token** from the [Discord Developer Portal](https://discord.com/developers/applications) with **Message Content Intent** enabled under *Bot -> Privileged Gateway Intents*
- **Gemini API Key** from [Google AI Studio](https://aistudio.google.com/apikey)

---

## Quick Start

### 1. Clone and Install

**Windows (PowerShell):**
```powershell
git clone https://github.com/Walbertb4/VexBot.git
cd VexBot
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
Copy-Item .env.example .env
```

**Ubuntu / Debian:**
```bash
sudo apt update && sudo apt install -y ffmpeg libopus0 python3-venv git
git clone https://github.com/Walbertb4/VexBot.git ~/specbot
cd ~/specbot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

### 2. Configure `.env`

```env
DISCORD_TOKEN=your_bot_token_here
DISCORD_GUILD_ID=123456789012345678
GEMINI_API_KEY=your_gemini_api_key_here
```

- `DISCORD_GUILD_ID` is optional; setting it enables instant slash command sync for that server.
- On first wake-word startup, the 3M `sherpa-onnx` model is downloaded and verified automatically into `models/wake/`.

### 3. Run

```bash
# Linux / macOS
.venv/bin/python main.py

# Windows PowerShell
.venv\Scripts\python.exe main.py
```

### 4. Production Deployment on Ubuntu (`systemd`)

```bash
sudo cp ~/specbot/docs/vex.service /etc/systemd/system/vex.service
sudo sed -i "s/YOUR_USER/$USER/g" /etc/systemd/system/vex.service
sudo systemctl daemon-reload
sudo systemctl enable --now vex
journalctl -u vex -f
```

---

## Commands Reference

### Control Panel & Logs

| Command | Permission | Description |
|---|---|---|
| `/setup-panel` | `Manage Server` | Designates the current channel as VE.X.'s single-message persistent control room. |
| `/setup-log` | `Manage Server` | Designates the current channel as VE.X.'s public activity and transcript log channel. |
| `/help` | Everyone | Displays the ephemeral command reference. |

### Music

| Command | Description |
|---|---|
| `/play <query> [volume]` | Play a YouTube search query, video URL, or playlist URL (`0–1000%`). |
| `/skip [count] [all]` | Skip the current track, multiple tracks, or clear the entire queue. |
| `/pause` / `/resume` | Pause or resume current playback. |
| `/stop` | Stop playback, clear the queue, and disconnect from voice. |
| `/queue` | View the paginated music queue. |
| `/shuffle` | Shuffle upcoming tracks in the queue. |
| `/loop <off\|track\|queue>` | Set loop mode. |
| `/remove <position>` | Remove a queued track by 1-based position. |
| `/volume <0-1000>` | Adjust live music volume (persisted per guild). |

### Voice Assistant, TTS & AI

| Command | Description |
|---|---|
| `/join [voice] [language] [sensitivity]` | Join your voice channel in `"Vex"` wake-word standby. |
| `/live start [voice] [language]` | Start continuous hands-free Gemini Live voice conversation. |
| `/live stop` | Stop active wake-word or continuous live listening. |
| `/read <text> [voice] [volume]` | Read text aloud immediately as an overlay (`edge-tts`, bypasses AI queue). |
| `/ask <question>` | Ask VE.X. a text question (`gemini-4-hydrogen`). |
| `/askvoice <question> [voice] [language]` | Ask VE.X. and stream the spoken reply in voice (queued via FIFO). |
| `/memory [show\|add\|remove\|clear] [text]` | Manage VE.X.'s persistent long-term memory facts. |

### Voice Agent Tools (Hands-Free via `"Vex, ..."`)

- **Music:** `play_music`, `skip_music`, `stop_music`, `set_volume`, `get_music_queue`
- **Memory:** `remember_fact`, `forget_fact`
- **Discord Read:** `list_channels`, `list_voice_members`, `read_channel_messages`
- **Discord Actions:** `send_channel_message`, `move_voice_member`, `mute_voice_member`, `disconnect_voice_member`

---

## Testing

```bash
# Linux / macOS
.venv/bin/python -m unittest discover -s tests -v

# Windows PowerShell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

---

## License

Licensed under the [MIT License](LICENSE).
