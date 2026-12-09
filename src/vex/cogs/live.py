import logging
import os
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, voice_recv
from google import genai

from vex.live_sessions import LANGUAGE_LABELS, LiveSession, WakeWordSession
from vex.memory import add_fact, clear_facts, load_facts, remove_fact
from vex.settings import SettingsStore
from vex.voice_coordinator import VoiceCoordinator

logger = logging.getLogger("specbot.live")

VOICE_CHOICES = [
    app_commands.Choice(name="Kore", value="Kore"),
    app_commands.Choice(name="Puck", value="Puck"),
    app_commands.Choice(name="Charon", value="Charon"),
    app_commands.Choice(name="Fenrir", value="Fenrir"),
    app_commands.Choice(name="Aoede", value="Aoede"),
]

LANGUAGE_CHOICES = [
    app_commands.Choice(name="Turkish", value="tr"),
    app_commands.Choice(name="English", value="en"),
    app_commands.Choice(name="Auto", value="auto"),
]


class LiveCog(commands.Cog):
    live = app_commands.Group(name="live", description="Voice assistant controls for VE.X. (Gemini Live).")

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
        self._client: Optional[genai.Client] = None

    def _get_client(self) -> Optional[genai.Client]:
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not api_key or api_key == "your_gemini_api_key_here":
            return None
        if self._client is None:
            self._client = genai.Client(api_key=api_key)
        return self._client

    async def start_wake_session(
        self,
        guild: discord.Guild,
        vc: voice_recv.VoiceRecvClient,
        text_channel_id: Optional[int],
    ) -> Optional[WakeWordSession]:
        client = self._get_client()
        if not client:
            return None
        await self.coordinator.stop_session(guild.id)
        cfg = self.settings.get(guild.id)
        session = WakeWordSession(
            bot=self.bot,
            guild=guild,
            vc=vc,
            coordinator=self.coordinator,
            client=client,
            voice_name=cfg.voice,
            language=cfg.language,
            text_channel_id=text_channel_id,
            sensitivity=float(cfg.sensitivity),
            on_exit=lambda: self.coordinator.clear_session_if_current(guild.id, session),
        )
        self.coordinator.set_session(guild.id, session)
        session.start()
        return session

    async def start_live_session(
        self,
        guild: discord.Guild,
        vc: voice_recv.VoiceRecvClient,
        text_channel_id: Optional[int],
    ) -> Optional[LiveSession]:
        client = self._get_client()
        if not client:
            return None
        await self.coordinator.stop_session(guild.id)
        cfg = self.settings.get(guild.id)
        session = LiveSession(
            bot=self.bot,
            guild=guild,
            vc=vc,
            coordinator=self.coordinator,
            client=client,
            voice_name=cfg.voice,
            language=cfg.language,
            text_channel_id=text_channel_id,
            on_exit=lambda: self.coordinator.clear_session_if_current(guild.id, session),
        )
        self.coordinator.set_session(guild.id, session)
        session.start()
        return session

    async def restart_active_session(
        self,
        guild: discord.Guild,
        vc: voice_recv.VoiceRecvClient,
        text_channel_id: Optional[int],
    ) -> None:
        current = self.coordinator.get_session(guild.id)
        if isinstance(current, LiveSession):
            await self.start_live_session(guild, vc, text_channel_id)
        elif isinstance(current, WakeWordSession):
            await self.start_wake_session(guild, vc, text_channel_id)

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if self.bot.user and member.id == self.bot.user.id and before.channel and not after.channel:
            await self.coordinator.stop_session(member.guild.id)
            self.coordinator.notify_state_change(member.guild.id)

    @app_commands.command(
        name="join",
        description="Summon VE.X. to your voice channel in 'Vex' wake-word standby.",
    )
    @app_commands.describe(
        voice="Optional VE.X. voice (defaults to guild setting)",
        language="Optional response language (defaults to guild setting)",
        sensitivity="Optional wake-word sensitivity 0-100 (defaults to guild setting)",
    )
    @app_commands.choices(voice=VOICE_CHOICES, language=LANGUAGE_CHOICES)
    async def join(
        self,
        interaction: discord.Interaction,
        voice: Optional[app_commands.Choice[str]] = None,
        language: Optional[app_commands.Choice[str]] = None,
        sensitivity: Optional[app_commands.Range[int, 0, 100]] = None,
    ) -> None:
        if not self._get_client():
            await interaction.response.send_message(
                "Missing `GEMINI_API_KEY` in `.env`.", ephemeral=True
            )
            return
        if (
            not interaction.guild
            or not isinstance(interaction.user, discord.Member)
            or not interaction.user.voice
            or not interaction.user.voice.channel
        ):
            await interaction.response.send_message("Join a voice channel first.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        changes = {}
        if voice is not None:
            changes["voice"] = voice.value
        if language is not None:
            changes["language"] = language.value
        if sensitivity is not None:
            changes["sensitivity"] = sensitivity
        if changes:
            self.settings.update(interaction.guild.id, **changes)

        vc = await self.coordinator.ensure_connected(interaction.user.voice.channel)
        await self.start_wake_session(interaction.guild, vc, interaction.channel_id)
        cfg = self.settings.get(interaction.guild.id)
        lang_label = LANGUAGE_LABELS.get(cfg.language, cfg.language)
        await interaction.followup.send(
            f"**VE.X.** joined **{vc.channel.name}** in wake-word standby "
            f"(Voice: **{cfg.voice}** • Language: **{lang_label}** • Sensitivity: **{cfg.sensitivity}%**).",
            ephemeral=True,
        )

    @live.command(name="start", description="Start continuous VE.X. live conversation (no wake-word needed).")
    @app_commands.describe(
        voice="Optional VE.X. voice (defaults to guild setting)",
        language="Optional response language (defaults to guild setting)",
    )
    @app_commands.choices(voice=VOICE_CHOICES, language=LANGUAGE_CHOICES)
    async def live_start(
        self,
        interaction: discord.Interaction,
        voice: Optional[app_commands.Choice[str]] = None,
        language: Optional[app_commands.Choice[str]] = None,
    ) -> None:
        if not self._get_client():
            await interaction.response.send_message(
                "Missing `GEMINI_API_KEY` in `.env`.", ephemeral=True
            )
            return
        if (
            not interaction.guild
            or not isinstance(interaction.user, discord.Member)
            or not interaction.user.voice
            or not interaction.user.voice.channel
        ):
            await interaction.response.send_message("Join a voice channel first.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        changes = {}
        if voice is not None:
            changes["voice"] = voice.value
        if language is not None:
            changes["language"] = language.value
        if changes:
            self.settings.update(interaction.guild.id, **changes)

        vc = await self.coordinator.ensure_connected(interaction.user.voice.channel)
        await self.start_live_session(interaction.guild, vc, interaction.channel_id)

        cfg = self.settings.get(interaction.guild.id)
        lang_label = LANGUAGE_LABELS.get(cfg.language, cfg.language)
        await interaction.followup.send(
            f"**VE.X.** continuous live mode started in **{vc.channel.name}** "
            f"(Voice: **{cfg.voice}** • Language: **{lang_label}**). Use `/live stop` to end.",
            ephemeral=True,
        )

    @live.command(name="stop", description="Stop VE.X. listening (wake-word standby or continuous live).")
    async def live_stop(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        stopped = await self.coordinator.stop_session(interaction.guild.id)
        if not stopped:
            await interaction.response.send_message("VE.X. is not currently listening.", ephemeral=True)
            return
        await interaction.response.send_message("Stopped VE.X. voice listening.", ephemeral=True)

    @app_commands.command(name="memory", description="View, add, remove, or clear VE.X.'s saved facts.")
    @app_commands.describe(
        action="Action to perform (default: Show, or Add if text is provided)",
        text="Fact to add (for Add) or keyword to forget (for Remove)",
    )
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Show", value="show"),
            app_commands.Choice(name="Add", value="add"),
            app_commands.Choice(name="Remove", value="remove"),
            app_commands.Choice(name="Clear All", value="clear"),
        ]
    )
    async def memory_cmd(
        self,
        interaction: discord.Interaction,
        action: Optional[app_commands.Choice[str]] = None,
        text: Optional[str] = None,
    ) -> None:
        mode = action.value if action else ("add" if text else "show")

        if mode == "add":
            if not text or not text.strip():
                await interaction.response.send_message(
                    "Provide `text` to add to memory.", ephemeral=True
                )
                return
            await interaction.response.send_message(add_fact(text), ephemeral=True)
            return

        if mode == "remove":
            if not text or not text.strip():
                await interaction.response.send_message(
                    "Provide a keyword in `text` to remove.", ephemeral=True
                )
                return
            await interaction.response.send_message(remove_fact(text), ephemeral=True)
            return

        if mode == "clear":
            count = clear_facts()
            await interaction.response.send_message(
                f"Cleared **{count}** saved fact(s).", ephemeral=True
            )
            return

        facts = load_facts()
        if not facts:
            await interaction.response.send_message("VE.X. has no saved facts yet.", ephemeral=True)
            return
        lines = "\n".join(f"- {f}" for f in facts)
        await interaction.response.send_message(
            f"**VE.X. Saved Memory ({len(facts)}):**\n{lines}", ephemeral=True
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(LiveCog(bot))
