import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vex.memory import (
    MAX_FACTS,
    add_fact,
    clear_facts,
    format_memory_prompt,
    load_facts,
    remove_fact,
    replace_facts,
)
from vex.settings import GuildSettings, SettingsStore


class TestGuildSettings(unittest.TestCase):
    def test_defaults(self) -> None:
        s = GuildSettings()
        self.assertEqual(s.voice, "Kore")
        self.assertEqual(s.language, "tr")
        self.assertEqual(s.sensitivity, 80)
        self.assertEqual(s.music_volume, 40)
        self.assertEqual(s.ai_volume, 140)
        self.assertEqual(s.chime_volume, 100)
        self.assertEqual(s.tts_volume, 100)
        self.assertIsNone(s.panel_channel_id)
        self.assertIsNone(s.panel_message_id)

    def test_clamping_and_invalid_values(self) -> None:
        s = GuildSettings.from_dict(
            {
                "voice": "InvalidVoice",
                "language": "de",
                "sensitivity": 150,
                "music_volume": -50,
                "ai_volume": 5000,
                "chime_volume": True,
                "tts_volume": "bad",
                "panel_channel_id": "12345",
                "panel_message_id": False,
                "unknown_field": "ignored",
            }
        )
        self.assertEqual(s.voice, "Kore")
        self.assertEqual(s.language, "tr")
        self.assertEqual(s.sensitivity, 100)
        self.assertEqual(s.music_volume, 0)
        self.assertEqual(s.ai_volume, 1000)
        self.assertEqual(s.chime_volume, 100)
        self.assertEqual(s.tts_volume, 100)
        self.assertEqual(s.panel_channel_id, 12345)
        self.assertIsNone(s.panel_message_id)

    def test_store_load_save_update_and_corrupt_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            store = SettingsStore(path)

            default_s = store.get(1001)
            self.assertEqual(default_s.music_volume, 40)

            updated = store.update(
                1001,
                voice="Puck",
                language="en",
                sensitivity=65,
                music_volume=75,
                ai_volume=200,
                panel_channel_id=999,
            )
            self.assertEqual(updated.voice, "Puck")
            self.assertEqual(updated.music_volume, 75)

            # Reload from disk in a fresh store instance
            reloaded = SettingsStore(path).get(1001)
            self.assertEqual(reloaded, updated)

            # Corrupt file falls back to defaults without raising
            path.write_text("{not valid json", encoding="utf-8")
            fallback = SettingsStore(path).get(1001)
            self.assertEqual(fallback, GuildSettings())


class TestMemory(unittest.TestCase):
    def test_add_dedupe_remove_clear_and_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory.json"
            self.assertEqual(load_facts(path), [])
            self.assertEqual(format_memory_prompt(path), "")

            self.assertIn("Empty", add_fact("   ", path))
            self.assertIn("Remembered", add_fact("Call the user Bombo", path))
            self.assertIn("Already", add_fact("call the user bombo", path))
            self.assertEqual(load_facts(path), ["Call the user Bombo"])

            prompt = format_memory_prompt(path)
            self.assertIn("- Call the user Bombo", prompt)

            self.assertIn("Forgot 1", remove_fact("bombo", path))
            self.assertEqual(load_facts(path), [])
            self.assertIn("No saved memory", remove_fact("missing", path))

            for i in range(MAX_FACTS + 5):
                add_fact(f"Fact {i}", path)
            self.assertEqual(len(load_facts(path)), MAX_FACTS)
            self.assertEqual(clear_facts(path), MAX_FACTS)
            self.assertEqual(load_facts(path), [])

            replaced = replace_facts(["Line 1", "  ", "line 1", "Line 2"], path)
            self.assertEqual(replaced, ["Line 1", "Line 2"])
            self.assertEqual(load_facts(path), ["Line 1", "Line 2"])
            self.assertEqual(replace_facts(["   "], path), [])
            self.assertEqual(load_facts(path), [])


if __name__ == "__main__":
    unittest.main()
