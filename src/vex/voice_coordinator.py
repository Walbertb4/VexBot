import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import logging
from typing import Any, AsyncIterator, Awaitable, Callable, Optional

import discord
from discord.ext import voice_recv

from vex.audio import MixingAudioSource, stop_playback
from vex.settings import SettingsStore

logger = logging.getLogger("specbot.coordinator")


@dataclass
class _GuildVoiceState:
    ai_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    active_session: Optional[Any] = None
    live_mute_waiters: int = 0
    refresh_task: Optional[asyncio.Task[None]] = None


class VoiceCoordinator:
    """Single per-guild owner of VoiceRecvClient, audio mixing, live volumes, and AI FIFO queue."""

    def __init__(
        self,
        settings: SettingsStore,
        *,
        refresh_debounce: float = 0.15,
    ) -> None:
        self.settings = settings
        self._refresh_debounce = max(0.0, float(refresh_debounce))
        self._guilds: dict[int, _GuildVoiceState] = {}
        self._panel_refresh: Optional[Callable[[int], Awaitable[None]]] = None

    def _state(self, guild_id: int) -> _GuildVoiceState:
        state = self._guilds.get(guild_id)
        if state is None:
            state = _GuildVoiceState()
            self._guilds[guild_id] = state
        return state

    def set_panel_refresh_callback(
        self, callback: Optional[Callable[[int], Awaitable[None]]]
    ) -> None:
        self._panel_refresh = callback

    def notify_state_change(self, guild_id: int) -> None:
        if self._panel_refresh is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        state = self._state(guild_id)
        if state.refresh_task and not state.refresh_task.done():
            state.refresh_task.cancel()

        async def _debounced() -> None:
            try:
                if self._refresh_debounce > 0:
                    await asyncio.sleep(self._refresh_debounce)
                if self._panel_refresh is not None:
                    await self._panel_refresh(guild_id)
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("Panel refresh failed for guild %s", guild_id)

        state.refresh_task = loop.create_task(_debounced(), name=f"vex-panel-refresh-{guild_id}")

    async def ensure_connected(
        self,
        channel: discord.VoiceChannel,
        *,
        allow_move_while_playing: bool = True,
    ) -> voice_recv.VoiceRecvClient:
        guild = channel.guild
        vc = guild.voice_client
        if vc and not isinstance(vc, voice_recv.VoiceRecvClient):
            await vc.disconnect()
            vc = None

        if not vc or not vc.is_connected():
            vc = await channel.connect(cls=voice_recv.VoiceRecvClient)
            if self.settings.get(guild.id).last_voice_channel_id != channel.id:
                self.settings.update(guild.id, last_voice_channel_id=channel.id)
            self.notify_state_change(guild.id)
            return vc

        if vc.channel != channel:
            if not allow_move_while_playing and vc.is_playing():
                raise RuntimeError("Bot is currently playing in another voice channel.")
            await vc.move_to(channel)
            if self.settings.get(guild.id).last_voice_channel_id != channel.id:
                self.settings.update(guild.id, last_voice_channel_id=channel.id)
            self.notify_state_change(guild.id)
        return vc

    async def disconnect(self, guild: discord.Guild, *, clear_last_channel: bool = False) -> bool:
        await self.stop_session(guild.id)
        if clear_last_channel and self.settings.get(guild.id).last_voice_channel_id is not None:
            self.settings.update(guild.id, last_voice_channel_id=None)
        vc = guild.voice_client
        if not vc or not vc.is_connected():
            self.notify_state_change(guild.id)
            return False
        # Only call vc.stop() immediately before disconnecting (never kills active listening otherwise).
        vc.stop()
        await vc.disconnect()
        self.notify_state_change(guild.id)
        return True

    def get_session(self, guild_id: int) -> Optional[Any]:
        return self._state(guild_id).active_session

    def set_session(self, guild_id: int, session: Any) -> None:
        self._state(guild_id).active_session = session
        self.notify_state_change(guild_id)

    def clear_session_if_current(self, guild_id: int, session: Any) -> None:
        state = self._state(guild_id)
        if state.active_session is session:
            state.active_session = None
            self.notify_state_change(guild_id)

    async def stop_session(self, guild_id: int) -> bool:
        state = self._state(guild_id)
        old = state.active_session
        state.active_session = None
        if old is None:
            return False
        await old.stop()
        self.notify_state_change(guild_id)
        return True

    def get_mode(self, guild: discord.Guild) -> str:
        vc = guild.voice_client
        if not vc or not vc.is_connected():
            return "disconnected"
        session = self.get_session(guild.id)
        if session is None:
            return "paused"
        return str(getattr(session, "mode", "wake"))

    def get_volumes(self, guild_id: int) -> dict[str, float]:
        s = self.settings.get(guild_id)
        return {
            "music": s.music_volume / 100.0,
            "ai": s.ai_volume / 100.0,
            "chime": s.chime_volume / 100.0,
            "tts": s.tts_volume / 100.0,
        }

    def apply_live_volumes(self, guild: discord.Guild) -> None:
        vc = guild.voice_client
        if vc and isinstance(vc.source, MixingAudioSource):
            for channel, vol in self.get_volumes(guild.id).items():
                vc.source.set_volume(channel, vol)
        self.notify_state_change(guild.id)

    def play_primary(
        self,
        guild: discord.Guild,
        source: discord.AudioSource,
        *,
        channel: str = "music",
        after: Optional[Callable[[Optional[Exception]], Any]] = None,
    ) -> MixingAudioSource:
        vc = guild.voice_client
        if not vc or not vc.is_connected():
            source.cleanup()
            raise RuntimeError("Bot is not connected to a voice channel.")
        mixer = MixingAudioSource(
            source,
            primary_channel=channel,
            volumes=self.get_volumes(guild.id),
        )
        vc.play(mixer, after=after)
        self.notify_state_change(guild.id)
        return mixer

    def play_overlay(
        self,
        guild: discord.Guild,
        source: discord.AudioSource,
        *,
        channel: str = "ai",
        volume: Optional[float] = None,
    ) -> MixingAudioSource:
        """Attach an immediate overlay (AI speech, chime, or /read TTS) without touching FIFO."""
        vc = guild.voice_client
        if not vc or not vc.is_connected():
            source.cleanup()
            raise RuntimeError("Bot is not connected to a voice channel.")

        if vc.is_playing() and isinstance(vc.source, MixingAudioSource):
            vc.source.add_overlay(source, volume=volume, channel=channel)
            return vc.source

        if not vc.is_playing() and not vc.is_paused():
            mixer = MixingAudioSource(
                source,
                primary_channel=channel,
                primary_volume=volume,
                volumes=self.get_volumes(guild.id),
            )
            vc.play(mixer)
            return mixer

        source.cleanup()
        raise RuntimeError("Cannot play overlay over the current paused or non-mixing audio source.")

    def stop_music_playback(self, guild: discord.Guild) -> None:
        vc = guild.voice_client
        if vc and (vc.is_playing() or vc.is_paused()):
            stop_playback(vc)
            self.notify_state_change(guild.id)

    async def send_log(
        self,
        guild: discord.Guild,
        content: Optional[str] = None,
        *,
        embed: Optional[discord.Embed] = None,
    ) -> bool:
        """Post a public activity log message/embed to the guild's configured log channel."""
        if not content and embed is None:
            return False
        cfg = self.settings.get(guild.id)
        if not cfg.log_channel_id or cfg.log_channel_id == cfg.panel_channel_id:
            return False
        channel = guild.get_channel(cfg.log_channel_id)
        if channel is None or not hasattr(channel, "send"):
            return False
        try:
            await channel.send(
                content=content,
                embed=embed,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return True
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.debug("Skipping log send in guild %s: %s", guild.id, exc)
            return False

    @asynccontextmanager
    async def ai_speech_turn(self, guild_id: int, *, source: str = "ai") -> AsyncIterator[None]:
        """Acquire the per-guild FIFO AI speech queue; mutes LiveSession cleanly around /askvoice."""
        state = self._state(guild_id)
        muted_live = False

        if source != "live":
            session = state.active_session
            if session is not None and getattr(session, "mode", None) == "live":
                state.live_mute_waiters += 1
                muted_live = True
                sink = getattr(session, "sink", None)
                if sink is not None:
                    sink.muted = True

        try:
            async with state.ai_lock:
                yield
        finally:
            if muted_live:
                state.live_mute_waiters = max(0, state.live_mute_waiters - 1)
                if state.live_mute_waiters == 0:
                    session = state.active_session
                    if session is not None and getattr(session, "mode", None) == "live":
                        drain = getattr(session, "drain_queue", None)
                        if callable(drain):
                            drain()
                        sink = getattr(session, "sink", None)
                        if sink is not None:
                            sink.muted = False
