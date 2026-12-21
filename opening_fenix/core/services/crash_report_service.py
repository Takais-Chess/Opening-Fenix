"""
Pure core logic for detecting real previous crashes (without false positives from power loss,
normal restarts, or Task Manager kills) and tracking user crash-prompt preferences.

Triggers ONLY when actual crash evidence exists:
  1. `crash.log` (written by Python's faulthandler) has new bytes, OR
  2. Windows Event Viewer has a new Application Error (Event ID 1000) for `Opening Fenix.exe`.
"""
import datetime
import json
import os
import subprocess
import sys
from typing import Any, Dict, Optional

from opening_fenix.core import config_service
from opening_fenix.core.logger import logger
from opening_fenix.core.utils import get_user_dir

CFG_PROMPT_ENABLED = "crash_report_prompt_enabled"
CFG_LAST_CRASH_LOG_SIZE = "last_seen_crash_log_size"
CFG_LAST_EVENT_TS = "last_seen_crash_event_ts"


def get_crash_log_path() -> str:
    return os.path.join(get_user_dir(), "crash.log")


def is_crash_prompt_enabled() -> bool:
    try:
        cfg = config_service.load_config()
        return bool(cfg.get(CFG_PROMPT_ENABLED, True))
    except Exception:
        return True


def set_crash_prompt_enabled(enabled: bool) -> None:
    try:
        config_service.update_config({CFG_PROMPT_ENABLED: bool(enabled)})
    except Exception as e:
        logger.debug(f"Could not save {CFG_PROMPT_ENABLED}: {e}")


def query_latest_windows_crash_event(since_iso: Optional[str] = None, timeout: float = 4.0) -> Optional[Dict[str, str]]:
    """
    Returns the newest Windows Application Error (Event ID 1000) for `Opening Fenix.exe`
    newer than `since_iso` (ISO-8601), or None if unavailable / none found.
    Never raises and runs with CREATE_NO_WINDOW so no console flashes.
    """
    if sys.platform != "win32" or "pytest" in sys.modules:
        return None
    try:
        ps_since = ""
        if since_iso:
            # Ensure strictly valid ISO string passed via environment variable (no injection risk)
            datetime.datetime.fromisoformat(since_iso.replace("Z", "+00:00"))
            ps_since = "; StartTime=([datetime]::Parse($env:FENIX_CRASH_SINCE))"
        else:
            ps_since = "; StartTime=(Get-Date).AddDays(-7)"

        script = (
            "$e = Get-WinEvent -FilterHashtable @{LogName='Application'; Id=1000"
            + ps_since
            + "} -ErrorAction SilentlyContinue | "
            "Where-Object { $_.Message -like '*Opening Fenix.exe*' } | "
            "Select-Object -First 1; "
            "if ($e) { "
            "@{ timestamp = $e.TimeCreated.ToUniversalTime().ToString('o'); message = $e.Message } | "
            "ConvertTo-Json -Compress }"
        )
        env = dict(os.environ)
        if since_iso:
            env["FENIX_CRASH_SINCE"] = since_iso
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            creationflags=creationflags,
        )
        out = (proc.stdout or "").strip()
        if not out:
            return None
        payload = json.loads(out)
        if isinstance(payload, dict) and payload.get("timestamp"):
            ts = str(payload["timestamp"])
            if since_iso:
                try:
                    ev_dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
                    prev_dt = datetime.datetime.fromisoformat(since_iso.replace("Z", "+00:00"))
                    if ev_dt.tzinfo is None:
                        ev_dt = ev_dt.replace(tzinfo=datetime.timezone.utc)
                    if prev_dt.tzinfo is None:
                        prev_dt = prev_dt.replace(tzinfo=datetime.timezone.utc)
                    if ev_dt <= prev_dt:
                        return None
                except Exception:
                    pass
            return {
                "timestamp": ts,
                "message": str(payload.get("message") or "")[:2000],
            }
    except Exception as e:
        logger.debug(f"Windows crash event query skipped: {e}")
    return None


def detect_unreported_crash(check_windows_events: bool = True) -> Optional[Dict[str, Any]]:
    """
    Checks whether there is new, unreported crash evidence since the last check.
    Returns a dict describing the crash, or None if clean / opted out.

    On first run (when `last_seen_crash_event_ts` is unset), initializes the baseline timestamp
    to `now` so historical pre-update Event Viewer crashes never trigger a false prompt.
    """
    if not is_crash_prompt_enabled():
        return None

    try:
        cfg = config_service.load_config()
    except Exception:
        cfg = {}

    # 1. Check faulthandler crash.log
    crash_log = get_crash_log_path()
    cur_size = 0
    try:
        if os.path.isfile(crash_log):
            cur_size = os.path.getsize(crash_log)
    except OSError:
        cur_size = 0

    prev_size = int(cfg.get(CFG_LAST_CRASH_LOG_SIZE) or 0)
    # If the file was rotated/truncated below prev_size, treat any non-empty content as new
    has_new_crash_log = cur_size > 0 and (cur_size > prev_size or cur_size < prev_size)

    # 2. Check Windows Event Viewer (only after baseline timestamp has been initialized)
    win_event: Optional[Dict[str, str]] = None
    last_event_ts = cfg.get(CFG_LAST_EVENT_TS)
    if not last_event_ts:
        try:
            config_service.update_config(
                {CFG_LAST_EVENT_TS: datetime.datetime.now(datetime.timezone.utc).isoformat()}
            )
        except Exception:
            pass
    elif check_windows_events and sys.platform == "win32":
        win_event = query_latest_windows_crash_event(since_iso=str(last_event_ts))

    if not has_new_crash_log and win_event is None:
        return None

    return {
        "has_crash_log": has_new_crash_log,
        "crash_log_size": cur_size,
        "windows_event": win_event,
    }


def mark_crash_as_seen(crash_info: Optional[Dict[str, Any]]) -> None:
    """Marks the given crash evidence as seen so the user is never prompted twice for it."""
    updates: Dict[str, Any] = {}
    if crash_info:
        if crash_info.get("crash_log_size") is not None:
            updates[CFG_LAST_CRASH_LOG_SIZE] = int(crash_info["crash_log_size"])
        win_event = crash_info.get("windows_event")
        if isinstance(win_event, dict) and win_event.get("timestamp"):
            updates[CFG_LAST_EVENT_TS] = str(win_event["timestamp"])
    else:
        try:
            p = get_crash_log_path()
            if os.path.isfile(p):
                updates[CFG_LAST_CRASH_LOG_SIZE] = os.path.getsize(p)
        except OSError:
            pass
    if updates:
        try:
            config_service.update_config(updates)
        except Exception as e:
            logger.debug(f"Could not mark crash as seen: {e}")
