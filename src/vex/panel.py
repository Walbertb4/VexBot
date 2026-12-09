import logging
from typing import Any, Optional

import discord
from discord.ext import commands

from vex.cogs.music import QueueView, build_queue_embed
from vex.live_sessions import LANGUAGE_LABELS
from vex.memory import load_facts, replace_facts
from vex.settings import GuildSettings, VALID_LANGUAGES, VALID_VOICES

logger = logging.getLogger("specbot.panel")

MODE_META = {
    "wake": ('Wake-Word ("Vex")', discord.Color.blurple()),
    "live": ("Continuous Live", discord.Color.green()),
    "paused": ("Paused (Not Listening)", discord.Color.orange()),
    "disconnected": ("Disconnected", discord.Color.dark_grey()),
}


def has_manage_guild(user: Any) -> bool:
    perms = getattr(user, "guild_permissions", None)
    return bool(perms and getattr(perms, "manage_guild", False))


def parse_volumes_sensitivity(
    music_raw: str,
    ai_raw: str,
    chime_raw: str,
    sensitivity_raw: str,
) -> tuple[Optional[dict[str, int]], str]:
    """Parse and validate modal inputs for music/AI/chime volumes (0-1000) and sensitivity (0-100)."""
    specs = [
        ("Music Volume", "music_volume", music_raw, 0, 1000),
        ("AI Volume", "ai_volume", ai_raw, 0, 1000),
        ("Chime Volume", "chime_volume", chime_raw, 0, 1000),
        ("Wake Sensitivity", "sensitivity", sensitivity_raw, 0, 100),
    ]
    parsed: dict[str, int] = {}
    for label, key, raw, lo, hi in specs:
        cleaned = raw.strip().rstrip("%").strip()
        try:
            value = int(cleaned)
        except ValueError:
            return None, f"{label} must be a whole number between {lo} and {hi}."
        if not (lo <= value <= hi):
            return None, f"{label} must be between {lo} and {hi}."
        parsed[key] = value
    return parsed, ""


class VolumesSensitivityModal(discord.ui.Modal, title="Volumes & Wake Sensitivity"):
    music_input = discord.ui.TextInput(
        label="Music Volume (0-1000%)",
        placeholder="40",
        max_length=5,
    )
    ai_input = discord.ui.TextInput(
        label="VE.X. AI Voice Volume (0-1000%)",
        placeholder="140",
        max_length=5,
    )
    chime_input = discord.ui.TextInput(
        label="Wake Chime Volume (0-1000%)",
        placeholder="100",
        max_length=5,
    )
    sensitivity_input = discord.ui.TextInput(
        label="Wake Sensitivity (0-100%)",
        placeholder="80",
        max_length=4,
    )

    def __init__(self, bot: commands.Bot, guild_id: int, current: GuildSettings) -> None:
        super().__init__()
        self.bot = bot
        self.guild_id = guild_id
        self.music_input.default = str(current.music_volume)
        self.ai_input.default = str(current.ai_volume)
        self.chime_input.default = str(current.chime_volume)
        self.sensitivity_input.default = str(current.sensitivity)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not has_manage_guild(interaction.user):
            await interaction.response.send_message(
                "You need `Manage Server` permission to change VE.X. settings.",
                ephemeral=True,
            )
            return

        values, err = parse_volumes_sensitivity(
            self.music_input.value,
            self.ai_input.value,
            self.chime_input.value,
            self.sensitivity_input.value,
        )
        if err or values is None:
            await interaction.response.send_message(err, ephemeral=True)
            return

        old_sens = self.bot.settings.get(self.guild_id).sensitivity
        updated = self.bot.settings.update(self.guild_id, **values)
        if interaction.guild:
            self.bot.coordinator.apply_live_volumes(interaction.guild)
            if updated.sensitivity != old_sens:
                live_cog = self.bot.get_cog("LiveCog")
                vc = interaction.guild.voice_client
                if live_cog and vc and vc.is_connected():
                    await live_cog.restart_active_session(
                        interaction.guild, vc, interaction.channel_id
                    )

        await interaction.response.send_message(
            f"Updated — Music `{updated.music_volume}%`, AI `{updated.ai_volume}%`, "
            f"Chime `{updated.chime_volume}%`, Sensitivity `{updated.sensitivity}%`.",
            ephemeral=True,
        )


