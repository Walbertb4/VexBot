import asyncio
from collections import deque
from dataclasses import dataclass
from enum import Enum
import logging
import math
import random
import shutil
from typing import Optional
from urllib.parse import urlparse

import discord
from discord import app_commands
from discord.ext import commands
import yt_dlp

from vex.audio import stop_playback
from vex.settings import SettingsStore
from vex.voice_coordinator import VoiceCoordinator

logger = logging.getLogger("specbot.music")

YTDLP_EXTRACT_OPTS = {
    "format": "bestaudio/best",
    "quiet": True,
    "no_warnings": True,
    "extract_flat": "in_playlist",
    "default_search": "ytsearch1",
    "ignoreerrors": True,
    "source_address": "0.0.0.0",
}

YTDLP_STREAM_OPTS = {
    "format": "bestaudio/best",
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "source_address": "0.0.0.0",
}

FFMPEG_OPTIONS = {
    "before_options": "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
    "options": "-vn",
}

QUEUE_PAGE_SIZE = 10


class LoopMode(Enum):
    OFF = "off"
    TRACK = "track"
    QUEUE = "queue"

    def next_mode(self) -> "LoopMode":
        order = [LoopMode.OFF, LoopMode.TRACK, LoopMode.QUEUE]
        return order[(order.index(self) + 1) % len(order)]

    @property
    def label(self) -> str:
        return {
            LoopMode.OFF: "Off",
            LoopMode.TRACK: "Track",
            LoopMode.QUEUE: "Queue",
        }[self]


@dataclass
class Track:
    title: str
    webpage_url: str
    duration: Optional[int] = None
    uploader: Optional[str] = None
    thumbnail: Optional[str] = None
    requester_name: Optional[str] = None
    stream_url: Optional[str] = None
    http_headers: Optional[dict[str, str]] = None

    @property
    def duration_text(self) -> str:
        if not self.duration:
            return "Live"
        hours, rem = divmod(int(self.duration), 3600)
        minutes, seconds = divmod(rem, 60)
        if hours:
            return f"{hours}:{minutes:02d}:{seconds:02d}"
        return f"{minutes}:{seconds:02d}"


