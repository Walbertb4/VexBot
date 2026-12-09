import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vex.tools import (
    build_vex_tools,
    find_text_channel,
    find_voice_channel,
    find_voice_member,
    normalize_name,
    run_vex_tool,
)


def make_perms(**overrides) -> SimpleNamespace:
    defaults = {
        "view_channel": True,
        "send_messages": True,
        "read_message_history": True,
        "move_members": True,
        "mute_members": True,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def make_channel(name: str, perms_map: dict[int, SimpleNamespace], messages=None, members=None):
    ch = SimpleNamespace(
        name=name,
        members=list(members or []),
        send=AsyncMock(),
        permissions_for=lambda m: perms_map.get(m.id, make_perms()),
    )

    async def _history(limit=10):
        for msg in (messages or [])[:limit]:
            yield msg

    ch.history = _history
    return ch


def make_member(
    uid: int,
    display_name: str,
    *,
    name: str = "",
    bot: bool = False,
    channel=None,
    mute: bool = False,
    self_mute: bool = False,
):
    vs = (
        SimpleNamespace(channel=channel, mute=mute, self_mute=self_mute, deaf=False, self_deaf=False)
        if channel is not None
        else None
    )
    return SimpleNamespace(
        id=uid,
        display_name=display_name,
        global_name=display_name,
        name=name or display_name.lower(),
        bot=bot,
        voice=vs,
        move_to=AsyncMock(),
        edit=AsyncMock(),
    )


class ToolsTests(unittest.IsolatedAsyncioTestCase):
    def test_tool_declarations_complete(self) -> None:
        tools = build_vex_tools()
        names = {fd.name for fd in tools[0].function_declarations}
        expected = {
            "play_music",
            "skip_music",
            "stop_music",
            "set_volume",
            "get_music_queue",
            "remember_fact",
            "forget_fact",
            "list_channels",
            "list_voice_members",
            "read_channel_messages",
            "send_channel_message",
            "disconnect_voice_member",
            "move_voice_member",
            "mute_voice_member",
        }
        self.assertEqual(names, expected)

    def test_fuzzy_turkish_matching(self) -> None:
        self.assertEqual(normalize_name("Çağrı-Odası"), "cagriodasi")
        self.assertEqual(normalize_name("#İstanbul_Şarkı"), "istanbulsarki")

        perms = {}
        tc = make_channel("duyurular-özel", perms)
        vc = make_channel("Oyun-Odası", perms)
        guild = SimpleNamespace(text_channels=[tc], voice_channels=[vc], voice_client=None)

        found_tc, err = find_text_channel(guild, "duyurular ozel")
        self.assertEqual(err, "")
        self.assertIs(found_tc, tc)

        found_vc, err = find_voice_channel(guild, "oyun odasi")
        self.assertEqual(err, "")
        self.assertIs(found_vc, vc)

        m = make_member(20, "Şükrü", channel=vc)
        vc.members.append(m)
        found_m, err = find_voice_member(guild, "sukru", bot_user_id=1)
        self.assertEqual(err, "")
        self.assertIs(found_m, m)

    async def test_read_tools_and_permission_denials(self) -> None:
        bot_member = make_member(1, "VE.X.", bot=True)
        speaker_no_hist = make_member(2, "Guest")
        speaker_ok = make_member(3, "Admin")

        perms_map = {
            1: make_perms(),
            2: make_perms(read_message_history=False, send_messages=False),
            3: make_perms(),
        }
        # history() returns newest first
        msgs = [
            SimpleNamespace(author=speaker_ok, content="second", attachments=[], embeds=[]),
            SimpleNamespace(author=speaker_no_hist, content="first", attachments=[], embeds=[]),
        ]
        genel = make_channel("genel", perms_map, messages=msgs)
        lobi = make_channel("Lobi", perms_map)
        speaker_ok.voice = SimpleNamespace(channel=lobi, mute=False, self_mute=True, deaf=False, self_deaf=False)
        lobi.members.append(speaker_ok)

        members_by_id = {1: bot_member, 2: speaker_no_hist, 3: speaker_ok}
        guild = SimpleNamespace(
            me=bot_member,
            text_channels=[genel],
            voice_channels=[lobi],
            voice_client=None,
            get_member=lambda uid: members_by_id.get(uid),
        )
        bot = SimpleNamespace(user=bot_member, get_cog=lambda _: None)

        res_channels = await run_vex_tool(bot, guild, None, "list_channels", {}, speaker_id=3)
        self.assertIn("#genel", res_channels)
        self.assertIn("Lobi", res_channels)

        res_members = await run_vex_tool(bot, guild, None, "list_voice_members", {}, speaker_id=3)
        self.assertIn("Admin (muted)", res_members)

        # Speaker without read_message_history is denied
        denied = await run_vex_tool(
            bot, guild, None, "read_channel_messages", {"channel_name": "genel"}, speaker_id=2
        )
        self.assertIn("don't have permission", denied)

        # Authorized speaker reads messages in chronological order
        ok_read = await run_vex_tool(
            bot, guild, None, "read_channel_messages", {"channel_name": "genel", "limit": 5}, speaker_id=3
        )
        self.assertIn("Guest: first\nAdmin: second", ok_read)

        # Speaker without send_messages is denied
        denied_send = await run_vex_tool(
            bot,
            guild,
            None,
            "send_channel_message",
            {"channel_name": "genel", "message": "hi"},
            speaker_id=2,
        )
        self.assertIn("don't have permission", denied_send)
        genel.send.assert_not_awaited()

    async def test_move_mute_disconnect_and_permissions(self) -> None:
        bot_member = make_member(1, "VE.X.", bot=True)
        perms_map = {
            1: make_perms(),
            2: make_perms(move_members=False, mute_members=False),
            3: make_perms(move_members=True, mute_members=True),
        }
        src_vc = make_channel("Genel", perms_map)
        dst_vc = make_channel("AFK", perms_map)
        guest = make_member(2, "Ahmet", channel=src_vc)
        admin = make_member(3, "Batu", channel=src_vc)
        src_vc.members.extend([guest, admin])

        members_by_id = {1: bot_member, 2: guest, 3: admin}
        guild = SimpleNamespace(
            me=bot_member,
            text_channels=[],
            voice_channels=[src_vc, dst_vc],
            voice_client=SimpleNamespace(channel=src_vc),
            get_member=lambda uid: members_by_id.get(uid),
        )
        bot = SimpleNamespace(user=bot_member, get_cog=lambda _: None)

        # Guest cannot disconnect someone else
        res = await run_vex_tool(
            bot, guild, None, "disconnect_voice_member", {"member_name": "Batu"}, speaker_id=2
        )
        self.assertIn("don't have permission", res)
        admin.move_to.assert_not_awaited()

        # Guest CAN self-disconnect
        res = await run_vex_tool(
            bot, guild, None, "disconnect_voice_member", {"member_name": "Ahmet"}, speaker_id=2
        )
        self.assertIn("Disconnected Ahmet", res)
        guest.move_to.assert_awaited_once_with(None, reason="Requested via VE.X. voice command")
        guest.move_to.reset_mock()

        # Guest cannot mute or move
        res = await run_vex_tool(
            bot, guild, None, "mute_voice_member", {"member_name": "Batu", "muted": True}, speaker_id=2
        )
        self.assertIn("don't have permission", res)
        res = await run_vex_tool(
            bot,
            guild,
            None,
            "move_voice_member",
            {"member_name": "Batu", "channel_name": "AFK"},
            speaker_id=2,
        )
        self.assertIn("don't have permission", res)

        # Admin can move and mute
        res = await run_vex_tool(
            bot,
            guild,
            None,
            "move_voice_member",
            {"member_name": "Ahmet", "channel_name": "AFK"},
            speaker_id=3,
        )
        self.assertIn("Moved Ahmet to AFK", res)
        guest.move_to.assert_awaited_once_with(dst_vc, reason="Requested via VE.X. voice command")

        res = await run_vex_tool(
            bot, guild, None, "mute_voice_member", {"member_name": "Ahmet", "muted": True}, speaker_id=3
        )
        self.assertIn("Server muted Ahmet", res)
        guest.edit.assert_awaited_once_with(mute=True, reason="Requested via VE.X. voice command")

    async def test_music_queue_tool_dispatch(self) -> None:
        music_cog = MagicMock()
        music_cog.voice_get_queue.return_value = "Now playing: Test Song. Queue is empty."
        bot = SimpleNamespace(user=SimpleNamespace(id=1), get_cog=lambda name: music_cog if name == "MusicCog" else None)
        guild = SimpleNamespace(me=None, get_member=lambda _: None)

        res = await run_vex_tool(bot, guild, None, "get_music_queue", {})
        self.assertIn("Test Song", res)
        music_cog.voice_get_queue.assert_called_once_with(guild)


if __name__ == "__main__":
    unittest.main()