class MemoryEditorModal(discord.ui.Modal, title="Edit VE.X. Memory"):
    facts_input = discord.ui.TextInput(
        label="Saved facts (one per line; empty to clear)",
        placeholder="Call the user Bombo\nLikes rock music",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=4000,
    )

    def __init__(self, bot: commands.Bot, guild_id: int, current_facts: list[str]) -> None:
        super().__init__()
        self.bot = bot
        self.guild_id = guild_id
        self.facts_input.default = "\n".join(current_facts)[:4000]

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not has_manage_guild(interaction.user):
            await interaction.response.send_message(
                "You need `Manage Server` permission to edit VE.X. memory.",
                ephemeral=True,
            )
            return
        saved = replace_facts(self.facts_input.value.splitlines())
        self.bot.coordinator.notify_state_change(self.guild_id)
        await interaction.response.send_message(
            f"Saved **{len(saved)}** memory item(s).", ephemeral=True
        )


class PlayTrackModal(discord.ui.Modal, title="Play Music or Playlist"):
    query_input = discord.ui.TextInput(
        label="Song name, YouTube link, or playlist URL",
        placeholder="e.g. Daft Punk or https://youtu.be/...",
        style=discord.TextStyle.short,
        max_length=300,
    )

    def __init__(self, bot: commands.Bot) -> None:
        super().__init__()
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        music_cog = self.bot.get_cog("MusicCog")
        if music_cog is None:
            await interaction.response.send_message("Music module is not loaded.", ephemeral=True)
            return
        await music_cog.play_query(interaction, self.query_input.value, ephemeral=True)


class _PanelButton(discord.ui.Button):
    def __init__(self, handler, **kwargs) -> None:
        super().__init__(**kwargs)
        self._handler = handler

    async def callback(self, interaction: discord.Interaction) -> None:
        await self._handler(interaction)


class _PanelSelect(discord.ui.Select):
    def __init__(self, handler, **kwargs) -> None:
        super().__init__(**kwargs)
        self._handler = handler

    async def callback(self, interaction: discord.Interaction) -> None:
        await self._handler(interaction, self)


