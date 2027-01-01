"""Is today's daily run due? Lets launchd check hourly and at login, so a run missed at 8am (Mac shut
down, asleep, or on battery) still happens later the same day. Adapted from discogs-ml's weekly run.

Due means all of:
- it's on or after the start of the study and after DAILY_START (8am);
- today's daily run hasn't finished ("done") or stopped at a credit cap ("stopped": retrying would
  only hit the cap again; re-run it by hand with a higher --max-credits);
- fewer than MAX_ATTEMPTS runs have been started today (a failing run retries, but not forever);
- the Mac is on mains power, or it's after BATTERY_OK_FROM (so a day on battery isn't lost).

Checks that find nothing to do print nothing and change nothing. A run already in progress is left
alone by daily.py's lock.
"""
from __future__ import annotations

import datetime as dt
import json
import subprocess
from pathlib import Path

import config

ATTEMPTS_FILE = config.DATA / "ops" / "catchup.json"


def _hm(s: str) -> dt.time:
    h, m = s.split(":")
    return dt.time(int(h), int(m))


def on_mains_power(runner=subprocess.run) -> bool:
    """True on AC power (and on a Mac with no battery, or if pmset can't be read)."""
    try:
        out = runner(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return True
    return "Battery Power" not in out


def attempts(today: dt.date, path: Path = ATTEMPTS_FILE) -> int:
    try:
        d = json.loads(path.read_text())
    except (OSError, ValueError):
        return 0
    return int(d.get("count", 0)) if d.get("date") == today.isoformat() else 0


def record_attempt(today: dt.date, path: Path = ATTEMPTS_FILE) -> int:
    n = attempts(today, path) + 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"date": today.isoformat(), "count": n}))
    return n


def is_due(conn, now: dt.datetime, on_ac: bool, tried: int, cfg=config) -> tuple[bool, str]:
    """(due?, why). `tried` is how many runs were started today."""
    today = now.date()
    if today.isoformat() < cfg.STUDY_START:
        return False, "before the study"
    if now.time() < _hm(cfg.DAILY_START):
        return False, f"before {cfg.DAILY_START}"
    row = conn.execute("SELECT status FROM runs WHERE run_date=? AND kind='daily'",
                       (today.isoformat(),)).fetchone()
    status = row[0] if row else None
    if status == "done":
        return False, "today's run is done"
    if status == "stopped":
        return False, "today's run stopped at a credit cap (re-run by hand with a higher --max-credits)"
    if tried >= cfg.MAX_ATTEMPTS:
        return False, f"{tried} attempts today already"
    if not on_ac and now.time() < _hm(cfg.BATTERY_OK_FROM):
        return False, f"on battery (runs on battery from {cfg.BATTERY_OK_FROM})"
    return True, "failed earlier, retrying" if status else "not run yet today"
