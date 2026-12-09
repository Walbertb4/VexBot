import asyncio
import io
import logging
import wave
from typing import Any, Callable, Optional

import davey
import discord
from discord.ext import commands, voice_recv
from google import genai
from google.genai import types

from vex.audio import (
    StreamingPCMAudioSource,
    generate_wake_chime,
    pcm_48k_stereo_to_16k_mono,
)
from vex.memory import format_memory_prompt
from vex.tools import build_vex_tools, execute_vex_tool
from vex.voice_coordinator import VoiceCoordinator
from vex.wake_word import CHUNK_BYTES, VexWakeStream, VexWakeWord

logger = logging.getLogger("specbot.live")

LIVE_MODEL = "gemini-3.8-live"
DEFAULT_LIVE_VOICE = "Kore"
DEFAULT_LANGUAGE = "tr"
OPUS_SILENCE = b"\xf8\xff\xfe"
SEND_BATCH_BYTES = 3200  # ~100ms of 16kHz 16-bit mono PCM
MIN_COMMAND_BYTES = 6400  # ~0.2s of 16kHz 16-bit mono PCM
MAX_COMMAND_BYTES = 256000  # ~8s max single command

LANGUAGE_RULES = {
    "tr": "Always speak and respond strictly in Turkish (Türkçe). Never switch to another language unless explicitly asked.",
    "en": "Always speak and respond strictly in English. Never switch to any other language unless explicitly asked.",
    "auto": "Reply in the same language as the speaker.",
}

LANGUAGE_LABELS = {
    "tr": "Turkish",
    "en": "English",
    "auto": "Auto",
}


def build_live_config(
    voice_name: str,
    language: str,
    enable_long_session: bool = False,
) -> types.LiveConnectConfig:
    lang_rule = LANGUAGE_RULES.get(language, LANGUAGE_RULES[DEFAULT_LANGUAGE])
    system_text = (
        "Your name is VE.X. (pronounced 'Vex'). You are a personal Discord voice assistant. "
        f"{lang_rule} "
        "When asked to play, skip (one, multiple, or all tracks), stop music, change volume, or check the queue, "
        "immediately call the matching music tool and confirm very briefly. "
        "When asked about server channels, who is in voice, or recent messages in a text channel, "
        "call list_channels, list_voice_members, or read_channel_messages. "
        "When asked to send a message, disconnect, move, or mute a voice member, call the matching Discord action tool. "
        "Do NOT retain casual chitchat; ONLY call remember_fact when explicitly asked to remember a nickname, "
        "rule, or lasting preference. Keep all replies natural and concise."
        f"{format_memory_prompt()}"
    )
    kwargs: dict[str, Any] = {}
    if enable_long_session:
        kwargs["context_window_compression"] = types.ContextWindowCompressionConfig(
            sliding_window=types.SlidingWindow()
        )

    return types.LiveConnectConfig(
        http_options=types.HttpOptions(api_version="v1beta"),
        response_modalities=[types.Modality.AUDIO],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice_name)
            )
        ),
        tools=build_vex_tools(),
        system_instruction=types.Content(parts=[types.Part(text=system_text)]),
        **kwargs,
    )


class DaveGeminiSink(voice_recv.AudioSink):
    """Receives DAVE-encrypted Opus frames, decrypts via davey, and queues 16kHz mono PCM."""

    def __init__(
        self,
        voice_client: voice_recv.VoiceRecvClient,
        loop: asyncio.AbstractEventLoop,
        audio_queue: asyncio.Queue,
        ignore_while_playing: bool = False,
        tag_user: bool = False,
    ) -> None:
        super().__init__()
        self._vc = voice_client
        self._loop = loop
        self._audio_queue = audio_queue
        self.ignore_while_playing = ignore_while_playing
        self.tag_user = tag_user
        self.muted = False
        self._decoders: dict[int, discord.opus.Decoder] = {}
        self._ratecv_states: dict[int, object] = {}

    def wants_opus(self) -> bool:
        return True

    def write(self, user: Optional[discord.User | discord.Member], data: voice_recv.VoiceData) -> None:
        if self.muted or not user or user.bot:
            return
        if self.ignore_while_playing and self._vc.is_playing():
            return
        opus_data = data.opus
        if not opus_data or opus_data == OPUS_SILENCE:
            return

        dave_session = getattr(self._vc._connection, "dave_session", None)
        if dave_session and dave_session.ready:
            try:
                opus_data = dave_session.decrypt(user.id, davey.MediaType.audio, opus_data)
            except Exception:
                return

        decoder = self._decoders.get(user.id)
        if decoder is None:
            decoder = discord.opus.Decoder()
            self._decoders[user.id] = decoder

        try:
            pcm_48k_stereo = decoder.decode(opus_data, fec=False)
        except Exception:
            return

        state = self._ratecv_states.get(user.id)
        pcm_16k_mono, new_state = pcm_48k_stereo_to_16k_mono(pcm_48k_stereo, state)
        self._ratecv_states[user.id] = new_state

        if pcm_16k_mono:
            item = (user.id, pcm_16k_mono) if self.tag_user else pcm_16k_mono
            self._loop.call_soon_threadsafe(self._enqueue_nowait, item)

    def _enqueue_nowait(self, item: Any) -> None:
        if self._audio_queue.full():
            try:
                self._audio_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self._audio_queue.put_nowait(item)
        except asyncio.QueueFull:
            pass

    def cleanup(self) -> None:
        self._decoders.clear()
        self._ratecv_states.clear()


