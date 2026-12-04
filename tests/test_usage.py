"""Offline contract tests for Antigravity usage parsing and formatting."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import agy_usage
import agy_usage_widget as widget


class UsageTests(unittest.TestCase):
    def test_percent_text_uses_whole_numbers(self):
        cases = [
            (-1, "0%"),
            (0, "0%"),
            (0.04, "<1%"),
            (0.5, "<1%"),
            (0.99, "<1%"),
            (1, "1%"),
            (3.7736, "4%"),
            (12.04, "12%"),
            (38.40444, "38%"),
            (50.0, "50%"),
            (61.59556, "62%"),
            (96.2264, "96%"),
            (99, "99%"),
            (99.4, ">99%"),
            (99.95, ">99%"),
            (100, "100%"),
            (105, "100%"),
        ]
        for raw, expected in cases:
            self.assertEqual(widget.percent_text(raw), expected)

    def test_quota_rows_and_cache_round_trip(self):
        payload = {
            "plan_tier": "Google AI Pro",
            "quota": {
                "gemini-weekly": {"remaining_fraction": 0.962264, "reset_time": "2026-12-06T01:31:01Z"},
                "gemini-5h": {"remaining_fraction": 0.8790561, "reset_time": "2026-11-29T06:31:01Z"},
                "3p-5h": {"remaining_fraction": 0, "reset_time": "2026-11-29T06:56:38Z"},
                "3p-weekly": {"remaining_fraction": 0.5, "reset_time": "2026-12-06T01:56:38Z"},
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "quota.json"
            with patch.object(agy_usage, "CACHE_PATH", cache_path):
                saved = agy_usage.save_usage(payload)
                loaded = agy_usage.load_usage()
                self.assertEqual(saved.plan, "Google AI Pro")
                self.assertEqual(len(loaded.rows), 4)
                self.assertEqual([r.group for r in loaded.rows], [
                    "Gemini", "Gemini", "Third-party models", "Third-party models"
                ])

    def test_third_party_models_expanded_by_default_and_preserves_collapse(self):
        snapshot = agy_usage.Snapshot(
            rows=agy_usage.quota_rows({
                "gemini-weekly": {"remaining_fraction": 0.9},
                "3p-weekly": {"remaining_fraction": 0.5},
            }),
            plan="Google AI Pro",
            checked_at=time.time(),
        )
        with patch.object(widget, "load_usage", return_value=snapshot), \
                patch.object(widget.UsageWindow, "show_all"), \
                patch.object(widget.UsageWindow, "start_fetch"):
            win = widget.UsageWindow(widget.Gtk.Application())
            try:
                self.assertIsNotNone(win.details)
                self.assertTrue(win.details.get_expanded())
                win.details.set_expanded(False)
                win.render()
                self.assertFalse(win.details.get_expanded())
            finally:
                win.destroy()

    def test_widget_renders_whole_number_percentages(self):
        def collect_labels(container):
            labels = []
            for child in container.get_children():
                if isinstance(child, widget.Gtk.Label):
                    labels.append(child.get_text())
                elif hasattr(child, "get_children"):
                    labels.extend(collect_labels(child))
            return labels

        snapshot = agy_usage.Snapshot(
            rows=agy_usage.quota_rows({
                "gemini-weekly": {"remaining_fraction": 0.6159556},
                "gemini-5h": {"remaining_fraction": 0.8790561},
            }),
            plan="Google AI Pro",
            checked_at=time.time(),
        )
        with patch.object(widget, "load_usage", return_value=snapshot), \
                patch.object(widget.UsageWindow, "show_all"), \
                patch.object(widget.UsageWindow, "start_fetch"):
            win = widget.UsageWindow(widget.Gtk.Application())
            try:
                labels = collect_labels(win.limits)
                self.assertIn("38%", labels)
                self.assertIn("62% remaining this week", labels)
                self.assertIn("12% used", labels)
                percent_labels = [text for text in labels if "%" in text]
                self.assertTrue(percent_labels)
                self.assertTrue(all("." not in text for text in percent_labels))
            finally:
                win.destroy()


if __name__ == "__main__":
    unittest.main()
