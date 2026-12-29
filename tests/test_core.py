import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main as app


class TimeParsingTest(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(app.normalize_time_str("7:55"), "07:55")
        self.assertEqual(app.normalize_time_str("13:45"), "13:45")
        self.assertEqual(app.normalize_time_str(" 08:00 "), "08:00")

    def test_invalid(self):
        for bad in ("24:00", "07:60", "7点55", "", None, "abc"):
            self.assertIsNone(app.normalize_time_str(bad), bad)

    def test_validate_entry(self):
        self.assertEqual(app.validate_entry("7:55", " 收语文作业 "), ("07:55", "收语文作业"))
        with self.assertRaises(ValueError):
            app.validate_entry("25:00", "x")
        with self.assertRaises(ValueError):
            app.validate_entry("07:55", "   ")


class ScheduleTest(unittest.TestCase):
    schedules = [
        {"time": "07:55", "text": "语文", "enabled": True},
        {"time": "13:45", "text": "数学", "enabled": True},
        {"time": "18:00", "text": "英语", "enabled": False},
    ]

    def test_next_today(self):
        when, item = app.next_occurrence(self.schedules, datetime(2026, 12, 29, 7, 50))
        self.assertEqual(when, datetime(2026, 12, 29, 7, 55))
        self.assertEqual(item["text"], "语文")

    def test_next_tomorrow_skips_disabled(self):
        when, item = app.next_occurrence(self.schedules, datetime(2026, 12, 29, 14, 0))
        self.assertEqual(when, datetime(2026, 12, 30, 7, 55))
        self.assertEqual(item["text"], "语文")

    def test_next_none(self):
        self.assertIsNone(app.next_occurrence([], datetime(2026, 12, 29, 7, 50)))
        self.assertIsNone(app.next_occurrence(
            [{"time": "07:55", "text": "x", "enabled": False}], datetime(2026, 12, 29, 7, 50)))

    def test_due_once_per_minute(self):
        now = datetime(2026, 12, 29, 7, 55, 30)
        due = app.due_entries(self.schedules, now, set())
        self.assertEqual(len(due), 1)
        fired = {due[0][0]}
        self.assertEqual(app.due_entries(self.schedules, now, fired), [])
        self.assertEqual(app.due_entries(self.schedules, datetime(2026, 12, 29, 7, 56), set()), [])


class ConfigTest(unittest.TestCase):
    def test_merge_defaults_and_clamp(self):
        cfg = app.merge_config({"settings": {"rate": 9999, "volume": -5, "repeat": 0}})
        self.assertEqual(cfg["settings"]["rate"], 320)
        self.assertEqual(cfg["settings"]["volume"], 0)
        self.assertEqual(cfg["settings"]["repeat"], 1)
        self.assertTrue(cfg["schedules"])  # 默认时间表保留

    def test_merge_drops_bad_entries_and_sorts(self):
        cfg = app.merge_config({"schedules": [
            {"time": "13:45", "text": "数学"},
            {"time": "99:99", "text": "坏的"},
            {"time": "7:55", "text": "语文", "enabled": False},
        ]})
        self.assertEqual([s["time"] for s in cfg["schedules"]], ["07:55", "13:45"])
        self.assertFalse(cfg["schedules"][0]["enabled"])

    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            cfg = app.merge_config({"schedules": [{"time": "8:00", "text": "交作业"}]})
            app.save_config(cfg, path)
            loaded = app.load_config(path)
            self.assertEqual(loaded["schedules"][0], {"time": "08:00", "text": "交作业", "enabled": True})

    def test_load_missing_returns_defaults(self):
        cfg = app.load_config("/nonexistent-dir-xyz/config.json")
        self.assertEqual(cfg["schedules"][0]["time"], "07:55")


if __name__ == "__main__":
    unittest.main()
