"""Read Antigravity CLI quota from its status line."""

from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import time


AGY = Path.home() / ".local/bin/agy"
CACHE_PATH = Path(os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache") / "agy-usage-widget/quota.json"
FRESH_FOR_SECONDS = 300
WINDOWS = {
    "gemini-5h": ("Gemini", "5-hour"),
    "gemini-weekly": ("Gemini", "Weekly"),
    "3p-5h": ("Third-party models", "5-hour"),
    "3p-weekly": ("Third-party models", "Weekly"),
}


@dataclass(frozen=True)
class QuotaRow:
    group: str
    period: str
    fraction: float | None
    amount: float | None
    reset: datetime | None


@dataclass(frozen=True)
class Snapshot:
    rows: list[QuotaRow]
    plan: str | None
    checked_at: float

    @property
    def is_stale(self):
        now = time.time()
        return now - self.checked_at >= FRESH_FOR_SECONDS or any(
            row.reset and row.reset.timestamp() <= now for row in self.rows
        )


def read_number(value):
    if type(value) in (int, float) and math.isfinite(value) and value >= 0:
        return value
    return None


def read_reset(value):
    if not isinstance(value, str):
        return None
    try:
        reset = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if reset.tzinfo and reset > datetime(1970, 1, 1, tzinfo=timezone.utc):
        return reset
    return None


def quota_rows(quota):
    rows = []
    for key in dict.fromkeys((*WINDOWS, *sorted(quota))):
        limit = quota.get(key)
        if not isinstance(limit, dict) or limit.get("disabled"):
            continue
        fraction = read_number(limit.get("remaining_fraction"))
        if fraction is not None and fraction > 1:
            fraction = None
        amount = read_number(limit.get("remaining_amount"))
        if fraction is None and amount is None:
            continue
        group, period = WINDOWS.get(key, ("Other limits", key.replace("-", " ").capitalize()))
        rows.append(QuotaRow(group, period, fraction, amount, read_reset(limit.get("reset_time"))))
    return rows


class UsageUnavailable(Exception):
    """Antigravity CLI did not return quota."""


def load_usage():
    try:
        saved = json.loads(CACHE_PATH.read_text())
        rows = quota_rows(saved["quota"])
        checked_at = read_number(saved["checked_at"])
        plan = saved.get("plan_tier")
        if rows and checked_at and checked_at <= time.time():
            return Snapshot(rows, plan if isinstance(plan, str) else None, checked_at)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return None


def save_usage(payload):
    rows = quota_rows(payload["quota"])
    if not rows:
        raise UsageUnavailable("No active quota limits reported for this account.")
    snapshot = Snapshot(rows, payload.get("plan_tier"), time.time())
    temp_path = None
    try:
        CACHE_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=CACHE_PATH.parent, delete=False) as cache:
            temp_path = Path(cache.name)
            json.dump({
                "checked_at": snapshot.checked_at,
                "plan_tier": snapshot.plan,
                "quota": payload["quota"],
            }, cache)
        temp_path.replace(CACHE_PATH)
    except OSError:
        pass  # A cache write failure does not invalidate the live quota.
    finally:
        if temp_path:
            with suppress(OSError):
                temp_path.unlink(missing_ok=True)
    return snapshot


def fetch_usage(cancel=None):
    """Start an idle CLI in a private terminal and read its local quota report."""
    if cancel is not None and cancel.is_set():
        raise UsageUnavailable("Quota check canceled.")
    with tempfile.TemporaryDirectory(prefix="agy-quota-") as tmp:
        root = Path(tmp)
        report = root / "status.jsonl"
        tmux = ["tmux", "-f", "/dev/null", "-S", str(root / "terminal")]
        command = (
            "jq -c 'select((.quota | type == \"object\") and (.quota | length > 0))"
            " | {quota, plan_tier}' >> " + shlex.quote(str(report))
        )
        settings = json.dumps({"statusLine": {"type": "command", "enabled": True, "command": command}})
        try:
            launch = shlex.join(["exec", str(AGY), "--settings", settings])
            subprocess.run(
                [*tmux, "new-session", "-d", "-x", "100", "-y", "30", "-c", tmp, launch],
                check=True, timeout=3, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            deadline = time.monotonic() + 10
            first_report = None
            while time.monotonic() < deadline:
                if cancel is not None and cancel.is_set():
                    raise UsageUnavailable("Quota check canceled.")
                if report.exists():
                    for line in reversed(report.read_text().splitlines()):
                        try:
                            payload = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if payload.get("plan_tier"):
                            return payload
                        if first_report is None:
                            first_report = time.monotonic()
                        if time.monotonic() - first_report >= 0.6:
                            return payload
                time.sleep(0.1)
        except (OSError, subprocess.SubprocessError) as error:
            raise UsageUnavailable("Could not start Antigravity CLI.") from error
        finally:
            try:
                subprocess.run(
                    [*tmux, "kill-server"], timeout=2,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            except (OSError, subprocess.SubprocessError):
                pass
    raise UsageUnavailable("No quota data received. Open agy to check your sign-in, then refresh.")
