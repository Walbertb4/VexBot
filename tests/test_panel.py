import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vex.cogs.panel import PanelCog
from vex.panel import (
    VexPanelView,
    build_panel_embed,
    has_manage_guild,
    parse_volumes_sensitivity,
)
from vex.settings import GuildSettings, SettingsStore
from vex.voice_coordinator import VoiceCoordinator


class PanelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = SettingsStore(Path(self._tmp.name) / "settings.json")
        self.coord = VoiceCoordinator(self.store)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_modal_validation(self) -> None:
        ok, err = parse_volumes_sensitivity("40", "140%", "100", "80")
        self.assertEqual(err, "")
        self.assertEqual(
            ok,
            {"music_volume": 40, "ai_volume": 140, "chime_volume": 100, "sensitivity": 80},
        )

        bad_range, err = parse_volumes_sensitivity("1500", "140", "100", "80")
        self.assertIsNone(bad_range)
        self.assertIn("0 and 1000", err)

        bad_sens, err = parse_volumes_sensitivity("40", "140", "100", "105")
        self.assertIsNone(bad_sens)
        self.assertIn("0 and 100", err)

        bad_text, err = parse_volumes_sensitivity("abc", "140", "100", "80")
        self.assertIsNone(bad_text)
        self.assertIn("whole number", err)

    def test_embed_rendering_and_permission_helper(self) -> None:
        vc = SimpleNamespace(is_connected=lambda: True, channel=SimpleNamespace(name="Oyun"))
        guild = SimpleNamespace(id=1, voice_client=vc)
        cfg = GuildSettings(voice="Puck", language="en", sensitivity=75, music_volume=55, ai_volume=160)

        embed = build_panel_embed(
            guild,
            cfg,
            "live",
            current_track_title="Daft Punk - Harder",
            queue_length=3,
            loop_label="Queue",
            memory_count=2,
        )
        fields = {f.name: f.value for f in embed.fields}
        self.assertEqual(fields["Voice Channel"], "Oyun")
        self.assertEqual(fields["Mode"], "Continuous Live")
        self.assertEqual(fields["Memory"], "2 fact(s)")
        self.assertEqual(fields["Now Playing"], "Daft Punk - Harder")
        self.assertIn("Music `55%`", fields["Volumes"])
        self.assertIn("AI `160%`", fields["Volumes"])

        admin = SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=True))
        guest = SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=False))
        self.assertTrue(has_manage_guild(admin))
        self.assertFalse(has_manage_guild(guest))

    async def test_persistent_view_states_and_custom_ids(self) -> None:
        bot = SimpleNamespace(settings=self.store, coordinator=self.coord)
        guild_disconnected = SimpleNamespace(id=10, voice_client=None)
        view = VexPanelView(bot, guild=guild_disconnected)

        # Every interactive item must have a deterministic custom_id for persistence
        self.assertIsNone(view.timeout)
        self.assertTrue(all(getattr(item, "custom_id", None) for item in view.children))
        self.assertEqual(view.join_leave_btn.label, "Join")
        self.assertTrue(view.live_toggle_btn.disabled)
        self.assertTrue(view.music_skip_btn.disabled)

        # Connected in Live mode
        vc = SimpleNamespace(is_connected=lambda: True, channel=SimpleNamespace(name="Genel"))
        guild_live = SimpleNamespace(id=10, voice_client=vc)
        self.coord.set_session(10, SimpleNamespace(mode="live", stop=AsyncMock()))
        view.sync_for_guild(guild_live)
        self.assertEqual(view.join_leave_btn.label, "Leave")
        self.assertEqual(view.live_toggle_btn.label, "Live Session: On")
        self.assertFalse(view.live_toggle_btn.disabled)
        self.assertFalse(view.music_skip_btn.disabled)

    async def test_panel_permission_gating_and_message_cleaner(self) -> None:
        bot = SimpleNamespace(settings=self.store, coordinator=self.coord, get_cog=lambda _: None)
        view = VexPanelView(bot)

        guest_interaction = SimpleNamespace(
            guild=SimpleNamespace(id=55),
            user=SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=False)),
            response=SimpleNamespace(send_message=AsyncMock()),
        )
        await view.volumes_btn.callback(guest_interaction)
        guest_interaction.response.send_message.assert_awaited_once()
        self.assertIn("Manage Server", guest_interaction.response.send_message.call_args.args[0])

        # Single-message discipline: on_message deletes extra messages but keeps panel_message_id
        self.store.update(55, panel_channel_id=777, panel_message_id=888)
        cog = PanelCog(bot, settings=self.store, coordinator=self.coord)

        panel_msg = SimpleNamespace(
            guild=SimpleNamespace(id=55),
            channel=SimpleNamespace(id=777),
            id=888,
            is_system=lambda: False,
            delete=AsyncMock(),
        )
        await cog.on_message(panel_msg)
        panel_msg.delete.assert_not_awaited()

        user_msg = SimpleNamespace(
            guild=SimpleNamespace(id=55),
            channel=SimpleNamespace(id=777),
            id=999,
            is_system=lambda: False,
            delete=AsyncMock(),
        )
        await cog.on_message(user_msg)
        user_msg.delete.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
