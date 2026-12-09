import struct
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

import discord

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vex.audio import (
    FRAME_SIZE,
    MixingAudioSource,
    StreamingPCMAudioSource,
    generate_wake_chime,
    pcm_48k_stereo_to_16k_mono,
    stop_playback,
)


def make_pcm_frame(sample_value: int, num_samples: int = FRAME_SIZE // 2) -> bytes:
    return struct.pack(f"<{num_samples}h", *([sample_value] * num_samples))


class FakePCMSource(discord.AudioSource):
    def __init__(self, frames: list[bytes]) -> None:
        self._frames = list(frames)
        self.cleaned = False

    def read(self) -> bytes:
        return self._frames.pop(0) if self._frames else b""

    def cleanup(self) -> None:
        self.cleaned = True


class MixingAudioSourceTests(unittest.TestCase):
    def test_passthrough_and_ducking(self) -> None:
        primary = FakePCMSource([make_pcm_frame(4000), make_pcm_frame(4000), make_pcm_frame(4000)])
        overlay = FakePCMSource([make_pcm_frame(1000, num_samples=100)])
        mixer = MixingAudioSource(primary, duck_volume=0.25)

        f1 = mixer.read()
        self.assertEqual(len(f1), FRAME_SIZE)
        self.assertEqual(struct.unpack_from("<h", f1, 0)[0], 4000)

        # Frame 2: primary ducked (4000 * 0.25 = 1000) + overlay (1000) = 2000; tail = 1000
        mixer.add_overlay(overlay)
        f2 = mixer.read()
        self.assertEqual(len(f2), FRAME_SIZE)
        self.assertEqual(struct.unpack_from("<h", f2, 0)[0], 2000)
        self.assertEqual(struct.unpack_from("<h", f2, 400)[0], 1000)

        # Frame 3: overlay finished -> back to 4000 and cleaned up
        f3 = mixer.read()
        self.assertEqual(struct.unpack_from("<h", f3, 0)[0], 4000)
        self.assertTrue(overlay.cleaned)

        self.assertEqual(mixer.read(), b"")
        mixer.cleanup()
        self.assertTrue(primary.cleaned)

    def test_live_channel_volumes_and_simultaneous_overlays(self) -> None:
        primary = FakePCMSource([make_pcm_frame(2000), make_pcm_frame(2000), make_pcm_frame(2000)])
        ai_overlay = FakePCMSource([make_pcm_frame(1000), make_pcm_frame(1000)])
        tts_overlay = FakePCMSource([make_pcm_frame(500)])

        mixer = MixingAudioSource(
            primary,
            duck_volume=0.25,
            volumes={"music": 0.5, "ai": 1.5, "tts": 2.0},
        )

        # Frame 1: music at 50% -> 1000
        f1 = mixer.read()
        self.assertEqual(struct.unpack_from("<h", f1, 0)[0], 1000)

        # Frame 2: music ducked (2000*0.5*0.25=250) + ai (1000*1.5=1500) + tts (500*2.0=1000) = 2750
        mixer.add_overlay(ai_overlay, channel="ai")
        mixer.add_overlay(tts_overlay, channel="tts")
        f2 = mixer.read()
        self.assertEqual(struct.unpack_from("<h", f2, 0)[0], 2750)

        # Frame 3: live update ai_volume to 2.0 while still playing; tts finished
        mixer.set_volume("ai", 2.0)
        f3 = mixer.read()
        # music ducked (250) + ai (1000*2.0=2000) = 2250
        self.assertEqual(struct.unpack_from("<h", f3, 0)[0], 2250)
        self.assertTrue(tts_overlay.cleaned)

    def test_explicit_overlay_volume_overrides_channel(self) -> None:
        primary = FakePCMSource([make_pcm_frame(2000)])
        overlay = FakePCMSource([make_pcm_frame(1000)])
        mixer = MixingAudioSource(primary, primary_volume=0.5, duck_volume=0.25)
        mixer.add_overlay(overlay, volume=2.5, channel="tts")
        f = mixer.read()
        # 2000*0.5*0.25 + 1000*2.5 = 2750
        self.assertEqual(struct.unpack_from("<h", f, 0)[0], 2750)

    def test_streaming_pcm_and_resampling(self) -> None:
        stream = StreamingPCMAudioSource()
        stream.feed_pcm_24k_mono(make_pcm_frame(2000, num_samples=480))
        stream.finish()

        frame = stream.read()
        self.assertEqual(len(frame), FRAME_SIZE)
        left, right = struct.unpack_from("<hh", frame, 0)
        self.assertGreater(left, 0)
        self.assertEqual(left, right)
        self.assertEqual(stream.read(), b"")

        mono_16k, _ = pcm_48k_stereo_to_16k_mono(make_pcm_frame(3000))
        self.assertEqual(len(mono_16k), 640)
        self.assertGreater(struct.unpack_from("<h", mono_16k, 0)[0], 0)

        stream2 = StreamingPCMAudioSource()
        stream2.feed_pcm_24k_mono(make_pcm_frame(2000, num_samples=960))
        stream2.clear_buffer()
        stream2.finish()
        self.assertEqual(stream2.read(), b"")

    def test_generate_wake_chime(self) -> None:
        chime = generate_wake_chime()
        frames = []
        while True:
            frame = chime.read()
            if not frame:
                break
            self.assertEqual(len(frame), FRAME_SIZE)
            frames.append(frame)
        self.assertGreater(len(frames), 0)

    def test_stop_playback_prefers_stop_playing(self) -> None:
        recv_vc = MagicMock()
        stop_playback(recv_vc)
        recv_vc.stop_playing.assert_called_once()
        recv_vc.stop.assert_not_called()

        plain_vc = MagicMock(spec=["stop"])
        stop_playback(plain_vc)
        plain_vc.stop.assert_called_once()


if __name__ == "__main__":
    unittest.main()
