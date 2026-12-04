"""Read Antigravity CLI quota from its status line."""

from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import time


AGY = Path.home() / ".local/bin/agy"
CACHE_PATH = Path(os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache") / "agy-usage-widget/quota.json"
T3_USERDATA_DIR = Path(os.getenv("T3_USERDATA_DIR") or Path.home() / ".t3/userdata")
T3_CACHES_DIR = Path(os.getenv("T3_CACHES_DIR") or Path.home() / ".t3/caches")
STRIPPED_ENV_VARS = (
    "GEMINI_HOME",
    "ANTIGRAVITY_APP_DATA_DIR",
    "ANTIGRAVITY_LS_ADDRESS",
    "ANTIGRAVITY_AGENT",
    "ANTIGRAVITY_CONVERSATION_ID",
    "ANTIGRAVITY_TRAJECTORY_ID",
)
FRESH_FOR_SECONDS = 300
WINDOWS = {
    "gemini-5h": ("Gemini", "5-hour"),
    "gemini-weekly": ("Gemini", "Weekly"),
    "3p-5h": ("Third-party models", "5-hour"),
    "3p-weekly": ("Third-party models", "Weekly"),
}


@dataclass(frozen=True)
class Account:
    id: str
    name: str
    token_path: Path | None = None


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


def _t3_token_path(instance_id):
    digest = hashlib.sha256(instance_id.encode("utf-8")).hexdigest()
    return T3_USERDATA_DIR / "providers" / "antigravity" / digest / "antigravity-acp" / "antigravity-oauth-token"


def _cached_display_name(instance_id):
    if not instance_id or "/" in instance_id or "\\" in instance_id:
        return None
    try:
        cached = json.loads((T3_CACHES_DIR / f"{instance_id}.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(cached, dict):
        return None
    name = cached.get("displayName")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return None


def discover_accounts():
    """Return enabled T3 Code Antigravity accounts, or a single default account."""
    provider_instances = {}
    try:
        settings = json.loads((T3_USERDATA_DIR / "settings.json").read_text())
        if isinstance(settings, dict) and isinstance(settings.get("providerInstances"), dict):
            provider_instances = settings["providerInstances"]
    except (OSError, ValueError):
        pass

    accounts = []
    for instance_id, cfg in provider_instances.items():
        if not isinstance(instance_id, str) or not isinstance(cfg, dict):
            continue
        if cfg.get("driver") != "antigravity" or not cfg.get("enabled", True):
            continue
        token_path = _t3_token_path(instance_id)
        if not token_path.is_file():
            continue
        raw_name = cfg.get("displayName")
        name = (raw_name.strip() if isinstance(raw_name, str) else "") or _cached_display_name(instance_id) or instance_id
        accounts.append(Account(id=instance_id, name=name, token_path=token_path))

    if "antigravity" not in provider_instances:
        default_token = _t3_token_path("antigravity")
        if default_token.is_file():
            default_name = _cached_display_name("antigravity") or "Default"
            accounts.insert(0, Account(id="antigravity", name=default_name, token_path=default_token))

    if not accounts:
        return [Account(id="default", name="Antigravity", token_path=None)]
    return accounts


def cache_path_for(account_id=None):
    if not account_id or account_id == "default":
        return CACHE_PATH
    safe_id = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in account_id) or "account"
    return CACHE_PATH.parent / f"quota-{safe_id}.json"


def load_usage(account_id=None):
    try:
        saved = json.loads(cache_path_for(account_id).read_text())
        rows = quota_rows(saved["quota"])
        checked_at = read_number(saved["checked_at"])
        plan = saved.get("plan_tier")
        if rows and checked_at and checked_at <= time.time():
            return Snapshot(rows, plan if isinstance(plan, str) else None, checked_at)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return None


def save_usage(payload, account_id=None):
    rows = quota_rows(payload["quota"])
    if not rows:
        raise UsageUnavailable("No active quota limits reported for this account.")
    snapshot = Snapshot(rows, payload.get("plan_tier"), time.time())
    cache_path = cache_path_for(account_id)
    temp_path = None
    try:
        cache_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=cache_path.parent, delete=False) as cache:
            temp_path = Path(cache.name)
            json.dump({
                "checked_at": snapshot.checked_at,
                "plan_tier": snapshot.plan,
                "quota": payload["quota"],
            }, cache)
        temp_path.replace(cache_path)
    except OSError:
        pass  # A cache write failure does not invalidate the live quota.
    finally:
        if temp_path:
            with suppress(OSError):
                temp_path.unlink(missing_ok=True)
    return snapshot


def fetch_usage(cancel=None, account=None):
    """Start an idle CLI in a private terminal and read its local quota report."""
    if cancel is not None and cancel.is_set():
        raise UsageUnavailable("Quota check canceled.")
    with tempfile.TemporaryDirectory(prefix="agy-quota-") as tmp:
        root = Path(tmp)
        env_args = ["env"]
        for var in STRIPPED_ENV_VARS:
            env_args.extend(["-u", var])
        env_args.append("AGY_CLI_DISABLE_AUTO_UPDATE=true")

        if account is not None and account.token_path is not None:
            fake_home = root / "home"
            cli_dir = fake_home / ".gemini" / "antigravity-cli"
            fake_config = fake_home / ".config"
            try:
                cli_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                fake_config.mkdir(mode=0o700, parents=True, exist_ok=True)
                token_dst = cli_dir / "antigravity-oauth-token"
                shutil.copyfile(account.token_path, token_dst)
                os.chmod(token_dst, 0o600)
            except OSError as error:
                raise UsageUnavailable("Could not read credentials for this account.") from error
            env_args.extend([
                f"HOME={fake_home}",
                f"XDG_CONFIG_HOME={fake_config}",
                "SSH_CONNECTION=127.0.0.1 0 127.0.0.1 0",
                "AGY_ACP_FORCE_FILE_STORAGE=1",
            ])
        else:
            env_args.extend(["-u", "AGY_ACP_FORCE_FILE_STORAGE", "-u", "SSH_CONNECTION", "-u", "SSH_CLIENT", "-u", "SSH_TTY"])

        report = root / "status.jsonl"
        tmux = ["tmux", "-f", "/dev/null", "-S", str(root / "terminal")]
        command = (
            "jq -c 'select((.quota | type == \"object\") and (.quota | length > 0))"
            " | {quota, plan_tier}' >> " + shlex.quote(str(report))
        )
        settings = json.dumps({"statusLine": {"type": "command", "enabled": True, "command": command}})
        try:
            launch = "exec " + shlex.join([*env_args, str(AGY), "--settings", settings])
            subprocess.run(
                [*tmux, "new-session", "-d", "-x", "100", "-y", "30", "-c", tmp, launch],
                check=True, timeout=3, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            deadline = time.monotonic() + 12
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