class VexPanelView(discord.ui.LayoutView):
    """Persistent full-width Components V2 control panel with integrated grouped controls."""

    def __init__(self, bot: commands.Bot, guild: Optional[discord.Guild] = None) -> None:
        super().__init__(timeout=None)
        self.bot = bot

        # Compute live guild snapshot (or safe defaults for startup persistent registration)
        cfg = bot.settings.get(guild.id) if guild is not None else GuildSettings()
        vc = getattr(guild, "voice_client", None) if guild is not None else None
        connected = bool(vc and vc.is_connected())
        is_paused = bool(vc and vc.is_paused())
        mode = bot.coordinator.get_mode(guild) if guild is not None else "disconnected"
        mode_label, accent = MODE_META.get(mode, (mode, discord.Color.blurple()))
        channel_name = vc.channel.name if connected and vc and vc.channel else "Disconnected"
        lang_label = LANGUAGE_LABELS.get(cfg.language, cfg.language)

        track = None
        queue_len = 0
        loop_label = "Off"
        if guild is not None:
            music_cog = bot.get_cog("MusicCog") if hasattr(bot, "get_cog") else None
            if music_cog is not None:
                player = music_cog.get_player(guild.id)
                track = player.current
                queue_len = len(player.queue)
                loop_label = player.loop_mode.label

        memory_count = len(load_facts()) if guild is not None else 0

        if track is not None:
            status = " `(Paused)`" if is_paused else ""
            title_link = (
                f"[{track.title[:80]}]({track.webpage_url})"
                if getattr(track, "webpage_url", None)
                else track.title[:80]
            )
            now_playing_line = f"**Now Playing:** {title_link} `{track.duration_text}`{status}"
        else:
            now_playing_line = "**Now Playing:** Nothing playing"

        header_text = (
            f"## VE.X. Control Panel\n"
            f"**Voice:** `{channel_name}`  •  **Mode:** `{mode_label}`  •  **Memory:** `{memory_count} fact(s)`"
        )
        music_status_text = (
            f"{now_playing_line}\n"
            f"**Queue:** `{queue_len} track(s)`  •  **Loop:** `{loop_label}`  •  **Music Vol:** `{cfg.music_volume}%`"
        )

        # Pick track cover thumbnail when playing, or bot avatar when idle
        thumb_url: Optional[str] = getattr(track, "thumbnail", None) if track else None
        if not thumb_url:
            bot_user = getattr(bot, "user", None)
            avatar = getattr(bot_user, "display_avatar", None)
            if avatar is not None:
                thumb_url = str(avatar.url)

        # Row 0: Session Controls
        self.join_leave_btn = _PanelButton(
            self._on_join_leave,
            label="Leave" if connected else "Join",
            style=discord.ButtonStyle.danger if connected else discord.ButtonStyle.success,
            custom_id="vex:panel:join_leave",
        )
        self.live_toggle_btn = _PanelButton(
            self._on_live_toggle,
            label="Live Session: On" if mode == "live" else "Live Session: Off",
            style=discord.ButtonStyle.success if mode == "live" else discord.ButtonStyle.secondary,
            disabled=not connected,
            custom_id="vex:panel:live_toggle",
        )
        self.listen_toggle_btn = _PanelButton(
            self._on_listen_toggle,
            label="Pause Listening" if mode in ("wake", "live") else "Resume Wake-Word",
            style=discord.ButtonStyle.secondary if mode in ("wake", "live") else discord.ButtonStyle.primary,
            disabled=not connected,
            custom_id="vex:panel:listen_toggle",
        )
        self.stay_247_btn = _PanelButton(
            self._on_stay_247,
            label="24/7 Stay: On" if cfg.stay_247 else "24/7 Stay: Off",
            style=discord.ButtonStyle.success if cfg.stay_247 else discord.ButtonStyle.secondary,
            custom_id="vex:panel:stay_247",
        )
        self.restart_btn = _PanelButton(
            self._on_restart,
            label="Restart",
            style=discord.ButtonStyle.danger,
            custom_id="vex:panel:restart",
        )

        # Row 1A & 1B: Music Controls
        self.music_play_btn = _PanelButton(
            self._on_music_play,
            label="Play",
            style=discord.ButtonStyle.success,
            custom_id="vex:panel:music_play",
        )
        self.music_pause_btn = _PanelButton(
            self._on_music_pause,
            label="Resume" if is_paused else "Pause / Resume",
            style=discord.ButtonStyle.primary,
            disabled=not connected,
            custom_id="vex:panel:music_pause",
        )
        self.music_skip_btn = _PanelButton(
            self._on_music_skip,
            label="Skip",
            style=discord.ButtonStyle.secondary,
            disabled=not connected,
            custom_id="vex:panel:music_skip",
        )
        self.music_skip_all_btn = _PanelButton(
            self._on_music_skip_all,
            label="Skip All",
            style=discord.ButtonStyle.secondary,
            disabled=not connected,
            custom_id="vex:panel:music_skip_all",
        )
        self.music_stop_btn = _PanelButton(
            self._on_music_stop,
            label="Stop Music",
            style=discord.ButtonStyle.danger,
            disabled=not connected,
            custom_id="vex:panel:music_stop",
        )
        self.music_queue_btn = _PanelButton(
            self._on_music_queue,
            label="Queue",
            style=discord.ButtonStyle.secondary,
            custom_id="vex:panel:music_queue",
        )
        self.music_loop_btn = _PanelButton(
            self._on_music_loop,
            label=f"Loop: {loop_label}",
            style=discord.ButtonStyle.primary if loop_label != "Off" else discord.ButtonStyle.secondary,
            disabled=not connected,
            custom_id="vex:panel:music_loop",
        )
        self.music_shuffle_btn = _PanelButton(
            self._on_music_shuffle,
            label="Shuffle",
            style=discord.ButtonStyle.secondary,
            disabled=not connected,
            custom_id="vex:panel:music_shuffle",
        )

        # Row 2 & 3: Voice & Language Selects (manage_guild)
        self.voice_select = _PanelSelect(
            self._on_voice_select,
            placeholder="Select VE.X. Voice",
            options=[
                discord.SelectOption(label=v, value=v, default=(v == cfg.voice))
                for v in VALID_VOICES
            ],
            custom_id="vex:panel:voice_select",
        )
        self.language_select = _PanelSelect(
            self._on_language_select,
            placeholder="Select Response Language",
            options=[
                discord.SelectOption(
                    label=LANGUAGE_LABELS[code], value=code, default=(code == cfg.language)
                )
                for code in VALID_LANGUAGES
            ],
            custom_id="vex:panel:lang_select",
        )

        # Row 4: Config & Memory (manage_guild)
        self.volumes_btn = _PanelButton(
            self._on_volumes,
            label="Volumes & Sensitivity",
            style=discord.ButtonStyle.secondary,
            custom_id="vex:panel:volumes_btn",
        )
        self.memory_btn = _PanelButton(
            self._on_memory,
            label="Memory",
            style=discord.ButtonStyle.secondary,
            custom_id="vex:panel:memory_btn",
        )

        # Assemble single full-width Container with integrated grouped controls
        top_items: list[Any] = []
        if thumb_url:
            top_items.append(
                discord.ui.Section(
                    discord.ui.TextDisplay(header_text),
                    discord.ui.TextDisplay(music_status_text),
                    accessory=discord.ui.Thumbnail(media=thumb_url),
                )
            )
        else:
            top_items.append(discord.ui.TextDisplay(header_text))
            top_items.append(discord.ui.TextDisplay(music_status_text))

        settings_summary = (
            f"### Settings & Memory\n"
            f"Voice `{cfg.voice}`  •  Lang `{lang_label}`  •  Sens `{cfg.sensitivity}%`\n"
            f"Music `{cfg.music_volume}%`  •  AI `{cfg.ai_volume}%`  •  "
            f"Chime `{cfg.chime_volume}%`  •  TTS `{cfg.tts_volume}%`"
        )

        self.container = discord.ui.Container(
            *top_items,
            discord.ui.Separator(spacing=discord.SeparatorSpacing.small),
            discord.ui.TextDisplay("### Voice & Session"),
            discord.ui.ActionRow(
                self.join_leave_btn,
                self.live_toggle_btn,
                self.listen_toggle_btn,
                self.stay_247_btn,
                self.restart_btn,
            ),
            discord.ui.Separator(spacing=discord.SeparatorSpacing.small),
            discord.ui.TextDisplay("### Music Player"),
            discord.ui.ActionRow(
                self.music_play_btn,
                self.music_pause_btn,
                self.music_skip_btn,
                self.music_skip_all_btn,
                self.music_stop_btn,
            ),
            discord.ui.ActionRow(
                self.music_queue_btn,
                self.music_loop_btn,
                self.music_shuffle_btn,
            ),
            discord.ui.Separator(spacing=discord.SeparatorSpacing.small),
            discord.ui.TextDisplay(settings_summary),
            discord.ui.ActionRow(self.voice_select),
            discord.ui.ActionRow(self.language_select),
            discord.ui.ActionRow(self.volumes_btn, self.memory_btn),
            accent_color=accent,
        )
        self.add_item(self.container)

    async def _require_voice(
        self, interaction: discord.Interaction, *, require_connected: bool = True
    ) -> Optional[discord.VoiceChannel]:
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return None
        if not interaction.user.voice or not interaction.user.voice.channel:
            await interaction.response.send_message("Join a voice channel first.", ephemeral=True)
            return None
        vc = guild.voice_client
        if require_connected:
            if not vc or not vc.is_connected():
                await interaction.response.send_message("VE.X. is not in a voice channel.", ephemeral=True)
                return None
            if interaction.user.voice.channel != vc.channel:
                await interaction.response.send_message(
                    "You must be in the same voice channel as VE.X.", ephemeral=True
                )
                return None
        elif vc and vc.is_connected() and interaction.user.voice.channel != vc.channel:
            await interaction.response.send_message(
                "You must be in the same voice channel as VE.X.", ephemeral=True
            )
            return None
        return interaction.user.voice.channel

    async def _on_join_leave(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if not guild:
            return
        vc = guild.voice_client
        if vc and vc.is_connected():
            ch = await self._require_voice(interaction, require_connected=True)
            if not ch:
                return
            await interaction.response.defer(ephemeral=True)
            music_cog = self.bot.get_cog("MusicCog")
            if music_cog is not None:
                music_cog.get_player(guild.id).clear()
            await self.bot.coordinator.disconnect(guild, clear_last_channel=True)
            await interaction.followup.send("Disconnected from voice.", ephemeral=True)
            return

        ch = await self._require_voice(interaction, require_connected=False)
        if not ch:
            return
        await interaction.response.defer(ephemeral=True)
        new_vc = await self.bot.coordinator.ensure_connected(ch)
        live_cog = self.bot.get_cog("LiveCog")
        if live_cog is not None:
            await live_cog.start_wake_session(guild, new_vc, interaction.channel_id)
        await interaction.followup.send(f"Joined **{ch.name}**.", ephemeral=True)

    async def _on_live_toggle(self, interaction: discord.Interaction) -> None:
        ch = await self._require_voice(interaction, require_connected=True)
        if not ch or not interaction.guild:
            return
        await interaction.response.defer(ephemeral=True)
        live_cog = self.bot.get_cog("LiveCog")
        vc = interaction.guild.voice_client
        if not live_cog or not vc:
            await interaction.followup.send("Live module is not loaded.", ephemeral=True)
            return
        mode = self.bot.coordinator.get_mode(interaction.guild)
        if mode == "live":
            await live_cog.start_wake_session(interaction.guild, vc, interaction.channel_id)
            await interaction.followup.send("Switched to Wake-Word standby.", ephemeral=True)
        else:
            await live_cog.start_live_session(interaction.guild, vc, interaction.channel_id)
            await interaction.followup.send("Started Continuous Live session.", ephemeral=True)

    async def _on_listen_toggle(self, interaction: discord.Interaction) -> None:
        ch = await self._require_voice(interaction, require_connected=True)
        if not ch or not interaction.guild:
            return
        await interaction.response.defer(ephemeral=True)
        if self.bot.coordinator.get_session(interaction.guild.id) is not None:
            await self.bot.coordinator.stop_session(interaction.guild.id)
            await interaction.followup.send("Paused voice listening.", ephemeral=True)
            return
        live_cog = self.bot.get_cog("LiveCog")
        vc = interaction.guild.voice_client
        if live_cog and vc:
            await live_cog.start_wake_session(interaction.guild, vc, interaction.channel_id)
            await interaction.followup.send("Resumed Wake-Word listening.", ephemeral=True)

    async def _on_stay_247(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        if not has_manage_guild(interaction.user):
            await interaction.response.send_message(
                "You need `Manage Server` permission to toggle 24/7 Stay.",
                ephemeral=True,
            )
            return
        current = self.bot.settings.get(interaction.guild.id).stay_247
        updated = self.bot.settings.update(interaction.guild.id, stay_247=not current)
        self.bot.coordinator.notify_state_change(interaction.guild.id)
        status = "enabled (VE.X. will stay in empty voice channels)" if updated.stay_247 else "disabled"
        await interaction.response.send_message(f"24/7 Stay **{status}**.", ephemeral=True)

    async def _on_restart(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        if not has_manage_guild(interaction.user):
            await interaction.response.send_message(
                "You need `Manage Server` permission to restart VE.X.",
                ephemeral=True,
            )
            return
        await interaction.response.send_message("Restarting all VE.X. systems...", ephemeral=True)
        await self.bot.coordinator.send_log(
            interaction.guild, "**VE.X.** Restarting all systems..."
        )
        restart = getattr(self.bot, "request_restart", None)
        if callable(restart):
            await restart()

    async def _on_music_play(self, interaction: discord.Interaction) -> None:
        ch = await self._require_voice(interaction, require_connected=False)
        if not ch:
            return
        await interaction.response.send_modal(PlayTrackModal(self.bot))

    async def _on_music_pause(self, interaction: discord.Interaction) -> None:
        ch = await self._require_voice(interaction, require_connected=True)
        if not ch or not interaction.guild:
            return
        vc = interaction.guild.voice_client
        if vc.is_paused():
            vc.resume()
            self.bot.coordinator.notify_state_change(interaction.guild.id)
            await interaction.response.send_message("Resumed playback.", ephemeral=True)
        elif vc.is_playing():
            vc.pause()
            self.bot.coordinator.notify_state_change(interaction.guild.id)
            await interaction.response.send_message("Paused playback.", ephemeral=True)
        else:
            await interaction.response.send_message("Nothing is currently playing.", ephemeral=True)

    async def _on_music_skip(self, interaction: discord.Interaction) -> None:
        ch = await self._require_voice(interaction, require_connected=True)
        if not ch or not interaction.guild:
            return
        music_cog = self.bot.get_cog("MusicCog")
        if not music_cog:
            await interaction.response.send_message("Music module is not loaded.", ephemeral=True)
            return
        msg = music_cog.voice_skip(interaction.guild, count=1, skip_all=False)
        await interaction.response.send_message(msg, ephemeral=True)

    async def _on_music_skip_all(self, interaction: discord.Interaction) -> None:
        ch = await self._require_voice(interaction, require_connected=True)
        if not ch or not interaction.guild:
            return
        music_cog = self.bot.get_cog("MusicCog")
        if not music_cog:
            await interaction.response.send_message("Music module is not loaded.", ephemeral=True)
            return
        msg = music_cog.voice_skip(interaction.guild, skip_all=True)
        await interaction.response.send_message(msg, ephemeral=True)

    async def _on_music_stop(self, interaction: discord.Interaction) -> None:
        ch = await self._require_voice(interaction, require_connected=True)
        if not ch or not interaction.guild:
            return
        music_cog = self.bot.get_cog("MusicCog")
        if not music_cog:
            await interaction.response.send_message("Music module is not loaded.", ephemeral=True)
            return
        msg = music_cog.voice_stop(interaction.guild)
        await interaction.response.send_message(msg, ephemeral=True)

    async def _on_music_queue(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        music_cog = self.bot.get_cog("MusicCog")
        if not music_cog:
            await interaction.response.send_message("Music module is not loaded.", ephemeral=True)
            return
        player = music_cog.get_player(interaction.guild.id)
        embed, _ = build_queue_embed(player, 1)
        await interaction.response.send_message(embed=embed, view=QueueView(player), ephemeral=True)

    async def _on_music_loop(self, interaction: discord.Interaction) -> None:
        ch = await self._require_voice(interaction, require_connected=True)
        if not ch or not interaction.guild:
            return
        music_cog = self.bot.get_cog("MusicCog")
        if not music_cog:
            await interaction.response.send_message("Music module is not loaded.", ephemeral=True)
            return
        player = music_cog.get_player(interaction.guild.id)
        player.loop_mode = player.loop_mode.next_mode()
        self.bot.coordinator.notify_state_change(interaction.guild.id)
        await interaction.response.send_message(
            f"Loop mode set to **{player.loop_mode.label}**.", ephemeral=True
        )

    async def _on_music_shuffle(self, interaction: discord.Interaction) -> None:
        ch = await self._require_voice(interaction, require_connected=True)
        if not ch or not interaction.guild:
            return
        music_cog = self.bot.get_cog("MusicCog")
        if not music_cog:
            await interaction.response.send_message("Music module is not loaded.", ephemeral=True)
            return
        player = music_cog.get_player(interaction.guild.id)
        if len(player.queue) < 2:
            await interaction.response.send_message(
                "Need at least 2 tracks in the queue to shuffle.", ephemeral=True
            )
            return
        count = player.shuffle()
        self.bot.coordinator.notify_state_change(interaction.guild.id)
        await interaction.response.send_message(f"Shuffled **{count}** tracks.", ephemeral=True)

    async def _on_voice_select(
        self, interaction: discord.Interaction, select: discord.ui.Select
    ) -> None:
        if not interaction.guild:
            return
        if not has_manage_guild(interaction.user):
            await interaction.response.send_message(
                "You need `Manage Server` permission to change VE.X. voice.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        chosen = select.values[0]
        self.bot.settings.update(interaction.guild.id, voice=chosen)
        live_cog = self.bot.get_cog("LiveCog")
        vc = interaction.guild.voice_client
        if live_cog and vc and vc.is_connected():
            await live_cog.restart_active_session(interaction.guild, vc, interaction.channel_id)
        self.bot.coordinator.notify_state_change(interaction.guild.id)
        await interaction.followup.send(f"Voice set to **{chosen}**.", ephemeral=True)

    async def _on_language_select(
        self, interaction: discord.Interaction, select: discord.ui.Select
    ) -> None:
        if not interaction.guild:
            return
        if not has_manage_guild(interaction.user):
            await interaction.response.send_message(
                "You need `Manage Server` permission to change VE.X. language.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        chosen = select.values[0]
        self.bot.settings.update(interaction.guild.id, language=chosen)
        live_cog = self.bot.get_cog("LiveCog")
        vc = interaction.guild.voice_client
        if live_cog and vc and vc.is_connected():
            await live_cog.restart_active_session(interaction.guild, vc, interaction.channel_id)
        self.bot.coordinator.notify_state_change(interaction.guild.id)
        await interaction.followup.send(
            f"Language set to **{LANGUAGE_LABELS.get(chosen, chosen)}**.", ephemeral=True
        )

    async def _on_volumes(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        if not has_manage_guild(interaction.user):
            await interaction.response.send_message(
                "You need `Manage Server` permission to edit volumes & sensitivity.",
                ephemeral=True,
            )
            return
        current = self.bot.settings.get(interaction.guild.id)
        await interaction.response.send_modal(
            VolumesSensitivityModal(self.bot, interaction.guild.id, current)
        )

    async def _on_memory(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        if not has_manage_guild(interaction.user):
            await interaction.response.send_message(
                "You need `Manage Server` permission to manage VE.X. memory.",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(
            MemoryEditorModal(self.bot, interaction.guild.id, load_facts())
        )
