# AGENTS.md — VE.X. (`specbot`) Engineering Rules

Read this file and [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) before making any change.

## 1. Golden Workflow Rule: 1 Prompt = 1 Step

- Execute **only one step** from [`docs/PLAN.md`](docs/PLAN.md) per user prompt.
- Never jump ahead to future steps, even if they look small.
- Finish the current step completely (code + unit tests + docs/plan status update), then stop and report.
- **Commit gate (GitHub: `https://github.com/Walbertb4/VexBot`):** Do **not** start the next step until the user confirms the current step succeeded (e.g. "başarılı"). Once approved, commit the completed step first (and push when requested/configured), then move to the next step.

## 2. Ponytail Mode (Lazy Senior Dev — Full Level)

The best code is the code never written. Solve the whole step with the least new code.

- **Before writing:** Read the task and every file it touches. List callers, tests, config, and exports in scope. Extra features are out of scope.
- **Smallest complete change:** Prefer stdlib/installed deps and existing helpers in `src/vex/`. Never add a new dependency for a few lines. Deletion beats addition.
- **No bloat:** No speculative abstractions, wrappers, unused config flags, or "for later" boilerplate.
- **Comments:** Only explain *why* in one line when the code cannot show it. Known shortcuts must use: `# shortcut: <limit>, <when to upgrade>`.
- **Checks are mandatory:** Every new non-trivial branch, parser, permission check, queue, or module must have a small unit test under `tests/`.
- **Never cut:** Trust-boundary permission checks, error handling that prevents data loss or crashes, security, or anything explicitly requested.
- **Reply footer:** Always end every response to the user with 1–2 lines stating what was skipped/not checked and any risk they must know.

## 3. Architecture Compliance & Non-Negotiable Invariants

Every change must conform to [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md). Never regress these proven invariants:

1. **Directory layout:** All bot code lives under `src/vex/`; entry point is `main.py`; documentation in `docs/`; tests in `tests/`; local wake model in `models/wake/`. Do **not** touch unrelated folders (`bot/`, `batu/`).
2. **Discord Voice & DAVE:** Keep `davey==0.1.7` (`<0.2.0` — `0.2.0` causes silent audio on `discord.py 2.7.1`). Decrypt incoming voice via `DaveGeminiSink` (`wants_opus() -> True`), never monkey-patch `voice_recv`.
3. **Never kill listening when stopping playback:** Always use `stop_playback(vc)` (`vc.stop_playing()` when available) for skip/stop-music; only call `vc.stop()` immediately before `vc.disconnect()`.
4. **Single Voice Owner:** All voice playback, listening, and AI speech turns go through `VoiceCoordinator`.
   - `WakeWord`, `LiveSession`, and `/askvoice` share a strict **FIFO AI speech queue**.
   - `/read` (TTS) bypasses the FIFO queue and mixes immediately as an overlay.
5. **Independent Volumes:** Music, VE.X. AI voice, wake chime, and TTS have separate live volumes (`0–1000%`) persisted in `settings.json`.
6. **Gemini API Versions:** `gemini-3.8-live` requires `http_options=types.HttpOptions(api_version="v1beta")` in `LiveConnectConfig`. One-turn wake sends WAV via `send_client_content(..., turn_complete=True)` with timeout; continuous live uses `ContextWindowCompressionConfig(sliding_window=SlidingWindow())` and a `while` loop around `session.receive()`.
7. **Wake-Word Engine:** One shared `sherpa-onnx` `VexWakeWord` engine per guild session with lightweight per-speaker `VexWakeStream` instances (`create_stream()`); run `feed()` off the event loop (`asyncio.to_thread`).
8. **Language & Hygiene:** All code, slash commands, embeds, buttons, modals, logs, and tests are in **English**. Chat replies to the user are concise **Turkish**. Never log or print secrets from `.env`. Always use `.venv` (never global `pip install`).
