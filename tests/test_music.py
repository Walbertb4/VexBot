import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vex.cogs.music import (
    GuildPlayer,
    LoopMode,
    MusicCog,
    Track,
    build_now_playing_embed,
    build_playlist_added_embed,
    is_url,
    normalize_entry_url,
)
from vex.settings import SettingsStore
from vex.voice_coordinator import VoiceCoordinator


def make_track(n: int) -> Track:
    return Track(
        title=f"Track {n}",
        webpage_url=f"https://www.youtube.com/watch?v=vid{n}",
        duration=180,
    )


class MusicLogicTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = SettingsStore(Path(self._tmp.name) / "settings.json")
        self.coord = VoiceCoordinator(self.store)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_url_and_entry_normalization(self) -> None:
        self.assertTrue(is_url("https://www.youtube.com/watch?v=abc"))
        self.assertFalse(is_url("manifest tralala"))
        self.assertEqual(
            normalize_entry_url({"url": "abc123"}),
            "https://www.youtube.com/watch?v=abc123",
        )
        self.assertEqual(
            normalize_entry_url({"webpage_url": "https://youtu.be/abc123"}),
            "https://youtu.be/abc123",
        )

    def test_queue_progression_and_loop_modes(self) -> None:
        player = GuildPlayer()
        t1, t2 = make_track(1), make_track(2)
        player.enqueue([t1, t2])

        self.assertEqual(player.next_track(), t1)
        player.loop_mode = LoopMode.TRACK
        self.assertEqual(player.next_track(skipped=False), t1)
        self.assertEqual(player.next_track(skipped=True), t2)

        player.loop_mode = LoopMode.QUEUE
        self.assertEqual(player.next_track(), t2)

    def test_remove_and_shuffle(self) -> None:
        player = GuildPlayer()
        player.enqueue([make_track(i) for i in range(1, 6)])

        removed = player.remove(2)
        self.assertEqual(removed.title, "Track 2")
        self.assertEqual(len(player.queue), 4)

        with self.assertRaises(IndexError):
            player.remove(0)
        with self.assertRaises(IndexError):
            player.remove(99)

        self.assertEqual(player.shuffle(), 4)
        self.assertEqual(
            {t.title for t in player.queue},
            {"Track 1", "Track 3", "Track 4", "Track 5"},
        )

    def test_playlist_first_ten_preview(self) -> None:
        player = GuildPlayer()
        tracks = [make_track(i) for i in range(1, 15)]
        player.enqueue(tracks)
        player.next_track()

        embed = build_now_playing_embed(player, show_queue_preview=True)
        playlist_field = next(f for f in embed.fields if f.name.startswith("Playlist Tracks"))
        self.assertIn("First 10", playlist_field.name)
        self.assertIn("Track 2", playlist_field.value)
        self.assertIn("Track 11", playlist_field.value)
        self.assertIn("3 more track(s)", playlist_field.value)

        added_embed = build_playlist_added_embed(tracks)
        self.assertIn("Added 14 Tracks", added_embed.title)
        self.assertIn("4 more track(s)", added_embed.description)

    def test_voice_skip_volume_and_queue_summary(self) -> None:
        class FakeVC:
            def __init__(self) -> None:
                self.stops = 0
                self.source = None

            def is_playing(self) -> bool:
                return True

            def is_paused(self) -> bool:
                return False

            def stop_playing(self) -> None:
                self.stops += 1

        guild = SimpleNamespace(id=42, voice_client=FakeVC())
        cog = MusicCog(None, settings=self.store, coordinator=self.coord)
        player = cog.get_player(guild.id)
        player.enqueue([make_track(i) for i in range(1, 6)])
        player.next_track()

        summary = cog.voice_get_queue(guild)
        self.assertIn("Track 1", summary)
        self.assertIn("Track 2", summary)

        vol_msg = cog.voice_set_volume(guild, 125)
        self.assertIn("125%", vol_msg)
        self.assertEqual(self.store.get(42).music_volume, 125)

        msg = cog.voice_skip(guild, count=3)
        self.assertIn("3 tracks", msg)
        self.assertEqual([t.title for t in player.queue], ["Track 4", "Track 5"])

        msg_all = cog.voice_skip(guild, skip_all=True)
        self.assertIn("all 3", msg_all)
        self.assertEqual(len(player.queue), 0)
        self.assertEqual(guild.voice_client.stops, 2)


if __name__ == "__main__":
    unittest.main()