def is_url(value: str) -> bool:
    parsed = urlparse(value.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def normalize_entry_url(entry: dict) -> Optional[str]:
    url = entry.get("webpage_url") or entry.get("url")
    if not url:
        return None
    if is_url(url):
        return url
    return f"https://www.youtube.com/watch?v={url}"


def is_playlist_url(value: str) -> bool:
    if not is_url(value):
        return False
    lowered = value.lower()
    return "list=" in lowered or "/playlist" in lowered


def _extract_tracks_sync(query: str, requester_name: str) -> list[Track]:
    cleaned = query.strip()
    target = cleaned if is_url(cleaned) else f"ytsearch1:{cleaned}"
    opts = (
        YTDLP_EXTRACT_OPTS
        if is_playlist_url(cleaned)
        else {**YTDLP_STREAM_OPTS, "default_search": "ytsearch1"}
    )
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(target, download=False)

    if not info:
        return []

    raw_entries = info.get("entries") if "entries" in info else [info]
    tracks: list[Track] = []
    for entry in raw_entries or []:
        if not entry:
            continue
        title = entry.get("title") or "Untitled"
        if title in ("[Deleted video]", "[Private video]"):
            continue
        webpage_url = normalize_entry_url(entry)
        if not webpage_url:
            continue
        direct_url = entry.get("url") if entry.get("acodec") or entry.get("ext") else None
        if direct_url and direct_url == webpage_url:
            direct_url = None
        tracks.append(
            Track(
                title=title,
                webpage_url=webpage_url,
                duration=entry.get("duration"),
                uploader=entry.get("uploader") or entry.get("channel"),
                thumbnail=entry.get("thumbnail"),
                requester_name=requester_name,
                stream_url=direct_url,
                http_headers=entry.get("http_headers") if direct_url else None,
            )
        )
    return tracks


def _resolve_stream_sync(track: Track) -> Track:
    with yt_dlp.YoutubeDL(YTDLP_STREAM_OPTS) as ydl:
        info = ydl.extract_info(track.webpage_url, download=False)
    if not info or not info.get("url"):
        raise RuntimeError(f"Could not resolve audio stream for: {track.title}")

    track.title = info.get("title") or track.title
    track.duration = info.get("duration") or track.duration
    track.uploader = info.get("uploader") or info.get("channel") or track.uploader
    track.thumbnail = info.get("thumbnail") or track.thumbnail
    track.stream_url = info["url"]
    track.http_headers = info.get("http_headers") or {}
    return track


def _build_ffmpeg_before_options(headers: dict[str, str]) -> str:
    before = FFMPEG_OPTIONS["before_options"]
    user_agent = headers.get("User-Agent")
    if user_agent:
        safe_ua = user_agent.replace('"', "")
        before = f'{before} -user_agent "{safe_ua}"'
    return before


class GuildPlayer:
    def __init__(self) -> None:
        self.queue: deque[Track] = deque()
        self.current: Optional[Track] = None
        self.loop_mode: LoopMode = LoopMode.OFF
        self.skip_requested: bool = False
        self.text_channel_id: Optional[int] = None
        self.lock = asyncio.Lock()

    def enqueue(self, tracks: list[Track]) -> int:
        self.queue.extend(tracks)
        return len(tracks)

    def next_track(self, skipped: bool = False) -> Optional[Track]:
        if self.current:
            if self.loop_mode == LoopMode.TRACK and not skipped:
                return self.current
            if self.loop_mode == LoopMode.QUEUE:
                self.queue.append(self.current)

        if not self.queue:
            self.current = None
            return None

        self.current = self.queue.popleft()
        return self.current

    def shuffle(self) -> int:
        items = list(self.queue)
        random.shuffle(items)
        self.queue = deque(items)
        return len(self.queue)

    def remove(self, position: int) -> Track:
        if position < 1 or position > len(self.queue):
            raise IndexError(f"Position must be between 1 and {len(self.queue)}.")
        items = list(self.queue)
        removed = items.pop(position - 1)
        self.queue = deque(items)
        return removed

    def clear(self) -> None:
        self.queue.clear()
        self.current = None
        self.loop_mode = LoopMode.OFF
        self.skip_requested = False


def _format_track_list(tracks: list[Track], start_index: int = 1, max_chars: int = 980) -> str:
    lines: list[str] = []
    total_len = 0
    for idx, track in enumerate(tracks, start=start_index):
        title = track.title if len(track.title) <= 65 else track.title[:62] + "..."
        line = f"`{idx}.` [{title}]({track.webpage_url}) `{track.duration_text}`"
        if total_len + len(line) + 1 > max_chars:
            break
        lines.append(line)
        total_len += len(line) + 1
    return "\n".join(lines)


def build_now_playing_embed(
    player: GuildPlayer, show_queue_preview: bool = False
) -> discord.Embed:
    track = player.current
    embed = discord.Embed(
        title="Now Playing",
        description=f"[{track.title}]({track.webpage_url})" if track else "Nothing playing.",
        color=discord.Color.blurple(),
    )
    if track:
        embed.add_field(name="Duration", value=track.duration_text, inline=True)
        embed.add_field(name="Loop", value=player.loop_mode.label, inline=True)
        embed.add_field(name="Up Next", value=f"{len(player.queue)} track(s)", inline=True)
        if show_queue_preview and player.queue:
            preview = list(player.queue)[:QUEUE_PAGE_SIZE]
            text = _format_track_list(preview, start_index=1)
            remaining = len(player.queue) - len(preview)
            if remaining > 0:
                text += f"\n*...and {remaining} more track(s) — click Queue to view all.*"
            embed.add_field(
                name=f"Playlist Tracks (First {len(preview)})",
                value=text,
                inline=False,
            )
        if track.uploader:
            embed.set_author(name=track.uploader)
        if track.thumbnail:
            embed.set_thumbnail(url=track.thumbnail)
        if track.requester_name:
            embed.set_footer(text=f"Requested by {track.requester_name}")
    return embed


def build_playlist_added_embed(tracks: list[Track]) -> discord.Embed:
    preview = tracks[:QUEUE_PAGE_SIZE]
    text = _format_track_list(preview, start_index=1)
    remaining = len(tracks) - len(preview)
    if remaining > 0:
        text += f"\n*...and {remaining} more track(s) added.*"
    return discord.Embed(
        title=f"Added {len(tracks)} Tracks from Playlist",
        description=text,
        color=discord.Color.blurple(),
    )


def build_queue_embed(player: GuildPlayer, page: int) -> tuple[discord.Embed, int]:
    total_pages = max(1, math.ceil(len(player.queue) / QUEUE_PAGE_SIZE))
    page = max(1, min(page, total_pages))

    embed = discord.Embed(title="Music Queue", color=discord.Color.blurple())
    if player.current:
        embed.add_field(
            name="Now Playing",
            value=f"[{player.current.title}]({player.current.webpage_url}) `{player.current.duration_text}`",
            inline=False,
        )

    if player.queue:
        start = (page - 1) * QUEUE_PAGE_SIZE
        end = start + QUEUE_PAGE_SIZE
        items = list(player.queue)[start:end]
        lines = [
            f"`{idx}.` [{t.title}]({t.webpage_url}) `{t.duration_text}`"
            for idx, t in enumerate(items, start=start + 1)
        ]
        embed.add_field(name="Up Next", value="\n".join(lines), inline=False)
    else:
        embed.add_field(name="Up Next", value="Queue is empty.", inline=False)

    embed.set_footer(
        text=f"Page {page}/{total_pages} • {len(player.queue)} queued • Loop: {player.loop_mode.label}"
    )
    return embed, total_pages


class QueueView(discord.ui.View):
    def __init__(self, player: GuildPlayer, page: int = 1) -> None:
        super().__init__(timeout=120)
        self.player = player
        self.page = page
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        total_pages = max(1, math.ceil(len(self.player.queue) / QUEUE_PAGE_SIZE))
        self.page = max(1, min(self.page, total_pages))
        self.prev_button.disabled = self.page <= 1
        self.next_button.disabled = self.page >= total_pages

    @discord.ui.button(label="Prev", style=discord.ButtonStyle.secondary)
    async def prev_button(
        self, interaction: discord.Interaction, _: discord.ui.Button
    ) -> None:
        self.page -= 1
        self._sync_buttons()
        embed, _ = build_queue_embed(self.player, self.page)
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary)
    async def next_button(
        self, interaction: discord.Interaction, _: discord.ui.Button
    ) -> None:
        self.page += 1
        self._sync_buttons()
        embed, _ = build_queue_embed(self.player, self.page)
        await interaction.response.edit_message(embed=embed, view=self)


