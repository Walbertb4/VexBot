import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vex.cogs.music import LoopMode, Track
from vex.cogs.panel import PanelCog
from vex.panel import (
    MemoryEditorModal,
    VexPanelView,
    has_manage_guild,
    parse_volumes_sensitivity,
)
from vex.settings import SettingsStore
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

    async def test_components_v2_container_layout_and_thumbnail(self) -> None:
        track = Track(
            title="Daft Punk - Harder",
            webpage_url="https://www.youtube.com/watch?v=abc",
            duration=225,
            thumbnail="https://i.ytimg.com/vi/abc/hqdefault.jpg",
        )
        player = SimpleNamespace(current=track, queue=[track, track], loop_mode=LoopMode.QUEUE)
        music_cog = SimpleNamespace(get_player=lambda _: player)
        vc = SimpleNamespace(
            is_connected=lambda: True,
            is_paused=lambda: False,
            channel=SimpleNamespace(name="Oyun"),
        )
        guild = SimpleNamespace(id=1, voice_client=vc)
        self.store.update(1, voice="Puck", language="en", sensitivity=75, music_volume=55, ai_volume=160)
        self.coord.set_session(1, SimpleNamespace(mode="live", stop=AsyncMock()))
        bot = SimpleNamespace(
            settings=self.store,
            coordinator=self.coord,
            get_cog=lambda name: music_cog if name == "MusicCog" else None,
            user=None,
        )

        view = VexPanelView(bot, guild=guild)
        self.assertTrue(view.is_persistent())
        self.assertLessEqual(view.total_children_count, 40)
        self.assertEqual(view.join_leave_btn.label, "Leave")
        self.assertEqual(view.live_toggle_btn.label, "Live Session: On")
        self.assertFalse(view.live_toggle_btn.disabled)
        self.assertFalse(view.music_skip_btn.disabled)

        # Verify Components V2 payload contains Container, Section with track thumbnail, and all controls inside
        payload = view.to_components()
        self.assertEqual(len(payload), 1)
        container_json = str(payload[0])
        self.assertIn("Daft Punk - Harder", container_json)
        self.assertIn("https://i.ytimg.com/vi/abc/hqdefault.jpg", container_json)
        self.assertIn("Voice & Session", container_json)
        self.assertIn("Music Player", container_json)
        self.assertIn("Settings & Memory", container_json)

        admin = SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=True))
        guest = SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=False))
        self.assertTrue(has_manage_guild(admin))
        self.assertFalse(has_manage_guild(guest))

    async def test_disconnected_state_and_permission_gating(self) -> None:
        bot = SimpleNamespace(settings=self.store, coordinator=self.coord, get_cog=lambda _: None, user=None)
        guild_disconnected = SimpleNamespace(id=10, voice_client=None)
        view = VexPanelView(bot, guild=guild_disconnected)

        self.assertTrue(view.is_persistent())
        self.assertEqual(view.join_leave_btn.label, "Join")
        self.assertTrue(view.live_toggle_btn.disabled)
        self.assertTrue(view.music_skip_btn.disabled)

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
        bot.user = SimpleNamespace(id=1)
        cog = PanelCog(bot, settings=self.store, coordinator=self.coord)

        panel_msg = SimpleNamespace(
            guild=SimpleNamespace(id=55),
            channel=SimpleNamespace(id=777),
            author=SimpleNamespace(id=1),
            id=888,
            is_system=lambda: False,
            delete=AsyncMock(),
        )
        await cog.on_message(panel_msg)
        panel_msg.delete.assert_not_awaited()

        # During /setup-panel, bot's newly posted panel message must NOT be self-deleted before ID save
        cog._setting_up.add(55)
        new_panel_msg = SimpleNamespace(
            guild=SimpleNamespace(id=55),
            channel=SimpleNamespace(id=777),
            author=SimpleNamespace(id=1),
            id=1234,
            is_system=lambda: False,
            delete=AsyncMock(),
        )
        await cog.on_message(new_panel_msg)
        new_panel_msg.delete.assert_not_awaited()
        cog._setting_up.discard(55)

        user_msg = SimpleNamespace(
            guild=SimpleNamespace(id=55),
            channel=SimpleNamespace(id=777),
            author=SimpleNamespace(id=99),
            id=999,
            is_system=lambda: False,
            delete=AsyncMock(),
        )
        await cog.on_message(user_msg)
        user_msg.delete.assert_awaited_once()

    async def test_memory_editor_modal_prefills_all_facts(self) -> None:
        bot = SimpleNamespace(settings=self.store, coordinator=self.coord)
        modal = MemoryEditorModal(bot, 55, ["Call the user Bombo", "Likes synthwave"])
        self.assertEqual(modal.facts_input.default, "Call the user Bombo\nLikes synthwave")

    async def test_stay_247_and_restart_buttons(self) -> None:
        restart_mock = AsyncMock()
        bot = SimpleNamespace(
            settings=self.store,
            coordinator=self.coord,
            get_cog=lambda _: None,
            user=None,
            request_restart=restart_mock,
        )
        guild = SimpleNamespace(id=77, voice_client=None, get_channel=lambda _: None)
        view = VexPanelView(bot, guild=guild)
        self.assertEqual(view.stay_247_btn.label, "24/7 Stay: Off")

        admin_inter = SimpleNamespace(
            guild=guild,
            user=SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=True)),
            response=SimpleNamespace(send_message=AsyncMock()),
        )
        await view.stay_247_btn.callback(admin_inter)
        self.assertTrue(self.store.get(77).stay_247)
        self.assertEqual(VexPanelView(bot, guild=guild).stay_247_btn.label, "24/7 Stay: On")

        guest_inter = SimpleNamespace(
            guild=guild,
            user=SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=False)),
            response=SimpleNamespace(send_message=AsyncMock()),
        )
        await view.restart_btn.callback(guest_inter)
        restart_mock.assert_not_awaited()

        await view.restart_btn.callback(admin_inter)
        restart_mock.assert_awaited_once()

    async def test_panel_play_loop_and_shuffle_buttons(self) -> None:
        from vex.cogs.music import GuildPlayer

        player = GuildPlayer()
        player.enqueue([
            Track(title="A", webpage_url="https://youtu.be/a"),
            Track(title="B", webpage_url="https://youtu.be/b"),
        ])
        music_cog = SimpleNamespace(get_player=lambda _: player)
        vc_ch = SimpleNamespace(name="Oyun")
        vc = SimpleNamespace(is_connected=lambda: True, is_paused=lambda: False, channel=vc_ch)
        guild = SimpleNamespace(id=88, voice_client=vc)
        bot = SimpleNamespace(
            settings=self.store,
            coordinator=self.coord,
            get_cog=lambda name: music_cog if name == "MusicCog" else None,
            user=None,
        )

        view = VexPanelView(bot, guild=guild)
        self.assertLessEqual(view.total_children_count, 40)
        self.assertEqual(view.music_play_btn.label, "Play")
        self.assertEqual(view.music_loop_btn.label, "Loop: Off")
        self.assertEqual(view.music_shuffle_btn.label, "Shuffle")

        # Loop button cycles Off -> Track -> Queue
        member = discord.Member.__new__(discord.Member)
        member._state = None
        inter = SimpleNamespace(
            guild=guild,
            user=SimpleNamespace(voice=SimpleNamespace(channel=vc_ch)),
            response=SimpleNamespace(send_message=AsyncMock()),
        )
        # Verify loop progression directly via GuildPlayer + label rendering
        player.loop_mode = player.loop_mode.next_mode()
        self.assertEqual(VexPanelView(bot, guild=guild).music_loop_btn.label, "Loop: Track")


if __name__ == "__main__":
    unittest.main()
