from dataclasses import asdict, dataclass, fields
import json
from pathlib import Path
from typing import Any, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SETTINGS_FILE = PROJECT_ROOT / "settings.json"

VALID_VOICES = ("Kore", "Puck", "Charon", "Fenrir", "Aoede")
VALID_LANGUAGES = ("tr", "en", "auto")


def _clamp_int(value: Any, lo: int, hi: int, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, parsed))


def _optional_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@dataclass
class GuildSettings:
    voice: str = "Kore"
    language: str = "tr"
    sensitivity: int = 80
    music_volume: int = 40
    ai_volume: int = 140
    chime_volume: int = 100
    tts_volume: int = 100
    panel_channel_id: Optional[int] = None
    panel_message_id: Optional[int] = None
    log_channel_id: Optional[int] = None
    stay_247: bool = False
    last_voice_channel_id: Optional[int] = None

    def __post_init__(self) -> None:
        if self.voice not in VALID_VOICES:
            self.voice = "Kore"
        if self.language not in VALID_LANGUAGES:
            self.language = "tr"
        self.sensitivity = _clamp_int(self.sensitivity, 0, 100, 80)
        self.music_volume = _clamp_int(self.music_volume, 0, 1000, 40)
        self.ai_volume = _clamp_int(self.ai_volume, 0, 1000, 140)
        self.chime_volume = _clamp_int(self.chime_volume, 0, 1000, 100)
        self.tts_volume = _clamp_int(self.tts_volume, 0, 1000, 100)
        self.panel_channel_id = _optional_int(self.panel_channel_id)
        self.panel_message_id = _optional_int(self.panel_message_id)
        self.log_channel_id = _optional_int(self.log_channel_id)
        self.stay_247 = bool(self.stay_247)
        self.last_voice_channel_id = _optional_int(self.last_voice_channel_id)

    @classmethod
    def from_dict(cls, raw: Any) -> "GuildSettings":
        if not isinstance(raw, dict):
            return cls()
        known = {f.name for f in fields(cls)}
        filtered = {k: v for k, v in raw.items() if k in known}
        return cls(**filtered)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SettingsStore:
    """Per-guild persistent settings backed by settings.json."""

    def __init__(self, path: Path = SETTINGS_FILE) -> None:
        self.path = Path(path)
        self._cache: dict[int, GuildSettings] = {}

    def _load_all(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_all(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def get(self, guild_id: int) -> GuildSettings:
        if guild_id not in self._cache:
            raw = self._load_all().get(str(guild_id))
            self._cache[guild_id] = GuildSettings.from_dict(raw)
        return self._cache[guild_id]

    def save(self, guild_id: int, settings: GuildSettings) -> GuildSettings:
        normalized = GuildSettings.from_dict(settings.to_dict())
        data = self._load_all()
        data[str(guild_id)] = normalized.to_dict()
        self._save_all(data)
        self._cache[guild_id] = normalized
        return normalized

    def update(self, guild_id: int, **changes: Any) -> GuildSettings:
        current = self.get(guild_id).to_dict()
        current.update(changes)
        return self.save(guild_id, GuildSettings.from_dict(current))