class MusicCog(commands.Cog):
    def __init__(
        self,
        bot: commands.Bot,
        settings: Optional[SettingsStore] = None,
        coordinator: Optional[VoiceCoordinator] = None,
    ) -> None:
        self.bot = bot
        self.settings: SettingsStore = settings or getattr(bot, "settings", SettingsStore())
        self.coordinator: VoiceCoordinator = coordinator or getattr(
            bot, "coordinator", VoiceCoordinator(self.settings)
        )
        self.players: dict[int, GuildPlayer] = {}

    def get_player(self, guild_id: int) -> GuildPlayer:
        if guild_id not in self.players:
            self.players[guild_id] = GuildPlayer()
        return self.players[guild_id]

    def _is_panel_channel(self, guild_id: int, channel_id: Optional[int]) -> bool:
        return bool(channel_id and self.settings.get(guild_id).panel_channel_id == channel_id)

    async def _prefetch_next(self, player: GuildPlayer) -> None:
        if not player.queue:
            return
        upcoming = player.queue[0]
        if upcoming.stream_url:
            return
        try:
            await asyncio.to_thread(_resolve_stream_sync, upcoming)
        except Exception as exc:
            logger.debug("Prefetch failed for %s: %s", upcoming.webpage_url, exc)

    async def _play_next(
        self,
        guild: discord.Guild,
        skipped: bool = False,
        interaction: Optional[discord.Interaction] = None,
        notice: Optional[str] = None,
        show_queue_preview: bool = False,
        ephemeral: bool = False,
    ) -> None:
        player = self.get_player(guild.id)
        async with player.lock:
            vc = guild.voice_client
            if not vc or not vc.is_connected():
                player.clear()
                self.coordinator.notify_state_change(guild.id)
                return
            if vc.is_playing() or vc.is_paused():
                return

            while True:
                track = player.next_track(skipped=skipped)
                skipped = False
                if not track:
                    self.coordinator.notify_state_change(guild.id)
                    if interaction:
                        await interaction.followup.send(
                            "No playable tracks found.", ephemeral=ephemeral
                        )
                    return

                if not track.stream_url:
                    try:
                        await asyncio.to_thread(_resolve_stream_sync, track)
                    except Exception as exc:
                        logger.warning("Failed to resolve %s: %s", track.webpage_url, exc)
                        await self._send_channel_notice(
                            guild, f"Skipped unavailable track: **{track.title}**"
                        )
                        skipped = True
                        continue

                pcm_source = discord.FFmpegPCMAudio(
                    track.stream_url,
                    before_options=_build_ffmpeg_before_options(track.http_headers or {}),
                    options=FFMPEG_OPTIONS["options"],
                )
                self.coordinator.play_primary(
                    guild,
                    pcm_source,
                    channel="music",
                    after=lambda err: asyncio.run_coroutine_threadsafe(
                        self._after_playback(guild, err), self.bot.loop
                    ),
                )
                logger.info("Started playback in guild %s: %s", guild.id, track.title)
                await self._send_now_playing(
                    guild,
                    player,
                    interaction=interaction,
                    notice=notice,
                    show_queue_preview=show_queue_preview,
                    ephemeral=ephemeral,
                )
                if player.queue:
                    asyncio.create_task(self._prefetch_next(player))
                return

    async def _after_playback(
        self, guild: discord.Guild, error: Optional[Exception]
    ) -> None:
        if error:
            logger.error("Playback error in guild %s: %s", guild.id, error)
        player = self.get_player(guild.id)
        skipped = player.skip_requested
        player.skip_requested = False
        await self._play_next(guild, skipped=skipped)

    async def _send_channel_notice(self, guild: discord.Guild, content: str) -> None:
        if await self.coordinator.send_log(guild, content):
            return
        player = self.get_player(guild.id)
        if not player.text_channel_id or self._is_panel_channel(guild.id, player.text_channel_id):
            return
        channel = guild.get_channel(player.text_channel_id)
        if isinstance(channel, discord.TextChannel):
            await channel.send(content)

    async def _send_now_playing(
        self,
        guild: discord.Guild,
        player: GuildPlayer,
        interaction: Optional[discord.Interaction] = None,
        notice: Optional[str] = None,
        show_queue_preview: bool = False,
        ephemeral: bool = False,
    ) -> None:
        embed = build_now_playing_embed(player, show_queue_preview=show_queue_preview)
        cfg = self.settings.get(guild.id)
        if interaction:
            await interaction.followup.send(content=notice, embed=embed, ephemeral=ephemeral)
            if cfg.log_channel_id and interaction.channel_id != cfg.log_channel_id:
                await self.coordinator.send_log(guild, notice, embed=embed)
            return
        if await self.coordinator.send_log(guild, notice, embed=embed):
            return
        if not player.text_channel_id or self._is_panel_channel(guild.id, player.text_channel_id):
            return
        channel = guild.get_channel(player.text_channel_id)
        if isinstance(channel, discord.TextChannel):
            await channel.send(content=notice, embed=embed)

    async def voice_play(
        self, guild: discord.Guild, query: str, text_channel_id: Optional[int] = None
    ) -> str:
        vc = guild.voice_client
        if not vc or not vc.is_connected():
            return "Bot is not connected to a voice channel."
        try:
            tracks = await asyncio.to_thread(_extract_tracks_sync, query, "VE.X.")
        except Exception as exc:
            logger.exception("Voice-triggered yt-dlp extraction failed")
            return f"Failed to search '{query}': {exc}"
        if not tracks:
            return f"No playable tracks found for '{query}'."

        player = self.get_player(guild.id)
        if text_channel_id and not self._is_panel_channel(guild.id, text_channel_id):
            player.text_channel_id = text_channel_id
        added = player.enqueue(tracks)
        self.coordinator.notify_state_change(guild.id)

        if player.current is None:
            for _ in range(60):
                if not vc.is_playing():
                    break
                await asyncio.sleep(0.1)
            if not (vc.is_playing() or vc.is_paused()):
                await self._play_next(guild, show_queue_preview=added > 1)
                return f"Now playing: {tracks[0].title}"

        if added == 1:
            return f"Added to queue: {tracks[0].title}"
        return f"Added {added} tracks from playlist to queue."

    def voice_skip(self, guild: discord.Guild, count: int = 1, skip_all: bool = False) -> str:
        vc = guild.voice_client
        player = self.get_player(guild.id)
        if not vc or not (vc.is_playing() or vc.is_paused()):
            if skip_all and player.queue:
                cleared = len(player.queue)
                player.queue.clear()
                self.coordinator.notify_state_change(guild.id)
                return f"Cleared {cleared} queued track(s)."
            return "Nothing is currently playing."
        if skip_all:
            skipped = 1 + len(player.queue)
            player.queue.clear()
            player.skip_requested = True
            stop_playback(vc)
            self.coordinator.notify_state_change(guild.id)
            return f"Skipped all {skipped} track(s) and cleared the queue."
        count = max(1, int(count))
        dropped = 0
        while dropped < count - 1 and player.queue:
            player.queue.popleft()
            dropped += 1
        skipped = 1 + dropped
        player.skip_requested = True
        stop_playback(vc)
        self.coordinator.notify_state_change(guild.id)
        return "Skipped the current track." if skipped == 1 else f"Skipped {skipped} tracks."

    def voice_stop(self, guild: discord.Guild) -> str:
        player = self.get_player(guild.id)
        player.clear()
        self.coordinator.stop_music_playback(guild)
        return "Stopped music and cleared the queue."

    def voice_set_volume(self, guild: discord.Guild, level: int) -> str:
        updated = self.settings.update(guild.id, music_volume=level)
        self.coordinator.apply_live_volumes(guild)
        return f"Music volume set to {updated.music_volume}%."

    def voice_get_queue(self, guild: discord.Guild) -> str:
        player = self.get_player(guild.id)
        parts: list[str] = []
        if player.current:
            parts.append(f"Now playing: {player.current.title} ({player.current.duration_text}).")
        else:
            parts.append("Nothing is currently playing.")
        if player.queue:
            upcoming = [f"{i}. {t.title}" for i, t in enumerate(list(player.queue)[:5], start=1)]
            extra = len(player.queue) - len(upcoming)
            suffix = f" (+{extra} more)" if extra > 0 else ""
            parts.append(f"Up next ({len(player.queue)}): " + ", ".join(upcoming) + suffix + ".")
        else:
            parts.append("Queue is empty.")
        return " ".join(parts)

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if self.bot.user and member.id == self.bot.user.id and before.channel and not after.channel:
            self.get_player(member.guild.id).clear()
            self.coordinator.notify_state_change(member.guild.id)
            return

        vc = member.guild.voice_client
        if not vc or not vc.is_connected() or not vc.channel:
            return
        if before.channel == vc.channel and after.channel != vc.channel:
            humans = [m for m in vc.channel.members if not m.bot]
            if not humans:
                if self.settings.get(member.guild.id).stay_247:
                    return
                self.get_player(member.guild.id).clear()
                await self.coordinator.disconnect(member.guild)
                logger.info("Auto-left empty voice channel in guild %s", member.guild.id)

    async def play_query(
        self,
        interaction: discord.Interaction,
        query: str,
        volume: Optional[int] = None,
        ephemeral: Optional[bool] = None,
    ) -> None:
        if not shutil.which("ffmpeg"):
            await interaction.response.send_message(
                "FFmpeg is not installed or not in PATH on the host machine.",
                ephemeral=True,
            )
            return
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not interaction.user.voice or not interaction.user.voice.channel:
            await interaction.response.send_message("Join a voice channel first.", ephemeral=True)
            return

        cleaned = query.strip()
        if not cleaned:
            await interaction.response.send_message(
                "Provide a song name or YouTube URL.", ephemeral=True
            )
            return

        use_ephemeral = (
            ephemeral
            if ephemeral is not None
            else self._is_panel_channel(interaction.guild.id, interaction.channel_id)
        )
        await interaction.response.defer(ephemeral=use_ephemeral)

        try:
            vc, tracks = await asyncio.gather(
                self.coordinator.ensure_connected(interaction.user.voice.channel),
                asyncio.to_thread(_extract_tracks_sync, cleaned, interaction.user.display_name),
            )
        except Exception as exc:
            logger.exception("Failed to connect or extract track")
            await interaction.followup.send(f"Failed to load `{cleaned}`: {exc}", ephemeral=use_ephemeral)
            return

        if not tracks:
            await interaction.followup.send("No playable tracks found.", ephemeral=use_ephemeral)
            return

        player = self.get_player(interaction.guild.id)
        if interaction.channel_id and not use_ephemeral:
            player.text_channel_id = interaction.channel_id
        if volume is not None:
            self.settings.update(interaction.guild.id, music_volume=volume)
            self.coordinator.apply_live_volumes(interaction.guild)

        added = player.enqueue(tracks)
        self.coordinator.notify_state_change(interaction.guild.id)

        if not (vc.is_playing() or vc.is_paused()):
            notice = f"Added **{added}** tracks from playlist to the queue." if added > 1 else None
            await self._play_next(
                interaction.guild,
                interaction=interaction,
                notice=notice,
                show_queue_preview=added > 1,
                ephemeral=use_ephemeral,
            )
            return

        cfg = self.settings.get(interaction.guild.id)
        if added == 1:
            track = tracks[0]
            msg = f"Added to queue: **[{track.title}](<{track.webpage_url}>)** `{track.duration_text}`"
            await interaction.followup.send(msg, suppress_embeds=True, ephemeral=use_ephemeral)
            if cfg.log_channel_id and interaction.channel_id != cfg.log_channel_id:
                await self.coordinator.send_log(interaction.guild, msg)
        else:
            embed = build_playlist_added_embed(tracks)
            await interaction.followup.send(embed=embed, view=QueueView(player), ephemeral=use_ephemeral)
            if cfg.log_channel_id and interaction.channel_id != cfg.log_channel_id:
                await self.coordinator.send_log(interaction.guild, embed=embed)
        if len(player.queue) == added:
            asyncio.create_task(self._prefetch_next(player))

    @app_commands.command(name="play", description="Play a YouTube search query, video link, or playlist link.")
    @app_commands.describe(
        query="Search keywords, YouTube video URL, or playlist URL",
        volume="Optional music volume percentage (0-1000, persisted)",
    )
    async def play(
        self,
        interaction: discord.Interaction,
        query: str,
        volume: Optional[app_commands.Range[int, 0, 1000]] = None,
    ) -> None:
        await self.play_query(interaction, query, volume=volume)

    @app_commands.command(name="skip", description="Skip the current track, multiple tracks, or the entire queue.")
    @app_commands.describe(
        count="Number of tracks to skip (default: 1)",
        all="Skip the current track and clear all queued tracks",
    )
    async def skip(
        self,
        interaction: discord.Interaction,
        count: app_commands.Range[int, 1, 100] = 1,
        all: bool = False,
    ) -> None:
        if not interaction.guild:
            return
        msg = self.voice_skip(interaction.guild, count=count, skip_all=all)
        await interaction.response.send_message(msg, ephemeral=True)

    @app_commands.command(name="queue", description="Show the current music queue.")
    async def queue(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        ephemeral = self._is_panel_channel(interaction.guild.id, interaction.channel_id)
        player = self.get_player(interaction.guild.id)
        view = QueueView(player)
        embed, _ = build_queue_embed(player, 1)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=ephemeral)

    @app_commands.command(name="pause", description="Pause playback.")
    async def pause(self, interaction: discord.Interaction) -> None:
        vc = interaction.guild.voice_client if interaction.guild else None
        if not vc or not vc.is_playing():
            await interaction.response.send_message("Nothing is currently playing.", ephemeral=True)
            return
        vc.pause()
        self.coordinator.notify_state_change(interaction.guild.id)
        await interaction.response.send_message("Paused playback.", ephemeral=True)

    @app_commands.command(name="resume", description="Resume paused playback.")
    async def resume(self, interaction: discord.Interaction) -> None:
        vc = interaction.guild.voice_client if interaction.guild else None
        if not vc or not vc.is_paused():
            await interaction.response.send_message("Playback is not paused.", ephemeral=True)
            return
        vc.resume()
        self.coordinator.notify_state_change(interaction.guild.id)
        await interaction.response.send_message("Resumed playback.", ephemeral=True)

    @app_commands.command(name="stop", description="Stop playback, clear the queue, and disconnect.")
    async def stop(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        vc = interaction.guild.voice_client
        if not vc or not vc.is_connected():
            await interaction.response.send_message("Bot is not in a voice channel.", ephemeral=True)
            return
        self.get_player(interaction.guild.id).clear()
        await self.coordinator.disconnect(interaction.guild, clear_last_channel=True)
        await interaction.response.send_message("Stopped playback and disconnected.", ephemeral=True)

    @app_commands.command(name="shuffle", description="Shuffle the upcoming tracks in the queue.")
    async def shuffle(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        if len(player.queue) < 2:
            await interaction.response.send_message(
                "Need at least 2 tracks in the queue to shuffle.", ephemeral=True
            )
            return
        count = player.shuffle()
        self.coordinator.notify_state_change(interaction.guild.id)
        await interaction.response.send_message(
            f"Shuffled **{count}** tracks in the queue.", ephemeral=True
        )

    @app_commands.command(name="loop", description="Set loop mode (off, track, or queue).")
    @app_commands.choices(
        mode=[
            app_commands.Choice(name="Off", value="off"),
            app_commands.Choice(name="Track", value="track"),
            app_commands.Choice(name="Queue", value="queue"),
        ]
    )
    async def loop(self, interaction: discord.Interaction, mode: app_commands.Choice[str]) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        player.loop_mode = LoopMode(mode.value)
        self.coordinator.notify_state_change(interaction.guild.id)
        await interaction.response.send_message(
            f"Loop mode set to **{player.loop_mode.label}**.", ephemeral=True
        )

    @app_commands.command(name="volume", description="Adjust live music playback volume (0-1000%).")
    @app_commands.describe(level="Volume percentage (0-1000)")
    async def volume(
        self, interaction: discord.Interaction, level: app_commands.Range[int, 0, 1000]
    ) -> None:
        if not interaction.guild:
            return
        msg = self.voice_set_volume(interaction.guild, level)
        await interaction.response.send_message(msg, ephemeral=True)

    @app_commands.command(name="remove", description="Remove a track from the queue by its position.")
    @app_commands.describe(position="1-based track position shown in /queue")
    async def remove(self, interaction: discord.Interaction, position: int) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        if not player.queue:
            await interaction.response.send_message("The queue is empty.", ephemeral=True)
            return
        try:
            removed = player.remove(position)
        except IndexError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        self.coordinator.notify_state_change(interaction.guild.id)
        await interaction.response.send_message(
            f"Removed **#{position}**: **{removed.title}**.", ephemeral=True
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MusicCog(bot))
