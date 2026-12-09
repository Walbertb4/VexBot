import logging
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from vex.panel import VexPanelView, has_manage_guild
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
        self._setting_up: set[int] = set()
        self.coordinator.set_panel_refresh_callback(self.refresh_panel)

    def cog_unload(self) -> None:
        self.coordinator.set_panel_refresh_callback(None)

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
            view = VexPanelView(self.bot, guild=guild)
            await msg.edit(view=view)
        except discord.NotFound:
            # Recreate panel automatically if its message was deleted while offline.
            self._setting_up.add(guild_id)
            try:
                view = VexPanelView(self.bot, guild=guild)
                new_msg = await channel.send(view=view)
                self.settings.update(guild_id, panel_message_id=new_msg.id)
            except (discord.Forbidden, discord.HTTPException) as exc:
                logger.debug("Could not recreate missing panel in guild %s: %s", guild_id, exc)
            finally:
                self._setting_up.discard(guild_id)
        except (discord.Forbidden, discord.HTTPException) as exc:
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
        self._setting_up.add(interaction.guild.id)
        try:
            try:
                await interaction.channel.purge(limit=50)
            except discord.HTTPException:
                pass

            view = VexPanelView(self.bot, guild=interaction.guild)
            panel_msg = await interaction.channel.send(view=view)
            self.settings.update(
                interaction.guild.id,
                panel_channel_id=interaction.channel.id,
                panel_message_id=panel_msg.id,
            )
        finally:
            self._setting_up.discard(interaction.guild.id)

        await interaction.followup.send(
            f"VE.X. control panel is now active in {interaction.channel.mention}. "
            "All extra messages posted here will be automatically deleted.",
            ephemeral=True,
        )

    @app_commands.command(
        name="setup-log",
        description="Designate this text channel as VE.X.'s public activity & chat log channel.",
    )
    async def setup_log(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not isinstance(interaction.channel, discord.TextChannel):
            await interaction.response.send_message(
                "Run `/setup-log` inside a server text channel.", ephemeral=True
            )
            return
        if not has_manage_guild(interaction.user):
            await interaction.response.send_message(
                "You need `Manage Server` permission to set up the log channel.",
                ephemeral=True,
            )
            return

        cfg = self.settings.get(interaction.guild.id)
        if cfg.panel_channel_id == interaction.channel.id:
            await interaction.response.send_message(
                "Choose a different channel than the control panel channel for `/setup-log`.",
                ephemeral=True,
            )
            return

        bot_perms = interaction.channel.permissions_for(interaction.guild.me)
        if not bot_perms.send_messages:
            await interaction.response.send_message(
                "I need `Send Messages` permission in this channel.", ephemeral=True
            )
            return

        self.settings.update(interaction.guild.id, log_channel_id=interaction.channel.id)
        await interaction.response.send_message(
            f"VE.X. public activity logs (music, voice actions, `/askvoice` transcripts) will now post in {interaction.channel.mention}.",
            ephemeral=True,
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if not message.guild or message.is_system():
            return
        if (
            message.guild.id in self._setting_up
            and self.bot.user
            and message.author.id == self.bot.user.id
        ):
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
