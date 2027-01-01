"""The scheduled check: today's daily run happens once, from 8am, even if the Mac was off at 8am."""
import datetime as dt
import sqlite3
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import catchup  # noqa: E402

CFG = types.SimpleNamespace(STUDY_START="2027-01-01", DAILY_START="08:00", BATTERY_OK_FROM="12:00",
                            MAX_ATTEMPTS=3)
DAY = dt.date(2027, 1, 5)


def at(h, m=0, day=DAY):
    return dt.datetime.combine(day, dt.time(h, m))


def conn_with(status=None, kind="daily"):
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE runs (run_id TEXT, run_date TEXT, kind TEXT, status TEXT)")
    if status:
        c.execute("INSERT INTO runs VALUES (?,?,?,?)", (f"{kind}-{DAY}", DAY.isoformat(), kind, status))
    return c


def due(conn, now, on_ac=True, tried=0):
    return catchup.is_due(conn, now, on_ac, tried, CFG)[0]


def test_not_due_before_8am():
    assert not due(conn_with(), at(7, 59))
    assert due(conn_with(), at(8, 0))


def test_missed_8am_runs_at_the_first_check_later_that_day():
    assert due(conn_with(), at(15, 30))
    assert due(conn_with(), at(23, 10))


def test_done_or_stopped_runs_are_not_repeated():
    assert not due(conn_with("done"), at(9))
    assert not due(conn_with("stopped"), at(9))


def test_failed_or_interrupted_runs_retry_up_to_the_limit():
    for status in ("failed", "running"):        # "running" with no live process = cut off (shut down)
        assert due(conn_with(status), at(10), tried=1)
        assert not due(conn_with(status), at(10), tried=3)


def test_a_rehearsal_today_does_not_count_as_the_daily_run():
    assert due(conn_with("done", kind="rehearsal"), at(9))


def test_on_battery_waits_for_mains_power_until_noon():
    assert not due(conn_with(), at(9), on_ac=False)
    assert due(conn_with(), at(12), on_ac=False)


def test_nothing_before_the_study_starts():
    assert not due(conn_with(), at(9, day=dt.date(2026, 12, 31)))


def test_attempts_are_counted_per_day(tmp_path):
    f = tmp_path / "catchup.json"
    assert catchup.attempts(DAY, f) == 0
    catchup.record_attempt(DAY, f)
    assert catchup.record_attempt(DAY, f) == 2
    assert catchup.attempts(DAY + dt.timedelta(days=1), f) == 0


def test_power_source_from_pmset():
    def runner(text):
        return lambda *a, **k: types.SimpleNamespace(stdout=text)
    assert catchup.on_mains_power(runner("Now drawing from 'AC Power'\n"))
    assert not catchup.on_mains_power(runner("Now drawing from 'Battery Power'\n"))

    def broken(*a, **k):
        raise OSError
    assert catchup.on_mains_power(broken)
