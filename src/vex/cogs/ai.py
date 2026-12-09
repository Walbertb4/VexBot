import asyncio
import logging
import os
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands
from google import genai
from google.genai import types

from vex.audio import StreamingPCMAudioSource
from vex.live_sessions import LANGUAGE_RULES, LIVE_MODEL
from vex.memory import format_memory_prompt
from vex.settings import SettingsStore
from vex.voice_coordinator import VoiceCoordinator

logger = logging.getLogger("specbot.ai")

TEXT_MODEL = "gemini-4-hydrogen"
MAX_PROMPT_LENGTH = 1000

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


class AICog(commands.Cog):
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

    def _is_panel_channel(self, guild_id: int, channel_id: Optional[int]) -> bool:
        return bool(channel_id and self.settings.get(guild_id).panel_channel_id == channel_id)

    @app_commands.command(name="ask", description="Ask VE.X. a question in text chat.")
    @app_commands.describe(question="Your question or prompt for VE.X.")
    async def ask(self, interaction: discord.Interaction, question: str) -> None:
        cleaned = question.strip()
        if not cleaned or len(cleaned) > MAX_PROMPT_LENGTH:
            await interaction.response.send_message(
                f"Provide a prompt between 1 and {MAX_PROMPT_LENGTH} characters.",
                ephemeral=True,
            )
            return

        client = self._get_client()
        if not client:
            await interaction.response.send_message(
                "Missing `GEMINI_API_KEY` in `.env`.", ephemeral=True
            )
            return

        ephemeral = bool(
            interaction.guild and self._is_panel_channel(interaction.guild.id, interaction.channel_id)
        )
        await interaction.response.defer(ephemeral=ephemeral)
        try:
            result = await asyncio.to_thread(
                client.interactions.create,
                model=TEXT_MODEL,
                system_instruction=(
                    "Your name is VE.X. (pronounced 'Vex'). You are a concise, helpful assistant "
                    "in a personal Discord server. Reply in the same language as the user."
                    f"{format_memory_prompt()}"
                ),
                input=cleaned,
            )
            answer = (result.output_text or "No response generated.").strip()
        except Exception as exc:
            logger.exception("Gemini /ask failed")
            await interaction.followup.send(f"Gemini request failed: {exc}", ephemeral=ephemeral)
            return

        if len(answer) > 3900:
            answer = answer[:3897] + "..."

        embed = discord.Embed(
            title=cleaned[:256],
            description=answer,
            color=discord.Color.blurple(),
        )
        embed.set_footer(text=f"Model: {TEXT_MODEL}")
        await interaction.followup.send(embed=embed, ephemeral=ephemeral)

    @app_commands.command(
        name="askvoice",
        description="Ask VE.X. and stream its spoken answer directly into your voice channel.",
    )
    @app_commands.describe(
        question="Your question for VE.X.",
        voice="Optional Gemini Live voice (defaults to guild voice)",
        language="Optional response language (defaults to guild language)",
    )
    @app_commands.choices(voice=VOICE_CHOICES, language=LANGUAGE_CHOICES)
    async def askvoice(
        self,
        interaction: discord.Interaction,
        question: str,
        voice: Optional[app_commands.Choice[str]] = None,
        language: Optional[app_commands.Choice[str]] = None,
    ) -> None:
        cleaned = question.strip()
        if not cleaned or len(cleaned) > MAX_PROMPT_LENGTH:
            await interaction.response.send_message(
                f"Provide a prompt between 1 and {MAX_PROMPT_LENGTH} characters.",
                ephemeral=True,
            )
            return

        client = self._get_client()
        if not client:
            await interaction.response.send_message(
                "Missing `GEMINI_API_KEY` in `.env`.", ephemeral=True
            )
            return

        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not interaction.user.voice or not interaction.user.voice.channel:
            await interaction.response.send_message("Join a voice channel first.", ephemeral=True)
            return

        vc = interaction.guild.voice_client
        if vc and vc.is_paused():
            await interaction.response.send_message(
                "Music is paused. Resume or stop it before using /askvoice.",
                ephemeral=True,
            )
            return

        ephemeral = self._is_panel_channel(interaction.guild.id, interaction.channel_id)
        await interaction.response.defer(ephemeral=ephemeral)

        try:
            await self.coordinator.ensure_connected(
                interaction.user.voice.channel, allow_move_while_playing=False
            )
        except RuntimeError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return

        guild_settings = self.settings.get(interaction.guild.id)
        chosen_voice = voice.value if voice else guild_settings.voice
        chosen_lang = language.value if language else guild_settings.language
        lang_rule = LANGUAGE_RULES.get(chosen_lang, LANGUAGE_RULES["tr"])

        config = types.LiveConnectConfig(
            http_options=types.HttpOptions(api_version="v1beta"),
            response_modalities=[types.Modality.AUDIO],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=chosen_voice)
                )
            ),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            system_instruction=types.Content(
                parts=[
                    types.Part(
                        text=(
                            "Your name is VE.X. (pronounced 'Vex'). You are a friendly, concise voice "
                            f"assistant in a Discord voice channel. {lang_rule} Reply naturally in 2 to 4 sentences."
                            f"{format_memory_prompt()}"
                        )
                    )
                ]
            ),
        )

        transcript_parts: list[str] = []
        try:
            async with self.coordinator.ai_speech_turn(interaction.guild.id, source="askvoice"):
                stream_source = StreamingPCMAudioSource()
                attached = False
                try:
                    async with client.aio.live.connect(model=LIVE_MODEL, config=config) as session:
                        await session.send_realtime_input(text=cleaned)
                        async for response in session.receive():
                            content = response.server_content
                            if not content:
                                continue

                            if content.model_turn:
                                for part in content.model_turn.parts:
                                    if part.inline_data and part.inline_data.data:
                                        if not attached:
                                            self.coordinator.play_overlay(
                                                interaction.guild, stream_source, channel="ai"
                                            )
                                            attached = True
                                        stream_source.feed_pcm_24k_mono(part.inline_data.data)

                            if content.output_transcription and content.output_transcription.text:
                                transcript_parts.append(content.output_transcription.text)

                            if content.turn_complete:
                                break
                finally:
                    stream_source.finish()
        except Exception as exc:
            logger.exception("Gemini Live /askvoice failed")
            await interaction.followup.send(f"Gemini Live request failed: {exc}", ephemeral=ephemeral)
            return

        transcript = "".join(transcript_parts).strip() or "Spoken response sent to voice channel."
        if len(transcript) > 3900:
            transcript = transcript[:3897] + "..."

        embed = discord.Embed(
            title=cleaned[:256],
            description=transcript,
            color=discord.Color.blurple(),
        )
        embed.set_footer(text=f"Model: {LIVE_MODEL} • Voice: {chosen_voice}")
        await interaction.followup.send(embed=embed, ephemeral=ephemeral)
        if guild_settings.log_channel_id and interaction.channel_id != guild_settings.log_channel_id:
            await self.coordinator.send_log(interaction.guild, embed=embed)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AICog(bot))
