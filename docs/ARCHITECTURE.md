# VE.X. (`specbot`) Architecture

## 1. System Overview

VE.X. is a personal Discord voice assistant, music player, TTS reader, and server-aware Discord agent running on Python 3.12–3.14 (Windows for development, Ubuntu Server 2 GB RAM + Cloudflare WARP for 24/7 hosting).

```mermaid
flowchart TD
    User["Discord Users (Voice & Text)"]
    Panel["Persistent Panel Channel (/setup-panel)"]
    Slash["Slash Commands (/play, /askvoice, /read, ...)"]
    Coord["VoiceCoordinator (Per-Guild Single Owner)"]
    FIFO["AI Speech FIFO Queue (WakeWord / LiveSession / /askvoice)"]
    TTS["/read Immediate Overlay (Bypasses FIFO)"]
    Mixer["MixingAudioSource (Music + AI + Chime + TTS Volumes)"]
    Wake["Local sherpa-onnx KWS (Shared Engine + Per-Speaker Stream)"]
    Gemini["Gemini 3.8 Live (v1beta) & 4 Hydrogen"]
    Tools["VE.X. Discord Agent Tools (Read + Permission-Checked Actions)"]
    Store["settings.json & memory.json"]

    User --> Panel
    User --> Slash
    User --> Wake
    Panel --> Coord
    Slash --> Coord
    Wake --> FIFO
    FIFO --> Coord
    TTS --> Mixer
    Coord --> Mixer
    Coord --> Gemini
    Gemini --> Tools
    Tools --> Coord
    Coord --> Store
    Panel --> Store
```

---

## 2. Directory Layout

```text
specbot/
├── main.py                     # Thin entry point (logging, intents, cog loading, guild sync)
├── AGENTS.md                   # Engineering rules, 1 prompt = 1 step, Ponytail, invariants
├── requirements.txt            # Direct top-level dependencies (davey==0.1.7 pinned)
├── .env                        # DISCORD_TOKEN, DISCORD_GUILD_ID, GEMINI_API_KEY (gitignored)
├── settings.json               # Per-guild persistent settings (gitignored)
├── memory.json                 # Selective long-term facts (gitignored)
├── docs/
│   ├── ARCHITECTURE.md         # This document
│   └── PLAN.md                 # Step-by-step rewrite plan (1 prompt = 1 step)
├── models/
│   └── wake/                   # sherpa-onnx 3M Zipformer KWS model files
├── src/
│   └── vex/
│       ├── __init__.py
│       ├── settings.py         # GuildSettings dataclass + JSON persistence
│       ├── memory.py           # Selective fact store (load/add/remove/clear/prompt)
│       ├── audio.py            # MixingAudioSource, StreamingPCMAudioSource, chime, resampler, stop_playback
│       ├── wake_word.py        # Shared sherpa-onnx VexWakeWord + per-speaker VexWakeStream
│       ├── voice_coordinator.py# Per-guild VoiceRecvClient owner, AI FIFO queue, live volumes, panel sync
│       ├── tools.py            # Gemini Live tool declarations & permission-checked executors
│       ├── live_sessions.py    # DaveGeminiSink, WakeWordSession, LiveSession
│       ├── panel.py            # Persistent VexPanelView, VolumesSensitivityModal, MemoryModal
│       └── cogs/
│           ├── __init__.py
│           ├── music.py        # YouTube playback, queue, prefetch, music slash commands
│           ├── tts.py          # /read (edge-tts immediate overlay)
│           ├── ai.py           # /ask (gemini-4-hydrogen) & /askvoice (queued via VoiceCoordinator)
│           ├── live.py         # /join, /live start|stop, /memory
│           └── panel.py        # /setup-panel + dedicated channel clean-up listener
└── tests/
    ├── test_settings.py
    ├── test_audio.py
    ├── test_coordinator.py
    ├── test_tools.py
    ├── test_music.py
    ├── test_panel.py
    └── test_live.py
```

---

## 3. Core Components & Responsibilities

### 3.1 `settings.py` — Persistent Guild Settings
Stored in `settings.json` keyed by `guild_id`. Defaults:
- `voice`: `"Kore"` (`Kore`, `Puck`, `Charon`, `Fenrir`, `Aoede`)
- `language`: `"tr"` (`tr`, `en`, `auto`)
- `sensitivity`: `80` (`0–100`)
- `music_volume`: `40` (`0–1000%` — lower default so users keep Discord bot volume at 100%)
- `ai_volume`: `140` (`0–1000%` — VE.X. speech for WakeWord, LiveSession, `/askvoice`)
- `chime_volume`: `100` (`0–1000%` — wake-word chime)
- `tts_volume`: `100` (`0–1000%` — default `/read` volume when omitted)
- `panel_channel_id`: `Optional[int]`
- `panel_message_id`: `Optional[int]`

All slash commands (`/join`, `/live start`, `/askvoice`, `/read`, `/play`) read defaults from `settings.py` when optional args are omitted.

### 3.2 `voice_coordinator.py` — Single Voice Owner & AI FIFO Queue
Eliminates cross-cog voice collisions:
- **Voice Connection:** Owns `VoiceRecvClient` connect/move/disconnect per guild and tracks active `WakeWordSession` / `LiveSession`.
- **Audio Output & Live Volumes:**
  - Music runs as the primary source in `MixingAudioSource(primary, primary_volume=music_volume/100)`.
  - Overlays attach with independent gain: AI speech (`ai_volume/100`), wake chime (`chime_volume/100`), `/read` TTS (`volume/100`).
  - Changing volumes in the panel updates `MixingAudioSource` immediately without restarting playback.
