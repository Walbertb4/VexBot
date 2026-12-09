import asyncio
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vex.audio import FRAME_SIZE, MixingAudioSource
from vex.settings import SettingsStore
from vex.voice_coordinator import VoiceCoordinator


def make_pcm_frame(sample_value: int) -> bytes:
    return struct.pack(f"<{FRAME_SIZE // 2}h", *([sample_value] * (FRAME_SIZE // 2)))


class FakePCMSource(discord.AudioSource):
    def __init__(self, frames: list[bytes]) -> None:
        self._frames = list(frames)
        self.cleaned = False

    def read(self) -> bytes:
        return self._frames.pop(0) if self._frames else b""

    def cleanup(self) -> None:
        self.cleaned = True


class FakeVoiceClient:
    def __init__(self, connected: bool = True) -> None:
        self._connected = connected
        self._playing = False
        self._paused = False
        self.source = None
        self.stopped = False
        self.stop_playing_called = False
        self.disconnected = False

    def is_connected(self) -> bool:
        return self._connected

    def is_playing(self) -> bool:
        return self._playing

    def is_paused(self) -> bool:
        return self._paused

    def play(self, source, after=None) -> None:
        self.source = source
        self._playing = True
        self._paused = False

    def stop_playing(self) -> None:
        self.stop_playing_called = True
        self._playing = False
        self._paused = False

    def stop(self) -> None:
        self.stopped = True
        self._playing = False
        self._paused = False

    async def disconnect(self) -> None:
        self.disconnected = True
        self._connected = False


class VoiceCoordinatorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = SettingsStore(Path(self._tmp.name) / "settings.json")
        self.coord = VoiceCoordinator(self.store, refresh_debounce=0.01)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def test_fifo_ordering_under_concurrent_requests(self) -> None:
        events: list[str] = []
        first_entered = asyncio.Event()
        release_first = asyncio.Event()

        async def worker(name: str, hold: bool = False) -> None:
            async with self.coord.ai_speech_turn(1, source=name):
                events.append(f"start:{name}")
                if hold:
                    first_entered.set()
                    await release_first.wait()
                else:
                    await asyncio.sleep(0.01)
                events.append(f"end:{name}")

        t1 = asyncio.create_task(worker("wake", hold=True))
        await first_entered.wait()

        t2 = asyncio.create_task(worker("askvoice-1"))
        await asyncio.sleep(0)
        t3 = asyncio.create_task(worker("askvoice-2"))
        await asyncio.sleep(0)

        release_first.set()
        await asyncio.gather(t1, t2, t3)

        self.assertEqual(
            events,
            [
                "start:wake",
                "end:wake",
                "start:askvoice-1",
                "end:askvoice-1",
                "start:askvoice-2",
                "end:askvoice-2",
            ],
        )

    async def test_live_session_mutes_and_unmutes_around_askvoice(self) -> None:
        sink = SimpleNamespace(muted=False)
        drained = []
        live_session = SimpleNamespace(
            mode="live",
            sink=sink,
            drain_queue=lambda: drained.append(True),
            stop=AsyncMock(),
        )
        self.coord.set_session(42, live_session)

        live_started = asyncio.Event()
        finish_live_turn = asyncio.Event()
        askvoice_started = asyncio.Event()
        events: list[str] = []

        async def live_turn() -> None:
            async with self.coord.ai_speech_turn(42, source="live"):
                events.append("live:start")
                live_started.set()
                await finish_live_turn.wait()
                events.append("live:end")

        async def askvoice_turn() -> None:
            async with self.coord.ai_speech_turn(42, source="askvoice"):
                self.assertTrue(sink.muted)
                events.append("askvoice:start")
                askvoice_started.set()
                await asyncio.sleep(0.01)
                events.append("askvoice:end")

        t_live = asyncio.create_task(live_turn())
        await live_started.wait()
        self.assertFalse(sink.muted)

        t_ask = asyncio.create_task(askvoice_turn())
        await asyncio.sleep(0)
        # Immediately muted while waiting for in-flight live turn to complete
        self.assertTrue(sink.muted)
        self.assertFalse(askvoice_started.is_set())

        finish_live_turn.set()
        await asyncio.gather(t_live, t_ask)

        self.assertEqual(events, ["live:start", "live:end", "askvoice:start", "askvoice:end"])
        self.assertFalse(sink.muted)
        self.assertEqual(len(drained), 1)

    async def test_read_overlay_bypasses_fifo_and_live_volumes_update(self) -> None:
        vc = FakeVoiceClient()
        guild = SimpleNamespace(id=7, voice_client=vc)

        self.store.update(7, music_volume=50, ai_volume=150, tts_volume=200)
        primary = FakePCMSource([make_pcm_frame(2000), make_pcm_frame(2000)])
        mixer = self.coord.play_primary(guild, primary, channel="music")
        self.assertIsInstance(mixer, MixingAudioSource)

        # Hold the AI FIFO lock to simulate an active AI speech turn
        async with self.coord.ai_speech_turn(7, source="wake"):
            tts_src = FakePCMSource([make_pcm_frame(500)])
            # /read bypasses FIFO and attaches immediately
            self.coord.play_overlay(guild, tts_src, channel="tts")
            frame = mixer.read()
            # music ducked (2000*0.5*0.25=250) + tts (500*2.0=1000) = 1250
            self.assertEqual(struct.unpack_from("<h", frame, 0)[0], 1250)

        # Live volume update reflects immediately on next frame without restarting playback
        self.store.update(7, music_volume=100)
        self.coord.apply_live_volumes(guild)
        frame2 = mixer.read()
        self.assertEqual(struct.unpack_from("<h", frame2, 0)[0], 2000)

    async def test_panel_refresh_hook_is_debounced(self) -> None:
        calls: list[int] = []

        async def on_refresh(guild_id: int) -> None:
            calls.append(guild_id)

        self.coord.set_panel_refresh_callback(on_refresh)
        self.coord.notify_state_change(99)
        self.coord.notify_state_change(99)
        self.coord.notify_state_change(99)

        await asyncio.sleep(0.05)
        self.assertEqual(calls, [99])

    async def test_stop_music_vs_disconnect(self) -> None:
        vc = FakeVoiceClient()
        guild = SimpleNamespace(id=10, voice_client=vc)
        self.coord.play_primary(guild, FakePCMSource([make_pcm_frame(1000)]))

        self.coord.stop_music_playback(guild)
        self.assertTrue(vc.stop_playing_called)
        self.assertFalse(vc.stopped)

        session = SimpleNamespace(mode="wake", stop=AsyncMock())
        self.coord.set_session(10, session)
        disconnected = await self.coord.disconnect(guild)
        self.assertTrue(disconnected)
        session.stop.assert_awaited_once()
        self.assertTrue(vc.stopped)
        self.assertTrue(vc.disconnected)

    async def test_send_log_respects_log_channel_and_skips_panel_channel(self) -> None:
        log_ch = SimpleNamespace(send=AsyncMock())
        guild = SimpleNamespace(id=20, get_channel=lambda cid: log_ch if cid == 500 else None)

        # Unconfigured -> False
        self.assertFalse(await self.coord.send_log(guild, "hello"))
        log_ch.send.assert_not_awaited()

        # Same as panel_channel_id -> refused
        self.store.update(20, panel_channel_id=500, log_channel_id=500)
        self.assertFalse(await self.coord.send_log(guild, "hello"))
        log_ch.send.assert_not_awaited()

        # Distinct log_channel_id -> sent
        self.store.update(20, panel_channel_id=400, log_channel_id=500)
        self.assertTrue(await self.coord.send_log(guild, "Now playing: Test"))
        log_ch.send.assert_awaited_once()

    async def test_last_voice_channel_persistence_and_disconnect_flags(self) -> None:
        vc = FakeVoiceClient()
        guild = SimpleNamespace(id=30, voice_client=None)
        channel = SimpleNamespace(id=9001, guild=guild, connect=AsyncMock(return_value=vc))

        await self.coord.ensure_connected(channel)
        self.assertEqual(self.store.get(30).last_voice_channel_id, 9001)

        # Restart disconnect keeps last_voice_channel_id for 24/7 auto-rejoin
        guild.voice_client = vc
        await self.coord.disconnect(guild, clear_last_channel=False)
        self.assertEqual(self.store.get(30).last_voice_channel_id, 9001)

        # Explicit user leave clears last_voice_channel_id
        vc._connected = True
        await self.coord.disconnect(guild, clear_last_channel=True)
        self.assertIsNone(self.store.get(30).last_voice_channel_id)


if __name__ == "__main__":
    unittest.main()