class WakeWordSession:
    """Streams 16kHz PCM into local sherpa-onnx 'Vex' KWS, then runs one Gemini Live turn."""

    mode = "wake"

    def __init__(
        self,
        bot: commands.Bot,
        guild: discord.Guild,
        vc: voice_recv.VoiceRecvClient,
        coordinator: VoiceCoordinator,
        client: genai.Client,
        voice_name: str,
        language: str,
        text_channel_id: Optional[int],
        sensitivity: float = 80.0,
        on_exit: Optional[Callable[[], None]] = None,
    ) -> None:
        self.bot = bot
        self.guild = guild
        self.vc = vc
        self.coordinator = coordinator
        self.client = client
        self.voice_name = voice_name
        self.language = language
        self.text_channel_id = text_channel_id
        self.sensitivity = sensitivity
        self._on_exit = on_exit
        self.loop = bot.loop
        self.audio_queue: asyncio.Queue[tuple[int, bytes]] = asyncio.Queue(maxsize=200)
        self.sink = DaveGeminiSink(
            vc, bot.loop, self.audio_queue, ignore_while_playing=False, tag_user=True
        )
        self.task: Optional[asyncio.Task[None]] = None
        self._stop_event = asyncio.Event()
        self._last_secret_key = getattr(vc, "secret_key", None)

    def _ensure_listening(self) -> None:
        if not self.vc.is_connected():
            return
        current_key = getattr(self.vc, "secret_key", None)
        if self.vc.is_listening() and current_key == self._last_secret_key:
            return
        logger.info("VE.X. re-attaching voice listener after voice reconnect in guild %s", self.guild.id)
        if self.vc.is_listening():
            self.vc.stop_listening()
        self.sink.cleanup()
        self._last_secret_key = current_key
        self.vc.listen(self.sink)

    def start(self) -> None:
        self.vc.listen(self.sink)
        self.task = self.loop.create_task(self._run(), name=f"vex-wake-{self.guild.id}")

    async def stop(self) -> None:
        self._stop_event.set()
        if self.vc.is_listening():
            self.vc.stop_listening()
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass

    def drain_queue(self) -> None:
        while True:
            try:
                self.audio_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    async def _collect_command_audio(self, speaker_id: int, initial_bytes: bytes = b"") -> bytes:
        buf = bytearray(initial_bytes)
        now = self.loop.time()

        if len(buf) < MIN_COMMAND_BYTES:
            start_deadline = now + 6.0
            while not self._stop_event.is_set() and len(buf) < MIN_COMMAND_BYTES:
                remaining = start_deadline - self.loop.time()
                if remaining <= 0:
                    return bytes(buf)
                try:
                    uid, chunk = await asyncio.wait_for(self.audio_queue.get(), timeout=remaining)
                except asyncio.TimeoutError:
                    return bytes(buf)
                if uid == speaker_id:
                    buf.extend(chunk)

        last_speaker_time = self.loop.time()
        while not self._stop_event.is_set() and len(buf) < MAX_COMMAND_BYTES:
            remaining = 1.0 - (self.loop.time() - last_speaker_time)
            if remaining <= 0:
                break
            try:
                uid, chunk = await asyncio.wait_for(self.audio_queue.get(), timeout=remaining)
            except asyncio.TimeoutError:
                break
            if uid == speaker_id:
                buf.extend(chunk)
                last_speaker_time = self.loop.time()
        return bytes(buf)

    @staticmethod
    def _pcm_16k_to_wav(pcm: bytes) -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(pcm)
        return buf.getvalue()

    async def _run_single_gemini_turn(
        self, audio_pcm: bytes, speaker_id: Optional[int] = None
    ) -> None:
        config = build_live_config(self.voice_name, self.language)
        output_src: Optional[StreamingPCMAudioSource] = None
        pending_tools: list[asyncio.Task[None]] = []
        wav_bytes = self._pcm_16k_to_wav(audio_pcm)

        try:
            async with self.client.aio.live.connect(model=LIVE_MODEL, config=config) as session:
                await session.send_client_content(
                    turns=types.Content(
                        role="user",
                        parts=[types.Part(inline_data=types.Blob(data=wav_bytes, mime_type="audio/wav"))],
                    ),
                    turn_complete=True,
                )

                async def _receive_turn() -> None:
                    nonlocal output_src
                    while not self._stop_event.is_set():
                        async for response in session.receive():
                            if self._stop_event.is_set():
                                return

                            if response.tool_call and response.tool_call.function_calls:
                                for fc in response.tool_call.function_calls:
                                    pending_tools.append(
                                        asyncio.create_task(
                                            execute_vex_tool(
                                                self.bot,
                                                self.guild,
                                                self.text_channel_id,
                                                session,
                                                fc,
                                                speaker_id=speaker_id,
                                            )
                                        )
                                    )

                            content = response.server_content
                            if not content:
                                continue

                            if content.model_turn:
                                for part in content.model_turn.parts:
                                    if part.inline_data and part.inline_data.data:
                                        if output_src is None or output_src.is_finished:
                                            output_src = StreamingPCMAudioSource()
                                            self.coordinator.play_overlay(
                                                self.guild, output_src, channel="ai"
                                            )
                                        output_src.feed_pcm_24k_mono(part.inline_data.data)

                            if content.turn_complete:
                                break

                        still_running = [t for t in pending_tools if not t.done()]
                        if not still_running:
                            return
                        await asyncio.gather(*still_running, return_exceptions=True)

                await asyncio.wait_for(_receive_turn(), timeout=25.0)
        except asyncio.TimeoutError:
            logger.warning("VE.X. one-turn Gemini Live timed out in guild %s", self.guild.id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("VE.X. one-turn Gemini Live failed in guild %s", self.guild.id)
        finally:
            if output_src:
                output_src.finish()

    @staticmethod
    def _feed_with_trailing_silence(stream: VexWakeStream, buf: Optional[bytearray]) -> bool:
        trailing_chunk = b"\x00" * CHUNK_BYTES
        if buf:
            padded = bytes(buf).ljust(CHUNK_BYTES, b"\x00")
            if stream.feed(padded):
                return True
        for _ in range(6):
            if stream.feed(trailing_chunk):
                return True
        return False

    async def _run(self) -> None:
        try:
            engine = await asyncio.to_thread(VexWakeWord, self.sensitivity)
            streams: dict[int, VexWakeStream] = {}
            pcm_bufs: dict[int, bytearray] = {}
            last_seen: dict[int, float] = {}
            in_utterance: set[int] = set()
            leading_silence = b"\x00" * (CHUNK_BYTES * 2)

            logger.info(
                "VE.X. sherpa-onnx wake-word standby active in guild %s (sensitivity=%s)",
                self.guild.id,
                self.sensitivity,
            )

            while not self._stop_event.is_set():
                self._ensure_listening()
                try:
                    uid, chunk = await asyncio.wait_for(self.audio_queue.get(), timeout=0.15)
                except asyncio.TimeoutError:
                    uid = None
                    chunk = b""

                now = self.loop.time()
                if uid is not None:
                    stream = streams.get(uid)
                    if stream is None:
                        stream = engine.create_stream()
                        streams[uid] = stream

                    buf = pcm_bufs.setdefault(uid, bytearray())
                    if uid not in in_utterance:
                        buf.extend(leading_silence)
                        in_utterance.add(uid)

                    buf.extend(chunk)
                    last_seen[uid] = now

                    while len(buf) >= CHUNK_BYTES:
                        frame = bytes(buf[:CHUNK_BYTES])
                        del buf[:CHUNK_BYTES]
                        if await asyncio.to_thread(stream.feed, frame):
                            leftover = bytes(buf)
                            pcm_bufs.clear()
                            last_seen.clear()
                            in_utterance.clear()
                            await self._handle_wake(stream, uid, leftover)
                            break

                idle_speakers = [s for s, ts in list(last_seen.items()) if now - ts >= 0.30]
                for speaker_id in idle_speakers:
                    last_seen.pop(speaker_id, None)
                    in_utterance.discard(speaker_id)
                    buf = pcm_bufs.pop(speaker_id, None)
                    stream = streams.get(speaker_id)
                    if stream is None:
                        continue
                    if await asyncio.to_thread(self._feed_with_trailing_silence, stream, buf):
                        pcm_bufs.clear()
                        last_seen.clear()
                        in_utterance.clear()
                        await self._handle_wake(stream, speaker_id, b"")
                        break
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("VE.X. wake-word loop crashed in guild %s", self.guild.id)
        finally:
            if self.vc.is_listening():
                self.vc.stop_listening()
            if self._on_exit:
                self._on_exit()
            logger.info("VE.X. wake-word standby stopped in guild %s", self.guild.id)

    async def _handle_wake(self, stream: VexWakeStream, speaker_id: int, leftover: bytes) -> None:
        logger.info("VE.X. wake-word hit by user %s in guild %s!", speaker_id, self.guild.id)
        try:
            self.coordinator.play_overlay(self.guild, generate_wake_chime(), channel="chime")
        except RuntimeError:
            pass

        command_audio = await self._collect_command_audio(speaker_id, initial_bytes=leftover)

        if len(command_audio) >= MIN_COMMAND_BYTES:
            logger.info("VE.X. sending %d bytes of wake command to Gemini Live.", len(command_audio))
            self.sink.muted = True
            try:
                async with self.coordinator.ai_speech_turn(self.guild.id, source="wake"):
                    await self._run_single_gemini_turn(command_audio, speaker_id=speaker_id)
            finally:
                self.drain_queue()
                self.sink.muted = False
        else:
            logger.info("VE.X. wake hit had no follow-up speech; returning to standby.")

        stream.restart()
        self.drain_queue()
        logger.info("VE.X. returned to local wake-word standby in guild %s.", self.guild.id)


class LiveSession:
    """Continuous hands-free two-way Gemini Live session (/live start)."""

    mode = "live"

    def __init__(
        self,
        bot: commands.Bot,
        guild: discord.Guild,
        vc: voice_recv.VoiceRecvClient,
        coordinator: VoiceCoordinator,
        client: genai.Client,
        voice_name: str,
        language: str,
        text_channel_id: Optional[int],
        on_exit: Optional[Callable[[], None]] = None,
    ) -> None:
        self.bot = bot
        self.guild = guild
        self.vc = vc
        self.coordinator = coordinator
        self.client = client
        self.voice_name = voice_name
        self.language = language
        self.text_channel_id = text_channel_id
        self._on_exit = on_exit
        self.loop = bot.loop
        self.audio_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=100)
        self.sink = DaveGeminiSink(vc, bot.loop, self.audio_queue)
        self.task: Optional[asyncio.Task[None]] = None
        self._stop_event = asyncio.Event()
        self._last_secret_key = getattr(vc, "secret_key", None)
        self._current_output: Optional[StreamingPCMAudioSource] = None
        self._turn_cm: Optional[Any] = None

    def drain_queue(self) -> None:
        while True:
            try:
                self.audio_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    def _ensure_listening(self) -> None:
        if not self.vc.is_connected():
            return
        current_key = getattr(self.vc, "secret_key", None)
        if self.vc.is_listening() and current_key == self._last_secret_key:
            return
        logger.info("VE.X. re-attaching voice listener after voice reconnect in guild %s", self.guild.id)
        if self.vc.is_listening():
            self.vc.stop_listening()
        self.sink.cleanup()
        self._last_secret_key = current_key
        self.vc.listen(self.sink)

    def start(self) -> None:
        self.vc.listen(self.sink)
        self.task = self.loop.create_task(self._run(), name=f"vex-live-{self.guild.id}")

    async def _begin_output_turn(self) -> None:
        if self._turn_cm is None:
            cm = self.coordinator.ai_speech_turn(self.guild.id, source="live")
            await cm.__aenter__()
            self._turn_cm = cm

    async def _end_output_turn(self) -> None:
        if self._turn_cm is not None:
            cm = self._turn_cm
            self._turn_cm = None
            await cm.__aexit__(None, None, None)

    async def stop(self) -> None:
        self._stop_event.set()
        if self.vc.is_listening():
            self.vc.stop_listening()
        if self._current_output:
            self._current_output.clear_buffer()
            self._current_output.finish()
            self._current_output = None
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
        await self._end_output_turn()

    async def _attach_output(self) -> StreamingPCMAudioSource:
        await self._begin_output_turn()
        src = StreamingPCMAudioSource()
        self.coordinator.play_overlay(self.guild, src, channel="ai")
        self._current_output = src
        return src

    async def _send_loop(self, session: Any) -> None:
        buf = bytearray()
        sent_audio = False
        while not self._stop_event.is_set():
            self._ensure_listening()
            try:
                chunk = await asyncio.wait_for(self.audio_queue.get(), timeout=0.45)
                buf.extend(chunk)
                if len(buf) >= SEND_BATCH_BYTES:
                    payload = bytes(buf)
                    buf.clear()
                    await session.send_realtime_input(
                        audio=types.Blob(data=payload, mime_type="audio/pcm;rate=16000")
                    )
                    sent_audio = True
            except asyncio.TimeoutError:
                if buf:
                    payload = bytes(buf)
                    buf.clear()
                    await session.send_realtime_input(
                        audio=types.Blob(data=payload, mime_type="audio/pcm;rate=16000")
                    )
                    sent_audio = True
                if sent_audio:
                    await session.send_realtime_input(audio_stream_end=True)
                    sent_audio = False

    async def _receive_loop(self, session: Any) -> None:
        while not self._stop_event.is_set():
            received_any = False
            async for response in session.receive():
                received_any = True
                if self._stop_event.is_set():
                    return

                if response.go_away:
                    logger.info("VE.X. received GoAway in guild %s; reconnecting.", self.guild.id)
                    return

                if response.tool_call and response.tool_call.function_calls:
                    for fc in response.tool_call.function_calls:
                        asyncio.create_task(
                            execute_vex_tool(
                                self.bot, self.guild, self.text_channel_id, session, fc
                            )
                        )

                content = response.server_content
                if not content:
                    continue

                if content.interrupted is True:
                    if self._current_output:
                        self._current_output.clear_buffer()
                        self._current_output.finish()
                        self._current_output = None
                    await self._end_output_turn()
                    continue

                if content.model_turn:
                    for part in content.model_turn.parts:
                        if part.inline_data and part.inline_data.data:
                            if self._current_output is None or self._current_output.is_finished:
                                await self._attach_output()
                            assert self._current_output is not None
                            self._current_output.feed_pcm_24k_mono(part.inline_data.data)

                if content.turn_complete:
                    if self._current_output:
                        self._current_output.finish()
                        self._current_output = None
                    await self._end_output_turn()

            if not received_any:
                return

    async def _run(self) -> None:
        try:
            while not self._stop_event.is_set() and self.vc.is_connected():
                config = build_live_config(
                    self.voice_name,
                    self.language,
                    enable_long_session=True,
                )
                try:
                    async with self.client.aio.live.connect(model=LIVE_MODEL, config=config) as session:
                        logger.info(
                            "VE.X. Live session connected in guild %s (voice=%s, lang=%s)",
                            self.guild.id,
                            self.voice_name,
                            self.language,
                        )
                        sender = asyncio.create_task(self._send_loop(session))
                        receiver = asyncio.create_task(self._receive_loop(session))
                        done, pending = await asyncio.wait(
                            {sender, receiver}, return_when=asyncio.FIRST_COMPLETED
                        )
                        for task in pending:
                            task.cancel()
                        for task in done:
                            if not task.cancelled() and task.exception():
                                raise task.exception()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "VE.X. Live connection dropped in guild %s (%s); retrying in 1s...",
                        self.guild.id,
                        exc,
                    )
                finally:
                    if self._current_output:
                        self._current_output.finish()
                        self._current_output = None
                    await self._end_output_turn()

                if not self._stop_event.is_set() and self.vc.is_connected():
                    await asyncio.sleep(1.0)
        except asyncio.CancelledError:
            pass
        finally:
            if self.vc.is_listening():
                self.vc.stop_listening()
            if self._current_output:
                self._current_output.finish()
                self._current_output = None
            await self._end_output_turn()
            if self._on_exit:
                self._on_exit()
            logger.info("VE.X. Live session closed in guild %s", self.guild.id)
