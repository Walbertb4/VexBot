# VE.X. (`specbot`) Rewrite Plan

**Repository:** `https://github.com/Walbertb4/VexBot`
**Rule: 1 Prompt = 1 Step.** Only implement the single step requested in the current prompt. Update the checkbox below when each step is verified.
**Commit Gate:** After completing a step, wait for the user to confirm it succeeded ("başarılı"), commit that step first, and only then proceed to the next step.

---

- [x] **Step 0 — Foundation Docs**
  - Create `AGENTS.md`, `docs/ARCHITECTURE.md`, and `docs/PLAN.md`.

- [x] **Step 1 — Clean Package Skeleton, Settings & Memory (`src/vex/`)**
  - Create `src/vex/__init__.py`, `src/vex/settings.py` (`GuildSettings` + `settings.json` persistence with `music_volume`, `ai_volume`, `chime_volume`, `tts_volume`, `voice`, `language`, `sensitivity`, `panel_channel_id`, `panel_message_id`), and port `memory.py` -> `src/vex/memory.py`.
  - Update `requirements.txt` to clean direct dependencies (keeping `davey==0.1.7` and `audioop-lts` marker).
  - Verify with `tests/test_settings.py` (load/save/defaults/clamping/memory).

- [x] **Step 2 — Audio Engine & Wake-Word (`src/vex/audio.py`, `src/vex/wake_word.py`)**
  - Port & clean `audio.py` -> `src/vex/audio.py` with independent live overlay volumes (`music`, `ai`, `chime`, `tts`), `stop_playback(vc)`, `StreamingPCMAudioSource`, and `generate_wake_chime()`.
  - Port `wake_word.py` -> `src/vex/wake_word.py` (shared `sherpa-onnx` engine + per-speaker `VexWakeStream`).
  - Verify with `tests/test_audio.py` (mixing, ducking, per-overlay volume scaling, `stop_playback`).

- [x] **Step 3 — Voice Coordinator & AI FIFO Queue (`src/vex/voice_coordinator.py`)**
  - Build per-guild `VoiceCoordinator`: single `VoiceRecvClient` owner, strict **FIFO AI speech queue** (`WakeWord`, `LiveSession`, `/askvoice`), `/read` immediate overlay bypass, live volume updates, and panel-refresh callback hook.
  - Verify with `tests/test_coordinator.py` (FIFO ordering under concurrent requests, `LiveSession` mute/unmute around `/askvoice`, `/read` bypassing FIFO).

- [x] **Step 4 — VE.X. Discord Agent Tools (`src/vex/tools.py`)**
  - Implement all Gemini Live tool declarations & executors:
    - Music: `play_music`, `skip_music(count, all)`, `stop_music`, `set_volume`, `get_music_queue`
    - Memory: `remember_fact`, `forget_fact`
    - Discord Read: `list_channels`, `list_voice_members`, `read_channel_messages`
    - Discord Actions: `send_channel_message`, `disconnect_voice_member`, `move_voice_member`, `mute_voice_member`
  - Enforce permission matrix from `docs/ARCHITECTURE.md`.
  - Verify with `tests/test_tools.py` (fuzzy Turkish matching, read tools, permission denials, mute/move/disconnect).

- [x] **Step 5 — Live & Wake-Word Sessions (`src/vex/live_sessions.py`)**
  - Port `DaveGeminiSink`, `WakeWordSession`, and `LiveSession` into `src/vex/live_sessions.py`, wired cleanly into `VoiceCoordinator` (FIFO queue + independent `ai_volume` / `chime_volume` + `tools.py`).
  - Verify with `tests/test_live.py` (wake-word positive/negative, session lifecycle, clean stop).

- [ ] **Step 6 — Music, TTS & AI Cogs (`src/vex/cogs/music.py`, `tts.py`, `ai.py`, `live.py`)**
  - Rebuild all 4 cogs on top of `VoiceCoordinator` and `GuildSettings`:
    - `music.py`: fast `yt-dlp`, prefetch, `/play`, `/skip [count|all]`, `/queue`, `/pause`, `/resume`, `/stop`, `/shuffle`, `/loop`, `/remove`, `/volume` (all reading `music_volume` default, updating panel).
    - `tts.py`: `/read` using immediate overlay bypass + `tts_volume` default.
    - `ai.py`: `/ask` (`gemini-4-hydrogen`) & `/askvoice` (queued through `VoiceCoordinator` FIFO + `ai_volume` + `voice`/`language` defaults).
    - `live.py`: `/join`, `/live start|stop`, `/memory`.
  - Verify with `tests/test_music.py`.

- [ ] **Step 7 — Dedicated Persistent Panel (`/setup-panel`, `src/vex/panel.py`, `src/vex/cogs/panel.py`)**
  - Implement persistent `VexPanelView` (5 rows, `custom_id`s registered in `setup_hook`), `VolumesSensitivityModal`, ephemeral `MemoryManagerView` + `AddMemoryModal` / `RemoveMemoryModal`, `manage_guild` permission gate for settings/memory, and `on_message` single-panel channel cleaner.
  - Verify with `tests/test_panel.py` (embed rendering, persistent view states, modal validation, permission gating).

- [ ] **Step 8 — Entry Point Cutover, Legacy Cleanup & Ubuntu Deploy (`main.py`)**
  - Create clean `main.py` (`message_content = True`, `voice_states = True`, persistent view registration, guild command sync, `davey` version guard, `voice_recv.opus` log level `ERROR`).
  - Delete obsolete root-level legacy files (`bot.py`, `audio.py`, `memory.py`, `wake_word.py`, `cogs/`) so only the clean `src/vex/` architecture remains.
  - Run full unit test suite (`python -m unittest discover -s tests -v`), verify `~/specbot` Ubuntu deployment instructions.
