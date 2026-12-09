import logging
import os
import shutil
import tempfile
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands
import edge_tts

from vex.audio import TempFileFFmpegPCMAudio
from vex.settings import SettingsStore
from vex.voice_coordinator import VoiceCoordinator

logger = logging.getLogger("specbot.tts")

DEFAULT_VOICE = "tr-TR-AhmetNeural"
MAX_TTS_LENGTH = 500


async def synthesize_to_tempfile(text: str, voice: str) -> str:
    fd, path = tempfile.mkstemp(prefix="specbot_tts_", suffix=".mp3")
    os.close(fd)
    try:
        communicate = edge_tts.Communicate(text, voice)
        await communicate.save(path)
    except Exception:
        try:
            os.remove(path)
        except OSError:
            pass
        raise
    return path


class TTSCog(commands.Cog):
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

    @app_commands.command(name="read", description="Read text aloud in your voice channel (immediate overlay).")
    @app_commands.describe(
        text="Text for the bot to speak (max 500 characters)",
        voice="Voice to use (default: Turkish Male)",
        volume="Optional speech volume percentage (0-1000, defaults to guild TTS volume)",
    )
    @app_commands.choices(
        voice=[
            app_commands.Choice(name="Turkish (Male)", value="tr-TR-AhmetNeural"),
            app_commands.Choice(name="Turkish (Female)", value="tr-TR-EmelNeural"),
            app_commands.Choice(name="English (Male)", value="en-US-GuyNeural"),
            app_commands.Choice(name="English (Female)", value="en-US-AriaNeural"),
        ]
    )
    async def read(
        self,
        interaction: discord.Interaction,
        text: str,
        voice: Optional[app_commands.Choice[str]] = None,
        volume: Optional[app_commands.Range[int, 0, 1000]] = None,
    ) -> None:
        cleaned = text.strip()
        if not cleaned:
            await interaction.response.send_message("Provide some text to read.", ephemeral=True)
            return
        if len(cleaned) > MAX_TTS_LENGTH:
            await interaction.response.send_message(
                f"Text is too long (max {MAX_TTS_LENGTH} characters).", ephemeral=True
            )
            return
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

        vc = interaction.guild.voice_client
        if vc and vc.is_paused():
            await interaction.response.send_message(
                "Music is paused. Resume or stop it before using /read.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)

        chosen_voice = voice.value if voice else DEFAULT_VOICE
        effective_vol = (
            volume if volume is not None else self.settings.get(interaction.guild.id).tts_volume
        )

        try:
            audio_path = await synthesize_to_tempfile(cleaned, chosen_voice)
        except Exception as exc:
            logger.exception("TTS synthesis failed")
            await interaction.followup.send(f"Failed to generate speech: {exc}", ephemeral=True)
            return

        tts_source = TempFileFFmpegPCMAudio(audio_path)
        try:
            await self.coordinator.ensure_connected(
                interaction.user.voice.channel, allow_move_while_playing=False
            )
            # /read intentionally bypasses the AI FIFO queue and mixes immediately as an overlay.
            self.coordinator.play_overlay(
                interaction.guild,
                tts_source,
                channel="tts",
                volume=effective_vol / 100.0 if volume is not None else None,
            )
        except RuntimeError as exc:
            tts_source.cleanup()
            await interaction.followup.send(str(exc), ephemeral=True)
            return

        await interaction.followup.send(f"Reading ({effective_vol}%): `{cleaned}`", ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(TTSCog(bot))
