import importlib.metadata
import logging
import os
from pathlib import Path
import sys

SRC_DIR = Path(__file__).resolve().parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import discord
from discord.ext import commands
from dotenv import load_dotenv

from vex.panel import VexPanelView
from vex.settings import SettingsStore
from vex.voice_coordinator import VoiceCoordinator

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logging.getLogger("discord.ext.voice_recv.reader").setLevel(logging.WARNING)
logging.getLogger("discord.ext.voice_recv.gateway").setLevel(logging.WARNING)
logging.getLogger("discord.ext.voice_recv.opus").setLevel(logging.ERROR)
logger = logging.getLogger("specbot")

INITIAL_EXTENSIONS = [
    "vex.cogs.music",
    "vex.cogs.tts",
    "vex.cogs.ai",
    "vex.cogs.live",
    "vex.cogs.panel",
]


class SpecBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.voice_states = True
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents)
        self.settings = SettingsStore()
        self.coordinator = VoiceCoordinator(self.settings)
        self._restart_requested = False

    async def request_restart(self) -> None:
        """Cleanly tear down all sessions/voice connections and signal main() to reboot."""
        self._restart_requested = True
        music_cog = self.get_cog("MusicCog")
        for guild in list(self.guilds):
            if music_cog is not None:
                music_cog.get_player(guild.id).clear()
            try:
                await self.coordinator.disconnect(guild)
            except Exception:
                logger.exception("Error disconnecting guild %s during restart", guild.id)
        await self.close()

    async def setup_hook(self) -> None:
        # Guard against discord.py 2.7.1 + davey 0.2.0 silence bug.
        try:
            davey_version = importlib.metadata.version("davey")
            if davey_version.startswith("0.2."):
                logger.warning(
                    "davey %s detected: discord.py 2.7.1 can send silent audio with davey>=0.2.0. "
                    "Pin davey==0.1.7.",
                    davey_version,
                )
        except importlib.metadata.PackageNotFoundError:
            logger.warning("davey package not found; Discord DAVE voice decryption may fail.")

        for ext in INITIAL_EXTENSIONS:
            await self.load_extension(ext)
            logger.info("Loaded extension: %s", ext)

        self.add_view(VexPanelView(self))

        @self.tree.command(name="help", description="Show all available VE.X. commands.")
        async def help_cmd(interaction: discord.Interaction) -> None:
            embed = discord.Embed(
                title="VE.X. — Command Reference",
                description="Voice assistant, music player, TTS overlay, and persistent control panel.",
                color=discord.Color.blurple(),
            )
            embed.add_field(
                name="Control Panel & Logs",
                value=(
                    "`/setup-panel` — Designate this channel as VE.X.'s dedicated single-message "
                    "control room (requires `Manage Server`).\n"
                    "`/setup-log` — Designate this channel as VE.X.'s public activity & chat log channel "
                    "(requires `Manage Server`)."
                ),
                inline=False,
            )
            embed.add_field(
                name="Music",
                value=(
                    "`/play <query> [volume]` — Play a YouTube search, video, or playlist (0–1000%).\n"
                    "`/skip [count] [all]` — Skip current, multiple, or all queued tracks.\n"
                    "`/pause` / `/resume` / `/stop` — Pause, resume, or stop & disconnect.\n"
                    "`/queue` / `/shuffle` / `/loop <off|track|queue>` / `/remove <pos>` / `/volume <0-1000>`"
                ),
                inline=False,
            )
            embed.add_field(
                name="VE.X. Voice & Agent",
                value=(
                    "`/join [voice] [language] [sensitivity]` — Join voice in **\"Vex\"** wake-word standby.\n"
                    "`/live start [voice] [language]` / `/live stop` — Continuous hands-free Gemini Live chat.\n"
                    "`/memory [show|add|remove|clear] [text]` — Manage saved long-term facts."
                ),
                inline=False,
            )
            embed.add_field(
                name="TTS & Gemini AI",
                value=(
                    "`/read <text> [voice] [volume]` — Immediate TTS overlay (bypasses AI queue).\n"
                    "`/ask <question>` — Ask VE.X. in text chat.\n"
                    "`/askvoice <question> [voice] [language]` — Queued spoken reply in voice."
                ),
                inline=False,
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)

        guild_id = os.getenv("DISCORD_GUILD_ID", "").strip()
        if guild_id.isdigit():
            guild = discord.Object(id=int(guild_id))
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            # Clear stale global commands so each command appears only once.
            self.tree.clear_commands(guild=None)
            await self.tree.sync()
            logger.info("Synced %d slash commands to guild %s", len(synced), guild_id)
        else:
            synced = await self.tree.sync()
            logger.info("Synced %d global slash commands", len(synced))

    async def on_ready(self) -> None:
        logger.info("Logged in as %s (ID: %s)", self.user, self.user.id if self.user else "?")
        panel_cog = self.get_cog("PanelCog")
        live_cog = self.get_cog("LiveCog")
        for guild in self.guilds:
            cfg = self.settings.get(guild.id)
            if (
                cfg.stay_247
                and cfg.last_voice_channel_id
                and (not guild.voice_client or not guild.voice_client.is_connected())
            ):
                channel = guild.get_channel(cfg.last_voice_channel_id)
                if isinstance(channel, discord.VoiceChannel):
                    try:
                        vc = await self.coordinator.ensure_connected(channel)
                        if live_cog is not None:
                            await live_cog.start_wake_session(guild, vc, cfg.log_channel_id)
                        await self.coordinator.send_log(
                            guild, f"**VE.X.** Auto-rejoined **{channel.name}** (24/7 Stay)."
                        )
                        logger.info("24/7 auto-rejoined %s in guild %s", channel.name, guild.id)
                    except Exception:
                        logger.exception("24/7 auto-rejoin failed in guild %s", guild.id)
            if panel_cog is not None:
                await panel_cog.refresh_panel(guild.id)


def main() -> None:
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token or token == "your_bot_token_here":
        raise SystemExit(
            "Missing DISCORD_TOKEN in .env. Get your Bot Token from "
            "Discord Developer Portal -> Bot -> Reset Token."
        )

    while True:
        bot = SpecBot()
        bot.run(token, log_handler=None)
        if not bot._restart_requested:
            break
        logger.info("Restarting VE.X. bot instance...")


if __name__ == "__main__":
    main()
