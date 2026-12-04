"""Offline contract tests for Antigravity usage parsing, account discovery, and UI."""
import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import agy_usage
import agy_usage_widget as widget


def collect_labels(container):
    labels = []
    for child in container.get_children():
        if isinstance(child, widget.Gtk.Label):
            labels.append(child.get_text())
        elif hasattr(child, "get_children"):
            labels.extend(collect_labels(child))
    return labels


def make_snapshot(gemini_weekly, third_party_weekly=None, plan="Google AI Pro", checked_at=None):
    quota = {"gemini-weekly": {"remaining_fraction": gemini_weekly}}
    if third_party_weekly is not None:
        quota["3p-weekly"] = {"remaining_fraction": third_party_weekly}
    return agy_usage.Snapshot(
        rows=agy_usage.quota_rows(quota),
        plan=plan,
        checked_at=time.time() if checked_at is None else checked_at,
    )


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
        single_account = [agy_usage.Account(id="default", name="Antigravity")]
        with patch.object(widget, "discover_accounts", return_value=single_account), \
                patch.object(widget, "load_usage", return_value=snapshot), \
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
        snapshot = agy_usage.Snapshot(
            rows=agy_usage.quota_rows({
                "gemini-weekly": {"remaining_fraction": 0.6159556},
                "gemini-5h": {"remaining_fraction": 0.8790561},
            }),
            plan="Google AI Pro",
            checked_at=time.time(),
        )
        single_account = [agy_usage.Account(id="default", name="Antigravity")]
        with patch.object(widget, "discover_accounts", return_value=single_account), \
                patch.object(widget, "load_usage", return_value=snapshot), \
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

    def test_discover_accounts_reads_enabled_t3_antigravity_accounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            userdata = Path(tmp) / "userdata"
            caches = Path(tmp) / "caches"
            userdata.mkdir()
            caches.mkdir()

            def write_token(instance_id):
                digest = hashlib.sha256(instance_id.encode("utf-8")).hexdigest()
                token = userdata / "providers" / "antigravity" / digest / "antigravity-acp" / "antigravity-oauth-token"
                token.parent.mkdir(parents=True)
                token.write_text("{}")
                return token

            token_personal = write_token("antigravity")
            token_work = write_token("antigravity_2")
            write_token("antigravity_disabled")
            write_token("codex_other")

            (userdata / "settings.json").write_text(json.dumps({
                "providerInstances": {
                    "antigravity": {"driver": "antigravity", "displayName": "Personal", "enabled": True},
                    "antigravity_disabled": {"driver": "antigravity", "displayName": "Disabled", "enabled": False},
                    "codex_other": {"driver": "codex", "displayName": "Codex", "enabled": True},
                    "antigravity_missing_token": {"driver": "antigravity", "displayName": "NoToken", "enabled": True},
                    "antigravity_2": {"driver": "antigravity", "displayName": "Work", "enabled": True},
                }
            }))

            with patch.object(agy_usage, "T3_USERDATA_DIR", userdata), \
                    patch.object(agy_usage, "T3_CACHES_DIR", caches):
                accounts = agy_usage.discover_accounts()

            self.assertEqual(accounts, [
                agy_usage.Account(id="antigravity", name="Personal", token_path=token_personal),
                agy_usage.Account(id="antigravity_2", name="Work", token_path=token_work),
            ])

    def test_discover_accounts_falls_back_to_default_without_t3_tokens(self):
        with tempfile.TemporaryDirectory() as tmp:
            userdata = Path(tmp) / "userdata"
            caches = Path(tmp) / "caches"
            userdata.mkdir()
            caches.mkdir()
            with patch.object(agy_usage, "T3_USERDATA_DIR", userdata), \
                    patch.object(agy_usage, "T3_CACHES_DIR", caches):
                accounts = agy_usage.discover_accounts()

            self.assertEqual(accounts, [agy_usage.Account(id="default", name="Antigravity", token_path=None)])

    def test_per_account_cache_paths_are_isolated(self):
        payload_a = {"plan_tier": "Tier A", "quota": {"gemini-weekly": {"remaining_fraction": 0.4}}}
        payload_b = {"plan_tier": "Tier B", "quota": {"gemini-weekly": {"remaining_fraction": 0.85}}}
        with tempfile.TemporaryDirectory() as tmp:
            base_cache = Path(tmp) / "quota.json"
            with patch.object(agy_usage, "CACHE_PATH", base_cache):
                agy_usage.save_usage(payload_a, account_id="acct_a")
                agy_usage.save_usage(payload_b, account_id="acct_b")

                loaded_a = agy_usage.load_usage("acct_a")
                loaded_b = agy_usage.load_usage("acct_b")
                self.assertIsNone(agy_usage.load_usage("default"))
                self.assertEqual(loaded_a.plan, "Tier A")
                self.assertAlmostEqual(loaded_a.rows[0].fraction, 0.4)
                self.assertEqual(loaded_b.plan, "Tier B")
                self.assertAlmostEqual(loaded_b.rows[0].fraction, 0.85)

    def test_multi_account_window_renders_all_accounts_and_independent_state(self):
        acc1 = agy_usage.Account(id="acct_1", name="Personal")
        acc2 = agy_usage.Account(id="acct_2", name="Work")
        snap1 = make_snapshot(0.6, third_party_weekly=0.2)
        snap2 = make_snapshot(0.85, third_party_weekly=0.9)
        snapshots = {"acct_1": snap1, "acct_2": snap2}

        with patch.object(widget, "discover_accounts", return_value=[acc1, acc2]), \
                patch.object(widget, "load_usage", side_effect=snapshots.get), \
                patch.object(widget.UsageWindow, "show_all"), \
                patch.object(widget.UsageWindow, "start_fetch"):
            win = widget.UsageWindow(widget.Gtk.Application())
            try:
                labels = collect_labels(win)
                self.assertIn("Personal", labels)
                self.assertIn("Work", labels)
                self.assertIn("2 accounts", labels)
                self.assertIn("40%", labels)
                self.assertIn("15%", labels)

                self.assertTrue(win.sections[0].details.get_expanded())
                self.assertTrue(win.sections[1].details.get_expanded())
                win.sections[0].details.set_expanded(False)
                win.render()
                self.assertFalse(win.sections[0].details.get_expanded())
                self.assertTrue(win.sections[1].details.get_expanded())

                win.finish_fetch(win.sections[0], None, "Temporary error")
                self.assertEqual(win.sections[0].status.get_text(), "Saved quota · refresh failed")
                self.assertTrue(win.sections[1].status.get_text().startswith("Updated at "))
                self.assertEqual(win.sections[1].snapshot, snap2)
            finally:
                win.destroy()

        with patch.object(widget, "discover_accounts", return_value=[acc1, acc2]), \
                patch.object(widget, "load_usage", side_effect=lambda acct_id: snap2 if acct_id == "acct_2" else None), \
                patch.object(widget.UsageWindow, "show_all"), \
                patch.object(widget.UsageWindow, "start_fetch"):
            win = widget.UsageWindow(widget.Gtk.Application())
            try:
                win.finish_fetch(win.sections[0], None, "No quota data")
                self.assertEqual(win.sections[0].status.get_text(), "Could not update")
                self.assertIn("No quota data", collect_labels(win.sections[0].limits))
                self.assertTrue(win.sections[1].status.get_text().startswith("Updated at "))
                self.assertEqual(win.sections[1].snapshot, snap2)
            finally:
                win.destroy()


if __name__ == "__main__":
    unittest.main()
