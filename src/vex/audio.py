import audioop
import math
import os
import queue
import struct
import threading
from typing import Optional

import discord

FRAME_SIZE = 3840  # 20ms of 48kHz 16-bit stereo PCM
SILENCE_FRAME = b"\x00" * FRAME_SIZE
DEFAULT_CHANNEL_VOLUMES = {
    "music": 1.0,
    "ai": 1.0,
    "chime": 1.0,
    "tts": 1.0,
}


def _pad_frame(data: bytes) -> bytes:
    if len(data) == FRAME_SIZE:
        return data
    if len(data) > FRAME_SIZE:
        return data[:FRAME_SIZE]
    return data + b"\x00" * (FRAME_SIZE - len(data))


def pcm_48k_stereo_to_16k_mono(data: bytes, state=None) -> tuple[bytes, object]:
    """Convert Discord 48kHz 16-bit stereo PCM into Gemini Live 16kHz mono PCM."""
    mono = audioop.tomono(data, 2, 0.5, 0.5)
    return audioop.ratecv(mono, 2, 1, 48000, 16000, state)


def stop_playback(vc: discord.VoiceClient) -> None:
    """Stop audio playback without killing an active voice_recv listener."""
    stop_playing = getattr(vc, "stop_playing", None)
    if callable(stop_playing):
        stop_playing()
    else:
        vc.stop()


class PCMBytesAudioSource(discord.AudioSource):
    """Plays an in-memory 48kHz 16-bit stereo PCM buffer."""

    def __init__(self, pcm_bytes: bytes) -> None:
        self._data = pcm_bytes
        self._offset = 0

    def is_opus(self) -> bool:
        return False

    def read(self) -> bytes:
        if self._offset >= len(self._data):
            return b""
        chunk = self._data[self._offset : self._offset + FRAME_SIZE]
        self._offset += FRAME_SIZE
        return _pad_frame(chunk)


def generate_wake_chime() -> PCMBytesAudioSource:
    """Generate a short two-tone chime (48kHz stereo PCM) indicating VE.X. woke up."""
    sample_rate = 48000
    tones = [(660.0, 0.08), (880.0, 0.10)]
    buf = bytearray()
    for freq, duration in tones:
        count = int(sample_rate * duration)
        for i in range(count):
            fade = min(1.0, i / 200.0, (count - i) / 200.0)
            val = int(5000 * fade * math.sin(2.0 * math.pi * freq * i / sample_rate))
            buf.extend(struct.pack("<hh", val, val))
    return PCMBytesAudioSource(bytes(buf))


class TempFileFFmpegPCMAudio(discord.FFmpegPCMAudio):
    """FFmpegPCMAudio that deletes its backing temporary file on cleanup."""

    def __init__(self, file_path: str) -> None:
        self._file_path = file_path
        super().__init__(file_path, options="-vn")

    def cleanup(self) -> None:
        super().cleanup()
        try:
            os.remove(self._file_path)
        except OSError:
            pass


