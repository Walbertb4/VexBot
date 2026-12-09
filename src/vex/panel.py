import logging
from typing import Any, Optional

import discord
from discord.ext import commands

from vex.cogs.music import QueueView, build_queue_embed
from vex.live_sessions import LANGUAGE_LABELS
from vex.memory import add_fact, clear_facts, load_facts, remove_fact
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


def build_panel_embed(
    guild: discord.Guild,
    settings: GuildSettings,
    mode: str,
    *,
    current_track_title: Optional[str] = None,
    queue_length: int = 0,
    loop_label: str = "Off",
    is_paused: bool = False,
    memory_count: int = 0,
) -> discord.Embed:
    vc = getattr(guild, "voice_client", None)
    connected = bool(vc and vc.is_connected())
    channel_name = vc.channel.name if connected and vc and vc.channel else "Disconnected"
    mode_label, color = MODE_META.get(mode, (mode, discord.Color.blurple()))
    lang_label = LANGUAGE_LABELS.get(settings.language, settings.language)

    if current_track_title:
        status = " (Paused)" if is_paused else ""
        now_playing = f"{current_track_title}{status}"
    else:
        now_playing = "Nothing playing"

    embed = discord.Embed(title="VE.X. Control Panel", color=color)
    embed.add_field(name="Voice Channel", value=channel_name, inline=True)
    embed.add_field(name="Mode", value=mode_label, inline=True)
    embed.add_field(name="Memory", value=f"{memory_count} fact(s)", inline=True)

    embed.add_field(name="Now Playing", value=now_playing[:256], inline=False)
    embed.add_field(name="Queue", value=f"{queue_length} track(s)", inline=True)
    embed.add_field(name="Loop", value=loop_label, inline=True)
    embed.add_field(
        name="Voice / Language",
        value=f"{settings.voice} • {lang_label} • Sens {settings.sensitivity}%",
        inline=True,
    )
    embed.add_field(
        name="Volumes",
        value=(
            f"Music `{settings.music_volume}%` • AI `{settings.ai_volume}%` • "
            f"Chime `{settings.chime_volume}%` • TTS `{settings.tts_volume}%`"
        ),
        inline=False,
    )
    embed.set_footer(text='Say "Vex" in wake-word standby, or use the controls below.')
    return embed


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
            # Restart wake session only if wake sensitivity actually changed.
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


class AddMemoryModal(discord.ui.Modal, title="Add VE.X. Memory"):
    fact_input = discord.ui.TextInput(
        label="Fact or preference to remember",
        placeholder="e.g. Call the user Bombo",
        style=discord.TextStyle.short,
        max_length=200,
    )

    def __init__(self, bot: commands.Bot, guild_id: int) -> None:
        super().__init__()
        self.bot = bot
        self.guild_id = guild_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not has_manage_guild(interaction.user):
            await interaction.response.send_message(
                "You need `Manage Server` permission to edit VE.X. memory.",
                ephemeral=True,
            )
            return
        msg = add_fact(self.fact_input.value)
        self.bot.coordinator.notify_state_change(self.guild_id)
        await interaction.response.send_message(msg, ephemeral=True)


class RemoveMemoryModal(discord.ui.Modal, title="Remove VE.X. Memory"):
    keyword_input = discord.ui.TextInput(
        label="Keyword to forget",
        placeholder="e.g. Bombo",
        max_length=100,
    )

    def __init__(self, bot: commands.Bot, guild_id: int) -> None:
        super().__init__()
        self.bot = bot
        self.guild_id = guild_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not has_manage_guild(interaction.user):
            await interaction.response.send_message(
                "You need `Manage Server` permission to edit VE.X. memory.",
                ephemeral=True,
            )
            return
        msg = remove_fact(self.keyword_input.value)
        self.bot.coordinator.notify_state_change(self.guild_id)
        await interaction.response.send_message(msg, ephemeral=True)


