import logging
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from vex.memory import load_facts
from vex.panel import VexPanelView, build_panel_embed, has_manage_guild
from vex.settings import SettingsStore
from vex.voice_coordinator import VoiceCoordinator

logger = logging.getLogger("specbot.panel")


class PanelCog(commands.Cog):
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
        self.coordinator.set_panel_refresh_callback(self.refresh_panel)

    def cog_unload(self) -> None:
        self.coordinator.set_panel_refresh_callback(None)

    def _build_guild_panel(self, guild: discord.Guild) -> tuple[discord.Embed, VexPanelView]:
        cfg = self.settings.get(guild.id)
        mode = self.coordinator.get_mode(guild)
        music_cog = self.bot.get_cog("MusicCog")
        current_title = None
        queue_len = 0
        loop_label = "Off"
        if music_cog is not None:
            player = music_cog.get_player(guild.id)
            current_title = player.current.title if player.current else None
            queue_len = len(player.queue)
            loop_label = player.loop_mode.label

        vc = guild.voice_client
        is_paused = bool(vc and vc.is_paused())
        embed = build_panel_embed(
            guild,
            cfg,
            mode,
            current_track_title=current_title,
            queue_length=queue_len,
            loop_label=loop_label,
            is_paused=is_paused,
            memory_count=len(load_facts()),
        )
        view = VexPanelView(self.bot, guild=guild)
        return embed, view

    async def refresh_panel(self, guild_id: int) -> None:
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return
        cfg = self.settings.get(guild_id)
        if not cfg.panel_channel_id or not cfg.panel_message_id:
            return
        channel = guild.get_channel(cfg.panel_channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        try:
            msg = await channel.fetch_message(cfg.panel_message_id)
            embed, view = self._build_guild_panel(guild)
            await msg.edit(embed=embed, view=view)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
            logger.debug("Skipping panel refresh in guild %s: %s", guild_id, exc)

    @app_commands.command(
        name="setup-panel",
        description="Designate this text channel as VE.X.'s dedicated single-message control room.",
    )
    async def setup_panel(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not isinstance(interaction.channel, discord.TextChannel):
            await interaction.response.send_message(
                "Run `/setup-panel` inside a server text channel.", ephemeral=True
            )
            return
        if not has_manage_guild(interaction.user):
            await interaction.response.send_message(
                "You need `Manage Server` permission to set up the control panel.",
                ephemeral=True,
            )
            return

        bot_perms = interaction.channel.permissions_for(interaction.guild.me)
        if not (bot_perms.send_messages and bot_perms.manage_messages):
            await interaction.response.send_message(
                "I need `Send Messages` and `Manage Messages` permissions in this channel.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        try:
            await interaction.channel.purge(limit=50)
        except discord.HTTPException:
            pass

        embed, view = self._build_guild_panel(interaction.guild)
        panel_msg = await interaction.channel.send(embed=embed, view=view)
        self.settings.update(
            interaction.guild.id,
            panel_channel_id=interaction.channel.id,
            panel_message_id=panel_msg.id,
        )
        await interaction.followup.send(
            f"VE.X. control panel is now active in {interaction.channel.mention}. "
            "All extra messages posted here will be automatically deleted.",
            ephemeral=True,
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if not message.guild or message.is_system():
            return
        cfg = self.settings.get(message.guild.id)
        if not cfg.panel_channel_id or message.channel.id != cfg.panel_channel_id:
            return
        if cfg.panel_message_id and message.id == cfg.panel_message_id:
            return
        try:
            await message.delete()
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            pass


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PanelCog(bot))
