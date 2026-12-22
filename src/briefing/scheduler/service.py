from __future__ import annotations

import os
import re
import subprocess
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ..core.runtime import (
    ROOT,
    load_delivery_config,
    load_edition_config,
    now,
    safe_error,
)
from ..core.store import Store
from ..delivery.channels import resolve_recipients

WEEKDAY_CODES: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_PS_DAYS = {
    "mon": "Monday",
    "tue": "Tuesday",
    "wed": "Wednesday",
    "thu": "Thursday",
    "fri": "Friday",
    "sat": "Saturday",
    "sun": "Sunday",
}
_HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


def _valid_hhmm(val: Any, fallback: str) -> str:
    s = str(val or "").strip()
    return s if _HHMM_RE.fullmatch(s) else fallback


def normalize_schedule(schedule_cfg: dict[str, Any] | None) -> dict[str, Any]:
    raw = schedule_cfg if isinstance(schedule_cfg, dict) else {}
    raw_days = raw.get("weekdays")
    if isinstance(raw_days, list):
        days = [str(d).strip().lower() for d in raw_days if str(d).strip().lower() in WEEKDAY_CODES]
        # preserve canonical weekday ordering without duplicates
        days = [d for d in WEEKDAY_CODES if d in set(days)]
    else:
        days = list(WEEKDAY_CODES)
    return {
        "enabled": bool(raw.get("enabled", False)),
        "wake_time": _valid_hhmm(raw.get("wake_time"), "06:35"),
        "production_time": _valid_hhmm(raw.get("production_time"), "06:40"),
        "delivery_time": _valid_hhmm(raw.get("delivery_time"), "07:30"),
        "retry_until": _valid_hhmm(raw.get("retry_until"), "10:00"),
        "weekdays": days or list(WEEKDAY_CODES),
    }


def is_weekday_enabled(schedule_cfg: dict[str, Any] | None, dt: datetime | None = None) -> bool:
    cfg = normalize_schedule(schedule_cfg)
    cur = dt or now()
    return WEEKDAY_CODES[cur.weekday()] in cfg["weekdays"]