class MemoryManagerView(discord.ui.View):
    def __init__(self, bot: commands.Bot, guild_id: int) -> None:
        super().__init__(timeout=180)
        self.bot = bot
        self.guild_id = guild_id

    @discord.ui.button(label="Add Fact", style=discord.ButtonStyle.primary)
    async def add_btn(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not has_manage_guild(interaction.user):
            await interaction.response.send_message(
                "You need `Manage Server` permission.", ephemeral=True
            )
            return
        await interaction.response.send_modal(AddMemoryModal(self.bot, self.guild_id))

    @discord.ui.button(label="Remove Fact", style=discord.ButtonStyle.secondary)
    async def remove_btn(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not has_manage_guild(interaction.user):
            await interaction.response.send_message(
                "You need `Manage Server` permission.", ephemeral=True
            )
            return
        await interaction.response.send_modal(RemoveMemoryModal(self.bot, self.guild_id))

    @discord.ui.button(label="Clear All", style=discord.ButtonStyle.danger)
    async def clear_btn(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not has_manage_guild(interaction.user):
            await interaction.response.send_message(
                "You need `Manage Server` permission.", ephemeral=True
            )
            return
        count = clear_facts()
        self.bot.coordinator.notify_state_change(self.guild_id)
        await interaction.response.send_message(f"Cleared **{count}** saved fact(s).", ephemeral=True)


class VexPanelView(discord.ui.View):
    """Persistent 5-row VE.X. control panel registered via bot.add_view()."""

    def __init__(self, bot: commands.Bot, guild: Optional[discord.Guild] = None) -> None:
        super().__init__(timeout=None)
        self.bot = bot
        if guild is not None:
            self.sync_for_guild(guild)

    def sync_for_guild(self, guild: discord.Guild) -> None:
        vc = getattr(guild, "voice_client", None)
        connected = bool(vc and vc.is_connected())
        mode = self.bot.coordinator.get_mode(guild)
        cfg = self.bot.settings.get(guild.id)

        if connected:
            self.join_leave_btn.label = "Leave"
            self.join_leave_btn.style = discord.ButtonStyle.danger
        else:
            self.join_leave_btn.label = "Join"
            self.join_leave_btn.style = discord.ButtonStyle.success

        if mode == "live":
            self.live_toggle_btn.label = "Live Session: On"
            self.live_toggle_btn.style = discord.ButtonStyle.success
        else:
            self.live_toggle_btn.label = "Live Session: Off"
            self.live_toggle_btn.style = discord.ButtonStyle.secondary

        if mode in ("wake", "live"):
            self.listen_toggle_btn.label = "Pause Listening"
            self.listen_toggle_btn.style = discord.ButtonStyle.secondary
        else:
            self.listen_toggle_btn.label = "Resume Wake-Word"
            self.listen_toggle_btn.style = discord.ButtonStyle.primary

        self.live_toggle_btn.disabled = not connected
        self.listen_toggle_btn.disabled = not connected
        self.music_pause_btn.disabled = not connected
        self.music_skip_btn.disabled = not connected
        self.music_skip_all_btn.disabled = not connected
        self.music_stop_btn.disabled = not connected

        for opt in self.voice_select.options:
            opt.default = opt.value == cfg.voice
        for opt in self.language_select.options:
            opt.default = opt.value == cfg.language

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

    # Row 0: Session Controls
    @discord.ui.button(
        label="Join", style=discord.ButtonStyle.success, custom_id="vex:panel:join_leave", row=0
    )
    async def join_leave_btn(
        self, interaction: discord.Interaction, _: discord.ui.Button
    ) -> None:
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
            await self.bot.coordinator.disconnect(guild)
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

    @discord.ui.button(
        label="Live Session: Off",
        style=discord.ButtonStyle.secondary,
        custom_id="vex:panel:live_toggle",
        row=0,
    )
    async def live_toggle_btn(
        self, interaction: discord.Interaction, _: discord.ui.Button
    ) -> None:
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

    @discord.ui.button(
        label="Pause Listening",
        style=discord.ButtonStyle.secondary,
        custom_id="vex:panel:listen_toggle",
        row=0,
    )
    async def listen_toggle_btn(
        self, interaction: discord.Interaction, _: discord.ui.Button
    ) -> None:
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

    # Row 1: Music Controls
    @discord.ui.button(
        label="Pause / Resume",
        style=discord.ButtonStyle.primary,
        custom_id="vex:panel:music_pause",
        row=1,
    )
    async def music_pause_btn(
        self, interaction: discord.Interaction, _: discord.ui.Button
    ) -> None:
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

    @discord.ui.button(
        label="Skip",
        style=discord.ButtonStyle.secondary,
        custom_id="vex:panel:music_skip",
        row=1,
    )
    async def music_skip_btn(
        self, interaction: discord.Interaction, _: discord.ui.Button
    ) -> None:
        ch = await self._require_voice(interaction, require_connected=True)
        if not ch or not interaction.guild:
            return
        music_cog = self.bot.get_cog("MusicCog")
        if not music_cog:
            await interaction.response.send_message("Music module is not loaded.", ephemeral=True)
            return
        msg = music_cog.voice_skip(interaction.guild, count=1, skip_all=False)
        await interaction.response.send_message(msg, ephemeral=True)

    @discord.ui.button(
        label="Skip All",
        style=discord.ButtonStyle.secondary,
        custom_id="vex:panel:music_skip_all",
        row=1,
    )
    async def music_skip_all_btn(
        self, interaction: discord.Interaction, _: discord.ui.Button
    ) -> None:
        ch = await self._require_voice(interaction, require_connected=True)
        if not ch or not interaction.guild:
            return
        music_cog = self.bot.get_cog("MusicCog")
        if not music_cog:
            await interaction.response.send_message("Music module is not loaded.", ephemeral=True)
            return
        msg = music_cog.voice_skip(interaction.guild, skip_all=True)
        await interaction.response.send_message(msg, ephemeral=True)

    @discord.ui.button(
        label="Stop Music",
        style=discord.ButtonStyle.danger,
        custom_id="vex:panel:music_stop",
        row=1,
    )
    async def music_stop_btn(
        self, interaction: discord.Interaction, _: discord.ui.Button
    ) -> None:
        ch = await self._require_voice(interaction, require_connected=True)
        if not ch or not interaction.guild:
            return
        music_cog = self.bot.get_cog("MusicCog")
        if not music_cog:
            await interaction.response.send_message("Music module is not loaded.", ephemeral=True)
            return
        msg = music_cog.voice_stop(interaction.guild)
        await interaction.response.send_message(msg, ephemeral=True)

    @discord.ui.button(
        label="Queue",
        style=discord.ButtonStyle.secondary,
        custom_id="vex:panel:music_queue",
        row=1,
    )
    async def music_queue_btn(
        self, interaction: discord.Interaction, _: discord.ui.Button
    ) -> None:
        if not interaction.guild:
            return
        music_cog = self.bot.get_cog("MusicCog")
        if not music_cog:
            await interaction.response.send_message("Music module is not loaded.", ephemeral=True)
            return
        player = music_cog.get_player(interaction.guild.id)
        embed, _ = build_queue_embed(player, 1)
        await interaction.response.send_message(embed=embed, view=QueueView(player), ephemeral=True)

    # Row 2: Voice Select (manage_guild only)
    @discord.ui.select(
        placeholder="Select VE.X. Voice",
        options=[discord.SelectOption(label=v, value=v) for v in VALID_VOICES],
        custom_id="vex:panel:voice_select",
        row=2,
    )
    async def voice_select(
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

    # Row 3: Language Select (manage_guild only)
    @discord.ui.select(
        placeholder="Select Response Language",
        options=[
            discord.SelectOption(label=LANGUAGE_LABELS[code], value=code)
            for code in VALID_LANGUAGES
        ],
        custom_id="vex:panel:lang_select",
        row=3,
    )
    async def language_select(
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

    # Row 4: Config & Memory (manage_guild only)
    @discord.ui.button(
        label="Volumes & Sensitivity",
        style=discord.ButtonStyle.secondary,
        custom_id="vex:panel:volumes_btn",
        row=4,
    )
    async def volumes_btn(
        self, interaction: discord.Interaction, _: discord.ui.Button
    ) -> None:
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

    @discord.ui.button(
        label="Memory",
        style=discord.ButtonStyle.secondary,
        custom_id="vex:panel:memory_btn",
        row=4,
    )
    async def memory_btn(
        self, interaction: discord.Interaction, _: discord.ui.Button
    ) -> None:
        if not interaction.guild:
            return
        if not has_manage_guild(interaction.user):
            await interaction.response.send_message(
                "You need `Manage Server` permission to manage VE.X. memory.",
                ephemeral=True,
            )
            return
        facts = load_facts()
        body = "\n".join(f"- {f}" for f in facts) if facts else "*No saved facts yet.*"
        embed = discord.Embed(
            title=f"VE.X. Memory ({len(facts)})",
            description=body[:3900],
            color=discord.Color.blurple(),
        )
        await interaction.response.send_message(
            embed=embed, view=MemoryManagerView(self.bot, interaction.guild.id), ephemeral=True
        )