- **AI Speech FIFO Queue (`asyncio.Lock`):**
  - `WakeWordSession` turns, `LiveSession` active turns, and `/askvoice` requests acquire the per-guild FIFO speech queue in arrival order.
  - When `/askvoice` is queued while `LiveSession` is active: `LiveSession`'s sink is muted, any in-flight Live turn finishes, `/askvoice` runs to completion, and then `LiveSession` unmutes cleanly.
  - When `WakeWord` and `/askvoice` trigger simultaneously: both execute strictly in FIFO arrival order with zero audio overlap.
  - **`/read` bypasses the FIFO queue** and mixes immediately as an overlay.
- **Panel Refresh Hook:** Any state change (mode switch, track change, settings change, connect/disconnect) triggers a debounced edit of the guild's persistent panel message.

### 3.3 `panel.py` & `cogs/panel.py` — Dedicated Persistent Panel Channel
- `/setup-panel` (requires `manage_guild`): designates the current text channel as VE.X.'s dedicated control room, clears/posts one persistent embed + `VexPanelView` (`timeout=None`, deterministic `custom_id`s registered via `bot.add_view()` in `setup_hook`).
- **Single-Message Discipline:**
  - `on_message` deletes any non-system user message posted in `panel_channel_id` (requires `manage_messages`).
  - VE.X. never posts extra messages in `panel_channel_id`; all slash responses there are `ephemeral=True`, and all status updates edit the single panel message.
- **5-Row Persistent UI:**
  - **Row 0 (Session):** `Join / Leave`, `Live Session: On/Off`, `Pause / Resume Listening`
  - **Row 1 (Music):** `Pause / Resume`, `Skip`, `Skip All`, `Stop Music`, `Queue` (ephemeral)
  - **Row 2 (Voice):** Select (`Kore`, `Puck`, `Charon`, `Fenrir`, `Aoede`) — authorized only
  - **Row 3 (Language):** Select (`Turkish`, `English`, `Auto`) — authorized only
  - **Row 4 (Config):** `Volumes & Sensitivity` (opens Modal: Music %, AI %, Chime %, Sensitivity %) — authorized only; `Memory` (opens ephemeral Memory Manager with Add/Remove/Clear modals/buttons) — authorized only

### 3.4 `tools.py` — VE.X. Discord Agent Tools
All Gemini Live tools use `Behavior.NON_BLOCKING`.
- **Music:** `play_music(query)`, `skip_music(count, all)`, `stop_music()`, `set_volume(level)`, `get_music_queue()`
- **Memory:** `remember_fact(fact)`, `forget_fact(keyword)`
- **Discord Read (requires `message_content` intent):**
  - `list_channels()` — text & voice channels in the guild
  - `list_voice_members()` — members currently in each voice channel (with mute/deaf status)
  - `read_channel_messages(channel_name, limit=10)` — last N messages (max 20, permission-checked for speaker & bot)
- **Discord Actions (permission-checked):**
  - `send_channel_message(channel_name, message)` — disables `@everyone`/`@role` pings
  - `disconnect_voice_member(member_name)` — requires `move_members`
  - `move_voice_member(member_name, channel_name)` — requires `move_members`
  - `mute_voice_member(member_name, muted=True)` — server mute/unmute, requires `mute_members`

---

## 4. Trust Boundaries & Permission Matrix

| Action | Bot Permission Required | User Permission Required |
|---|---|---|
| `/setup-panel` | `send_messages`, `manage_messages` | `manage_guild` |
| Panel: Voice, Language, Volumes/Sensitivity, Memory edit | — | `manage_guild` |
| Panel: Join/Leave, Live Toggle, Pause Listening, Music Controls | `connect`, `speak` | Must be in voice (same VC if connected) |
| Voice tool: `read_channel_messages` / `send_channel_message` | `read_message_history` / `send_messages` | Same permission for `speaker_id` (wake-word mode) |
| Voice tool: `disconnect_voice_member` / `move_voice_member` | `move_members` | `move_members` for `speaker_id` (wake-word mode; self-disconnect allowed) |
| Voice tool: `mute_voice_member` | `mute_members` | `mute_members` for `speaker_id` (wake-word mode) |

*Note:* In continuous `LiveSession`, Discord audio streams from multiple speakers are merged into one Gemini session without per-utterance speaker attribution, so moderation tools validate bot permissions only (documented risk).

---

## 5. Runtime & Hosting Constraints

- **Intents:** `discord.Intents.default()` + `voice_states = True` + `message_content = True`.
- **Pinned Stack:** `discord.py==2.7.1`, `davey==0.1.7`, `discord-ext-voice-recv==0.5.2a179`, `google-genai==3.7.0`, `sherpa-onnx==1.13.8`, `edge-tts==7.4.2`, `yt-dlp[default]==2026.12.6`, `python-dotenv==1.2.4`, `audioop-lts==0.2.2; python_version >= "3.13"`.
- **Target Host:** Ubuntu Server (2 GB RAM, `~/specbot` single-folder deployment, Cloudflare WARP for Discord access, `ffmpeg` + `libopus0`).
