"""Local sherpa-onnx streaming keyword spotter for VE.X."""

from array import array
from hashlib import sha256
from io import BytesIO
import logging
from pathlib import Path
import sys
import tarfile
from urllib.request import urlopen
from uuid import uuid4

logger = logging.getLogger("specbot.wake")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = "sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20"
ARCHIVE_HASH = "68447f4fbc67e70eee3a93961f36e81e98f47aef73ce7e7ca00885c6cd3616a6"
FILES = {
    "decoder-epoch-13-avg-2-chunk-8-left-64.onnx": "63a22dd60f40fff082ac3e09afa507f6787da36df76ded2fbe145fa233e22c21",
    "en.phone": "f7000ec3a90544c0c7c16090d8951779c2b322e14dad5006290f498567d439ea",
    "encoder-epoch-13-avg-2-chunk-8-left-64.int8.onnx": "2ca84d6bfe73e1ea3c9c49f600f7cad1c9ddd423c53c906b8bfe802444dd78d5",
    "joiner-epoch-13-avg-2-chunk-8-left-64.int8.onnx": "190d4067b4cc20b72a42a1916e69d92052000fb7051a427ebb1bc72a69207dc1",
    "tokens.txt": "2d3f32311f9b692b964da3c90e830258d3e78e013cb0c992dbfb15cd5a1a71b0",
}

VEX_SPELLINGS = ("Vex", "Veks", "Rex" ,"Ex", "x")
CHUNK_BYTES = 3200  # 100ms of 16kHz 16-bit mono PCM


def model_home() -> Path:
    return PROJECT_ROOT / "models" / "wake"


def _is_model_installed(directory: Path) -> bool:
    for name, digest in FILES.items():
        path = directory / name
        if not path.is_file() or sha256(path.read_bytes()).hexdigest() != digest:
            return False
    return True


def _extract_archive_bytes(data: bytes, directory: Path) -> None:
    if len(data) > 40_000_000 or sha256(data).hexdigest() != ARCHIVE_HASH:
        raise ValueError("Wake model archive integrity check failed.")
    directory.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=BytesIO(data), mode="r:bz2") as archive:
        for name, digest in FILES.items():
            member = archive.getmember(f"{ARCHIVE}/{name}")
            if not member.isfile() or member.size > 10_000_000:
                raise ValueError(f"Invalid archive member: {name}")
            src = archive.extractfile(member)
            assert src is not None
            content = src.read()
            if sha256(content).hexdigest() != digest:
                raise ValueError(f"Wake model file integrity check failed: {name}")
            tmp = (directory / name).with_suffix(".tmp")
            tmp.write_bytes(content)
            tmp.replace(directory / name)


def ensure_wake_model(local_archive: Path | None = None) -> Path:
    directory = model_home()
    if _is_model_installed(directory):
        return directory

    if local_archive and local_archive.is_file():
        logger.info("Extracting local wake model archive from %s", local_archive)
        _extract_archive_bytes(local_archive.read_bytes(), directory)
        return directory

    url = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/{ARCHIVE}.tar.bz2"
    logger.info("Downloading sherpa-onnx wake model from %s", url)
    with urlopen(url, timeout=60) as response:
        data = response.read(40_000_001)
    _extract_archive_bytes(data, directory)
    return directory


class VexWakeStream:
    """Lightweight per-speaker stream sharing one loaded sherpa-onnx KeywordSpotter."""

    def __init__(self, spotter) -> None:
        self._spotter = spotter
        self.restart()

    def restart(self) -> None:
        self._stream = self._spotter.create_stream()
        self._packets = 0

    def feed(self, pcm_16k_mono: bytes) -> bool:
        """Feed a 100ms (3200-byte) 16kHz 16-bit mono PCM chunk. Returns True on 'Vex' hit."""
        if not pcm_16k_mono:
            return False
        samples = array("h")
        samples.frombytes(pcm_16k_mono)
        if sys.byteorder != "little":
            samples.byteswap()
        self._stream.accept_waveform(16000, [s / 32768.0 for s in samples])
        while self._spotter.is_ready(self._stream):
            self._spotter.decode_stream(self._stream)
            result = self._spotter.keyword_spotter.get_result(self._stream)
            if result.keyword:
                return True
        self._packets += 1
        # Periodically refresh stream every ~60s so decoder state never drifts.
        if self._packets >= 600:
            self.restart()
        return False


class VexWakeWord:
    """Shared sherpa-onnx KeywordSpotter model with lightweight per-speaker streams."""

    def __init__(self, sensitivity: float = 80.0, keywords_score: float = 1.0) -> None:
        if not (0 <= sensitivity <= 100):
            raise ValueError("Wake sensitivity must be between 0 and 100.")
        threshold = 0.45 - 0.004 * sensitivity

        import sherpa_onnx

        directory = ensure_wake_model()
        phrases = [["VEX" if part == "VEKS" else part for part in s.upper().split()] for s in VEX_SPELLINGS]
        requested = {part for phrase in phrases for part in phrase}

        lexicon: dict[str, list[str]] = {}
        for line in (directory / "en.phone").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if parts and parts[0] in requested:
                lexicon.setdefault(parts[0], parts[1:])

        pronunciations = list(
            dict.fromkeys(" ".join(phone for item in phrase for phone in lexicon[item]) for phrase in phrases)
        )
        keyword_file = directory / f"keyword-{uuid4().hex}.txt"
        keyword_file.write_text(
            "".join(phones + " @VEX\n" for phones in pronunciations), encoding="utf-8"
        )
        try:
            self._spotter = sherpa_onnx.KeywordSpotter(
                tokens=str(directory / "tokens.txt"),
                encoder=str(directory / "encoder-epoch-13-avg-2-chunk-8-left-64.int8.onnx"),
                decoder=str(directory / "decoder-epoch-13-avg-2-chunk-8-left-64.onnx"),
                joiner=str(directory / "joiner-epoch-13-avg-2-chunk-8-left-64.int8.onnx"),
                keywords_file=str(keyword_file),
                num_threads=1,
                keywords_score=keywords_score,
                keywords_threshold=threshold,
                num_trailing_blanks=0,
            )
        finally:
            keyword_file.unlink(missing_ok=True)
        self._default_stream = self.create_stream()

    def create_stream(self) -> VexWakeStream:
        return VexWakeStream(self._spotter)

    def restart(self) -> None:
        self._default_stream.restart()

    def feed(self, pcm_16k_mono: bytes) -> bool:
        return self._default_stream.feed(pcm_16k_mono)
