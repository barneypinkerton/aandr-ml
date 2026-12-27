"""Tableau extracts: the study's blind-test artists stay hidden until the reveal date."""
import datetime as dt
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
import config  # noqa: E402
import db  # noqa: E402
import tableau_export as te  # noqa: E402

V = config.PROFILE_VERSION


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    c.executemany("INSERT INTO runs (run_id, run_date, kind, status, profile_version) VALUES (?,?,?,?,?)",
                  [("rehearsal-2026-12-24", "2026-12-24", "rehearsal", "done", V),
                   ("daily-2027-01-02", "2027-01-02", "daily", "done", V)])
    c.executemany("INSERT INTO artists (cm_id, name) VALUES (?,?)", [(1, "Shown Rehearsal"), (2, "Study Flagged"),
                                                                   (3, "Study Rank Two"), (4, "Study Random")])
    for cid in (1, 2, 3, 4):
        c.execute("INSERT INTO scores (cm_id, profile_version, profile, score) VALUES (?,?,?,?)", (cid, V, "alt", 1.0))
        c.execute("INSERT INTO metrics VALUES ('2027-01-02', ?, 'sp_monthly_listeners', 100)", (cid,))
        c.execute("INSERT INTO metrics VALUES ('2027-01-02', ?, 'num_sp_playlists', 3)", (cid,))
    for cid, run in ((1, "rehearsal-2026-12-24"), (2, "daily-2027-01-02"), (3, "daily-2027-01-02"), (4, "daily-2027-01-02")):
        c.execute("INSERT INTO pool (run_id, cm_id, passes_screen) VALUES (?,?,1)", (run, cid))
    c.executemany("INSERT INTO shortlist VALUES (?,?,?,?,?,?)", [("daily-2027-01-02", "alt", 1, 2, 1.0, "match"),
                                                                ("daily-2027-01-02", "alt", 2, 3, 0.9, "match")])
    c.executemany("INSERT INTO blind_items VALUES (?,?,?,?,?,?,?,?)", [
        ("r-1", "rehearsal-2026-12-24", "2026-12-24", "rehearsal", 1, 1, "flagged", "alt"),
        ("d-1", "daily-2027-01-02", "2027-01-02", "daily", 1, 2, "flagged", "alt"),
        ("d-2", "daily-2027-01-02", "2027-01-02", "daily", 2, 4, "random", "alt")])
    return c


def table(tables, name):
    cols, rows = next((c, r) for n, c, r in tables if n == name)
    return [dict(zip([x[0] for x in cols], r)) for r in rows]


def test_study_blind_artists_are_left_out_before_the_reveal(conn):
    t = te.analysis_tables(conn, "2027-01-10")
    assert {a["cm_id"] for a in table(t, "artists")} == {1, 3}          # rank 2 was never emailed: shown
    assert {p["cm_id"] for p in table(t, "pool_day")} == {1, 3}
    assert {m["cm_id"] for m in table(t, "metrics")} == {1, 3}
    assert [b["item_id"] for b in table(t, "blind_results")] == ["r-1"]  # rehearsal: already revealed


def test_everything_appears_from_the_reveal_date(conn):
    t = te.analysis_tables(conn, config.BLIND_REVEAL_DATE)
    assert {a["cm_id"] for a in table(t, "artists")} == {1, 2, 3, 4}
    assert {b["item_id"]: b["group"] for b in table(t, "blind_results")} == {"r-1": "flagged", "d-1": "flagged",
                                                                           "d-2": "random"}


def test_duplicate_metric_names_are_dropped_and_documented(conn):
    t = te.analysis_tables(conn, "2027-01-10")
    assert {m["field"] for m in table(t, "metrics")} == {"sp_monthly_listeners"}
    d = {r["field"]: r for r in table(t, "metric_dictionary")}
    assert d["num_sp_playlists"]["duplicate_of"] == "spotify_playlist_count" and not d["num_sp_playlists"]["in_extract"]
    assert d["sp_monthly_listeners"]["definition"]


def test_credit_estimate_subtracts_calls_since_the_balance_check(conn):
    conn.executemany("INSERT INTO api_calls (ts, run_id, endpoint, ok, credits) VALUES (?,?,?,1,?)",
                     [("2026-12-20T10:00:00", "x", "/a", 5), ("2026-12-24T10:00:00", "y", "/a", 7)])
    t = te.ops_tables(conn, {"run": 400, "day": 600, "month": 12000}, (100, "2026-12-22T00:00:00"),
                      dt.datetime(2026, 12, 24, 12))
    c = table(t, "credits")[0]
    assert (c["used_since_check"], c["balance_estimated"], c["used_today"], c["used_all_time"]) == (7, 93, 7, 12)


def test_writes_readable_hyper_files(conn, tmp_path):
    pytest.importorskip("tableauhyperapi")
    out = te.export(conn, tmp_path, today="2027-01-10", now=dt.datetime(2027, 1, 10, 9))
    assert (tmp_path / "ops.hyper").is_file() and (tmp_path / "analysis.hyper").is_file()
    assert out["analysis"]["artists"] == 2 and out["hidden_until_reveal"] == 2
    assert not list(tmp_path.glob("*.tmp.hyper")) and not list(tmp_path.glob("hyperd*.log"))
