import asyncio
import os
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vex.live_sessions import (
    DaveGeminiSink,
    LiveSession,
    WakeWordSession,
    build_live_config,
)
from vex.settings import SettingsStore
from vex.voice_coordinator import VoiceCoordinator
from vex.wake_word import CHUNK_BYTES, VexWakeWord, model_home


def _run_wav_through_detector(detector, wav_path: Path) -> bool:
    detector.restart()
    with wave.open(str(wav_path), "rb") as wf:
        pcm = bytes(9600) + wf.readframes(wf.getnframes()) + bytes(32000)
    for offset in range(0, len(pcm), CHUNK_BYTES):
        chunk = pcm[offset : offset + CHUNK_BYTES].ljust(CHUNK_BYTES, b"\x00")
        if detector.feed(chunk):
            return True
    return False


class LiveSessionsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = SettingsStore(Path(self._tmp.name) / "settings.json")
        self.coord = VoiceCoordinator(self.store)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_build_live_config_invariants(self) -> None:
        cfg_short = build_live_config("Kore", "tr", enable_long_session=False)
        self.assertEqual(cfg_short.http_options.api_version, "v1beta")
        self.assertIsNone(cfg_short.context_window_compression)
        self.assertTrue(cfg_short.tools)

        cfg_long = build_live_config("Puck", "en", enable_long_session=True)
        self.assertEqual(cfg_long.http_options.api_version, "v1beta")
        self.assertIsNotNone(cfg_long.context_window_compression)

    def test_dave_sink_wants_opus(self) -> None:
        vc = MagicMock()
        q: asyncio.Queue = asyncio.Queue()
        sink = DaveGeminiSink(vc, asyncio.get_event_loop(), q)
        self.assertTrue(sink.wants_opus())

    def test_sherpa_onnx_silence_is_negative(self) -> None:
        if not model_home().is_dir():
            self.skipTest("Wake model not present in v1/models/wake")
        detector = VexWakeWord(sensitivity=80.0)
        stream = detector.create_stream()
        for _ in range(10):
            self.assertFalse(stream.feed(b"\x00" * CHUNK_BYTES))

    def test_sherpa_onnx_vex_positive_and_negative(self) -> None:
        sample_dir = os.getenv("VEX_WAKE_SAMPLE_DIR", "").strip()
        if not sample_dir:
            self.skipTest("Set VEX_WAKE_SAMPLE_DIR to run wake-word wav sample test")
        pos = Path(sample_dir) / "wake-positive.wav"
        neg = Path(sample_dir) / "wake-negative.wav"
        if not (pos.is_file() and neg.is_file() and model_home().is_dir()):
            self.skipTest("Wake-word sample wavs or local model not present")
        detector = VexWakeWord()
        stream_a = detector.create_stream()
        stream_b = detector.create_stream()
        for _ in range(2):
            self.assertTrue(_run_wav_through_detector(stream_a, pos))
            self.assertFalse(_run_wav_through_detector(stream_b, neg))

    async def test_sessions_lifecycle_and_clean_stop(self) -> None:
        loop = asyncio.get_running_loop()
        bot = SimpleNamespace(loop=loop)
        guild = SimpleNamespace(id=123, voice_client=None)

        vc = MagicMock()
        vc.secret_key = None
        vc.is_listening.return_value = False
        vc.is_connected.return_value = False

        # LiveSession initializes cleanly, acquires/releases FIFO turn, and stops cleanly
        live_session = LiveSession(
            bot, guild, vc, self.coord, None, "Kore", "tr", None
        )
        self.assertEqual(live_session.mode, "live")
        self.assertIsNone(live_session._current_output)
        await live_session._begin_output_turn()
        self.assertIsNotNone(live_session._turn_cm)
        await live_session.stop()
        self.assertIsNone(live_session._turn_cm)

        # WakeWordSession initializes, drains queue, and stops cleanly
        wake_session = WakeWordSession(
            bot, guild, vc, self.coord, None, "Kore", "tr", None, sensitivity=80.0
        )
        self.assertEqual(wake_session.mode, "wake")
        wake_session.audio_queue.put_nowait((1, b"\x00" * 64))
        wake_session.drain_queue()
        self.assertTrue(wake_session.audio_queue.empty())
        await wake_session.stop()


if __name__ == "__main__":
    unittest.main()