class MixingAudioSource(discord.AudioSource):
    """Plays a primary PCM source with independent live channel volumes and simultaneous overlays."""

    def __init__(
        self,
        primary: discord.AudioSource,
        primary_volume: Optional[float] = None,
        duck_volume: float = 0.25,
        primary_channel: str = "music",
        volumes: Optional[dict[str, float]] = None,
    ) -> None:
        self._primary = primary
        self._primary_done = False
        self._primary_channel = primary_channel
        self._duck_volume = max(0.0, duck_volume)
        self._volumes: dict[str, float] = dict(DEFAULT_CHANNEL_VOLUMES)
        if volumes:
            for ch, vol in volumes.items():
                self._volumes[ch] = max(0.0, float(vol))
        if primary_volume is not None:
            self._volumes[primary_channel] = max(0.0, float(primary_volume))
        # Each overlay entry: (source, channel_name, optional_fixed_volume)
        self._overlays: list[tuple[discord.AudioSource, str, Optional[float]]] = []
        self._lock = threading.Lock()

    def is_opus(self) -> bool:
        return False

    @property
    def primary_volume(self) -> float:
        return self._volumes.get(self._primary_channel, 1.0)

    @primary_volume.setter
    def primary_volume(self, value: float) -> None:
        self._volumes[self._primary_channel] = max(0.0, float(value))

    def set_volume(self, channel: str, volume: float) -> None:
        self._volumes[channel] = max(0.0, float(volume))

    def get_volume(self, channel: str) -> float:
        return self._volumes.get(channel, 1.0)

    def add_overlay(
        self,
        source: discord.AudioSource,
        volume: Optional[float] = None,
        channel: str = "ai",
    ) -> None:
        fixed = max(0.0, float(volume)) if volume is not None else None
        with self._lock:
            self._overlays.append((source, channel, fixed))

    def _read_mixed_overlays(self) -> Optional[bytes]:
        mixed: Optional[bytes] = None
        finished: list[discord.AudioSource] = []

        with self._lock:
            active: list[tuple[discord.AudioSource, str, Optional[float]]] = []
            for src, channel, fixed_vol in self._overlays:
                frame = src.read()
                if not frame:
                    finished.append(src)
                    continue
                active.append((src, channel, fixed_vol))
                vol = fixed_vol if fixed_vol is not None else self._volumes.get(channel, 1.0)
                padded = _pad_frame(frame)
                if vol != 1.0:
                    padded = audioop.mul(padded, 2, vol)
                mixed = padded if mixed is None else audioop.add(mixed, padded, 2)
            self._overlays = active

        for src in finished:
            src.cleanup()
        return mixed

    def read(self) -> bytes:
        primary_frame = b""
        if not self._primary_done:
            primary_frame = self._primary.read()
            if not primary_frame:
                self._primary_done = True

        overlay_frame = self._read_mixed_overlays()

        if not primary_frame and overlay_frame is None:
            return b""

        p_vol = self.primary_volume
        if overlay_frame is None:
            padded = _pad_frame(primary_frame)
            return padded if p_vol == 1.0 else audioop.mul(padded, 2, p_vol)

        if not primary_frame:
            return overlay_frame

        ducked = audioop.mul(_pad_frame(primary_frame), 2, p_vol * self._duck_volume)
        return audioop.add(ducked, overlay_frame, 2)

    def cleanup(self) -> None:
        self._primary.cleanup()
        with self._lock:
            overlays = self._overlays
            self._overlays = []
        for src, _, _ in overlays:
            src.cleanup()


class StreamingPCMAudioSource(discord.AudioSource):
    """Converts streamed 24kHz 16-bit mono PCM (Gemini Live) into 48kHz stereo Discord frames."""

    def __init__(self, max_empty_frames: int = 500) -> None:
        self._queue: queue.Queue[Optional[bytes]] = queue.Queue()
        self._buffer = bytearray()
        self._ratecv_state = None
        self._finished = False
        self._empty_frames = 0
        self._max_empty_frames = max_empty_frames

    def is_opus(self) -> bool:
        return False

    @property
    def is_finished(self) -> bool:
        return self._finished or self._empty_frames >= self._max_empty_frames

    def feed_pcm_24k_mono(self, data: bytes) -> None:
        if not data or self._finished:
            return
        upsampled, self._ratecv_state = audioop.ratecv(
            data, 2, 1, 24000, 48000, self._ratecv_state
        )
        stereo = audioop.tostereo(upsampled, 2, 1, 1)
        self._buffer.extend(stereo)
        while len(self._buffer) >= FRAME_SIZE:
            self._queue.put(bytes(self._buffer[:FRAME_SIZE]))
            del self._buffer[:FRAME_SIZE]

    def clear_buffer(self) -> None:
        self._buffer.clear()
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break

    def finish(self) -> None:
        if self._finished:
            return
        self._finished = True
        if self._buffer:
            self._queue.put(_pad_frame(bytes(self._buffer)))
            self._buffer.clear()
        self._queue.put(None)

    def read(self) -> bytes:
        try:
            frame = self._queue.get_nowait()
        except queue.Empty:
            if self._finished:
                return b""
            self._empty_frames += 1
            if self._empty_frames >= self._max_empty_frames:
                return b""
            return SILENCE_FRAME

        self._empty_frames = 0
        return b"" if frame is None else frame

    def cleanup(self) -> None:
        self._finished = True
        self._buffer.clear()