def _combine_time(base_dt: datetime, day_offset: int, hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    target = (base_dt + timedelta(days=day_offset)).replace(hour=h, minute=m, second=0, microsecond=0)
    return target


def compute_next_run(
    schedule_cfg: dict[str, Any] | None,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """Compute next production & delivery timestamps and countdown seconds for UI & diagnostics."""
    cfg = normalize_schedule(schedule_cfg)
    cur = now_dt or now()
    today_code = WEEKDAY_CODES[cur.weekday()]
    today_active = today_code in cfg["weekdays"]

    next_prod: datetime | None = None
    next_deliv: datetime | None = None
    for offset in range(0, 8):
        cand_date = cur + timedelta(days=offset)
        if WEEKDAY_CODES[cand_date.weekday()] not in cfg["weekdays"]:
            continue
        p_dt = _combine_time(cur, offset, cfg["production_time"])
        d_dt = _combine_time(cur, offset, cfg["delivery_time"])
        if next_prod is None and p_dt > cur:
            next_prod = p_dt
        if next_deliv is None and d_dt > cur:
            next_deliv = d_dt
        if next_prod and next_deliv:
            break

    next_action = "disabled"
    countdown = None
    if cfg["enabled"] and next_prod and next_deliv:
        if next_prod <= next_deliv:
            next_action = "production"
            countdown = max(0, int((next_prod - cur).total_seconds()))
        else:
            next_action = "delivery"
            countdown = max(0, int((next_deliv - cur).total_seconds()))

    return {
        **cfg,
        "today_weekday": today_code,
        "today_active": today_active,
        "next_production_at": next_prod.isoformat() if next_prod else None,
        "next_delivery_at": next_deliv.isoformat() if next_deliv else None,
        "next_action": next_action,
        "countdown_seconds": countdown,
    }


def sync_windows_scheduled_task(root: Path, schedule_cfg: dict[str, Any] | None) -> dict[str, Any]:
    """
    Synchronize schedule config to Windows Task Scheduler (\\DailyBriefingV2\\DailyBriefing-Pipeline)
    so automatic delivery still works even when the browser console is closed.
    """
    cfg = normalize_schedule(schedule_cfg)
    task_folder = r"\DailyBriefingV2\\"
    task_name = "DailyBriefing-Pipeline"
    if os.name != "nt":
        return {"ok": False, "enabled": cfg["enabled"], "task_name": task_name, "detail": "windows_only"}

    prod_h, prod_m = map(int, cfg["production_time"].split(":"))
    ret_h, ret_m = map(int, cfg["retry_until"].split(":"))
    duration_min = max(15, (ret_h * 60 + ret_m) - (prod_h * 60 + prod_m))
    ps_days = ",".join(_PS_DAYS[d] for d in cfg["weekdays"] if d in _PS_DAYS)
    all_days = len(cfg["weekdays"]) == 7

    root_str = str(Path(root).resolve()).replace("'", "''")
    if cfg["enabled"]:
        trigger_expr = (
            f"New-ScheduledTaskTrigger -Daily -At '{cfg['production_time']}'"
            if all_days
            else f"New-ScheduledTaskTrigger -Weekly -DaysOfWeek {ps_days} -At '{cfg['production_time']}'"
        )
        script = f"""
$ErrorActionPreference = 'Stop'
$root = '{root_str}'
$python = (Get-Command python.exe -ErrorAction Stop).Source
$pythonw = Join-Path (Split-Path -Parent $python) 'pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonw)) {{ $pythonw = $python }}
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
$action = New-ScheduledTaskAction -Execute $pythonw -Argument ('"' + (Join-Path $root 'run.py') + '" tick') -WorkingDirectory $root
$trigger = {trigger_expr}
$trigger.Repetition = (New-ScheduledTaskTrigger -Once -At '{cfg["production_time"]}' -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Minutes {duration_min})).Repetition
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 15)
Register-ScheduledTask -TaskPath '\\DailyBriefingV2\\' -TaskName '{task_name}' -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Description 'Daily Briefing v4 scheduled pipeline ({cfg["production_time"]} build, {cfg["delivery_time"]} send, cutoff {cfg["retry_until"]}).' -Force | Out-Null
Enable-ScheduledTask -TaskPath '\\DailyBriefingV2\\' -TaskName '{task_name}' | Out-Null
Write-Output 'ENABLED_OK'
"""
    else:
        script = f"""
$ErrorActionPreference = 'Stop'
$t = Get-ScheduledTask -TaskPath '\\DailyBriefingV2\\' -TaskName '{task_name}' -ErrorAction SilentlyContinue
if ($t) {{ Disable-ScheduledTask -InputObject $t | Out-Null; Write-Output 'DISABLED_OK' }}
else {{ Write-Output 'NOT_REGISTERED_OK' }}
"""
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        if proc.returncode == 0:
            return {"ok": True, "enabled": cfg["enabled"], "task_name": task_folder + task_name, "detail": out or "synced"}
        return {"ok": False, "enabled": cfg["enabled"], "task_name": task_folder + task_name, "detail": (err or out or f"rc={proc.returncode}")[:240]}
    except Exception as exc:
        return {"ok": False, "enabled": cfg["enabled"], "task_name": task_folder + task_name, "detail": safe_error(exc)}


class ConsoleHeartbeatScheduler:
    """
    In-console lightweight heartbeat (every 30s) complementing Windows Task Scheduler.
    Shares RunLock + SQLite idempotent receipts so dual triggers never duplicate deliveries.
    """

    def __init__(self, root: Path, jobs: Any, poll_seconds: float = 30.0) -> None:
        self.root = Path(root)
        self.jobs = jobs
        self.poll_seconds = max(5.0, float(poll_seconds))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_attempt: dict[str, datetime] = {}

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="BriefingHeartbeat", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _can_attempt(self, key: str, current: datetime, cooldown_minutes: int = 5) -> bool:
        prev = self._last_attempt.get(key)
        if prev and (current - prev).total_seconds() < cooldown_minutes * 60:
            return False
        self._last_attempt[key] = current
        return True

    def tick_once(self, current: datetime | None = None) -> str | None:
        cur = current or now()
        dcfg = load_delivery_config(self.root)
        sched = normalize_schedule(dcfg.get("schedule"))
        if not sched["enabled"]:
            return None
        if not is_weekday_enabled(sched, cur):
            return None
        hhmm = cur.strftime("%H:%M")
        if hhmm < sched["production_time"] or hhmm >= sched["retry_until"]:
            return None
        snap = self.jobs.snapshot()
        if snap.get("running"):
            return None

        day = cur.date().isoformat()
        ready_path = self.root / f"state/ready/{day}.json"
        if not ready_path.is_file():
            if self._can_attempt(f"{day}:build", cur, cooldown_minutes=5):
                try:
                    self.jobs.start("generate_acceptance", {"force": False, "date": day})
                    return "started_production"
                except Exception:
                    return None
            return None

        if hhmm < sched["delivery_time"]:
            return None
        if dcfg.get("delivery", {}).get("test_mode", True):
            return None

        edition_mode = str(load_edition_config(self.root).get("mode", "personal"))
        with Store(self.root) as store:
            recipients = resolve_recipients(dcfg, store=store, edition_mode=edition_mode)
            if not recipients or store.all_accepted(day, recipients):
                return None

        if self._can_attempt(f"{day}:send", cur, cooldown_minutes=5):
            try:
                self.jobs.start("send_production", {"date": day})
                return "started_delivery"
            except Exception:
                return None
        return None

    def _loop(self) -> None:
        while not self._stop_event.wait(self.poll_seconds):
            try:
                self.tick_once()
            except Exception:
                pass
