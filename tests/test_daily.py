"""Offline tests for the daily job (src/daily.py): fake Chartmetric, fake Apple Music, fake audio.
Checks the step order, the ID rule, the credit spend, resuming, the shortlist ID check and the blind test."""
import csv
import hashlib
import sys
import types
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
import chartmetric as cm  # noqa: E402
import config  # noqa: E402
import daily  # noqa: E402
import db  # noqa: E402
from taste import Profiles  # noqa: E402

DIM = 6
AXIS = {"grit": 0, "alt": 1, "eso": 2, "pop": 3}
GENRE_IDS = {name: i for i, name in enumerate(cm.POOL_GENRES, 1)}   # indie rock=1 ... indie folk=5
POP = 99


def vec(sound: str, salt: str) -> np.ndarray:
    rng = np.random.default_rng(int(hashlib.sha1(salt.encode()).hexdigest()[:8], 16))
    v = np.zeros(DIM, dtype=np.float32)
    v[AXIS[sound]] = 1.0
    return v + rng.normal(0, 0.05, DIM).astype(np.float32)


def profiles() -> Profiles:
    tracks = {p: [f"Prof{p} - Song {i}" for i in range(3)] for p in ("grit", "alt", "eso")}
    embs = {p: np.array([vec(p, f"prof{p}{i}") for i in range(3)]) for p in tracks}
    return Profiles(tracks, embs, np.zeros(DIM), version="test-v1")


def row(cid, name, genre=1, stage="developing"):
    return {"cm_artist": str(cid), "name": name, "code2": "US", "genres": "indie rock",
            "genre_smart_ordered": [{"1": genre}], "career_status": {"stage": stage},
            "sp_monthly_listeners": 5000 + cid, "ins_followers": None}


class FakeClient:
    def __init__(self, rows, ids):
        self.rows, self.ids = rows, ids
        self.used = {"run": 0, "day": 0, "month": 0}
        self.calls = []

    def _spend(self, what):
        self.calls.append(what)
        self.used["run"] += 1

    def growth_list(self, metric, tag_id=None, limit=100, min_listeners=1000, keep_stages=None):
        self._spend(("list", tag_id, metric))
        rows = self.rows.get((tag_id, metric), [])
        return {"rows": rows, "total": len(rows), "dropped_by_stage": 0}

    def artist_ids(self, cid):
        self._spend(("ids", cid))
        return {"itunes_artist_id": self.ids.get(cid)}

    def genres(self):
        raise AssertionError("genres are seeded in the test")


class FakeApple:
    """by_name: artist name -> (status, apple_id, sound); by_id: apple_id -> (status, sound)."""

    def __init__(self, by_name, by_id):
        self.by_name, self.by_id, self.calls = by_name, by_id, []

    def find_artist_tracks(self, name, n=5, country=None, genres=(), artist_id=None):
        self.calls.append((name, artist_id))
        if artist_id is not None and artist_id in self.by_id:
            status, sound = self.by_id[artist_id]
            return self._res(status, artist_id, name, sound)
        status, aid, sound = self.by_name[name]
        return self._res(status, aid, name, sound)

    @staticmethod
    def _res(status, aid, name, sound):
        tracks = [] if sound is None else [
            {"name": f"{name} {aid} {i}", "track_id": f"{aid}{i}", "preview_url": f"{sound}|{aid}|{i}"} for i in range(3)]
        return {"status": status, "artist_id": aid if status not in ("ambiguous", "not_found") else None,
                "apple_artist": name, "storefront": "US", "tracks": tracks}


class FakeAnalyser:
    def __init__(self):
        self.calls = 0

    def analyse(self, url):
        self.calls += 1
        sound = url.split("|")[0]
        return vec(sound, url), np.ones(4, dtype=np.float32) / 4

    def top_styles(self, probs, k=5):
        return [] if probs is None else [["Rock---Test", 0.25]]


ROWS = {(1, "spotify_listeners"): [
    row(1, "Grit One"), row(2, "Grit Two"), row(3, "Alt Ambiguous"), row(4, "Eso One"),
    row(5, "Pop Act", genre=POP), row(6, "Big Act", stage="mainstream"), row(7, "Profgrit"),
    row(8, "Eso Two"), row(9, "Eso Three"), row(10, "Alt Two"), row(11, "Grit Wrong Id"),
]}
BY_NAME = {"Grit One": ("ok", "a1", "grit"), "Grit Two": ("ok", "a2", "grit"),
           "Alt Ambiguous": ("ambiguous", None, None), "Eso One": ("ok", "a4", "eso"),
           "Eso Two": ("ok", "a8", "eso"), "Eso Three": ("ok", "a9", "eso"), "Alt Two": ("ok", "a10", "alt"),
           "Grit Wrong Id": ("ok", "wrong", "grit")}
BY_ID = {"a3": ("ok", "alt"), "right": ("ok", "alt")}
# Chartmetric's Apple IDs: 11's name match is the wrong artist (CM says "right", which sounds alt).
CM_IDS = {1: "a1", 2: "a2", 3: "a3", 4: "a4", 8: "a8", 9: "a9", 10: "a10", 11: "right"}


@pytest.fixture
def env(tmp_path):
    conn = db.connect(":memory:")
    conn.executemany("INSERT INTO genres VALUES (?,?)", [(i, n) for n, i in GENRE_IDS.items()] + [(POP, "pop")])
    cfg = types.SimpleNamespace(**{k: getattr(config, k) for k in dir(config) if k.isupper()})
    cfg.BLIND_DIR, cfg.SHORTLIST_PER_PROFILE, cfg.BLIND_RANDOM = tmp_path / "blind", 1, 2
    client = FakeClient(ROWS, CM_IDS)
    apple, analyser = FakeApple(BY_NAME, BY_ID), FakeAnalyser()

    def make(date="2027-01-01", credits=True, c=client, log=lambda *a: None, **kw):
        return daily.Pipeline(conn, date, profiles(), client_factory=(lambda run_id: c) if credits else None,
                              apple=apple, analyser=analyser, cfg=cfg, log=log, call_log=None, **kw)
    return types.SimpleNamespace(conn=conn, client=client, apple=apple, analyser=analyser, make=make, cfg=cfg)


def q(conn, sql, *args):
    return conn.execute(sql, args).fetchall()


def test_full_run_screens_matches_scores_and_spends_only_what_the_id_rule_allows(env):
    p = env.make()
    p.run()
    lists = [c for c in env.client.calls if c[0] == "list"]
    assert len(lists) == len(cm.POOL_GENRES) * len(cm.GROWTH_METRICS)        # 25 growth lists
    pool = {r["cm_id"]: r["passes_screen"] for r in q(env.conn, "SELECT * FROM pool")}
    assert pool[5] == 0 and pool[6] == 0            # pop genre; mainstream stage
    assert sum(pool.values()) == 9
    m = {r["cm_id"]: r for r in q(env.conn, "SELECT * FROM matches")}
    assert m[7]["status"] == "in_profile"           # the user's own profile artist is never scored
    assert m[3]["status"] == "ok" and m[3]["id_source"] == "chartmetric"   # ambiguous -> ID bought
    assert ("ids", 3) in env.client.calls
    assert ("ids", 4) not in env.client.calls or 4 in {r["cm_id"] for r in q(env.conn, "SELECT cm_id FROM blind_items")}
    s = {r["cm_id"]: r["profile"] for r in q(env.conn, "SELECT * FROM scores")}
    assert s[1] == "grit" and s[4] == "eso" and s[3] == "alt"
    assert q(env.conn, "SELECT status FROM runs")[0][0] == "done"


def test_shortlist_checks_ids_and_replaces_a_wrong_name_match(env):
    env.make().run()
    sl = {r["profile"]: (r["cm_id"], r["id_check"]) for r in q(env.conn, "SELECT * FROM shortlist")}
    assert all(chk in ("match", "replaced") for _, chk in sl.values())
    m11 = q(env.conn, "SELECT * FROM matches WHERE cm_id=11")[0]
    if ("ids", 11) in env.client.calls:             # reached the grit shortlist check
        assert m11["id_check"] == "replaced" and m11["apple_artist_id"] == "right"
        assert m11["prev_apple_artist_id"] == "wrong"
        assert q(env.conn, "SELECT profile FROM scores WHERE cm_id=11")[0][0] == "alt"   # re-scored
        assert q(env.conn, "SELECT COUNT(*) FROM tracks WHERE cm_id=11 AND active=1")[0][0] == 3


def test_wrong_id_is_caught_when_it_would_top_its_profile(env):
    p = env.make()
    p.run(["pull", "screen", "resolve", "embed", "score"])
    env.conn.execute("UPDATE scores SET score=9 WHERE cm_id=11")   # make the wrong match top grit
    p.shortlist()
    m11 = q(env.conn, "SELECT * FROM matches WHERE cm_id=11")[0]
    assert m11["id_check"] == "replaced"
    grit = q(env.conn, "SELECT cm_id FROM shortlist WHERE profile='grit'")
    assert grit and grit[0][0] != 11


def test_rerun_same_day_spends_nothing_and_redoes_nothing(env):
    env.make().run()
    calls, apple, audio = len(env.client.calls), len(env.apple.calls), env.analyser.calls
    env.make().run()
    assert len(env.client.calls) == calls and len(env.apple.calls) == apple and env.analyser.calls == audio
    assert q(env.conn, "SELECT COUNT(*) FROM runs")[0][0] == 1


def test_no_credits_run_skips_paid_steps_and_marks_shortlist_unchecked(env):
    p = env.make()
    p.run(["pull"])                                  # lists bought once
    env.client.calls.clear()
    free = env.make(credits=False)
    out = free.run(["screen", "resolve", "embed", "score", "shortlist", "blind"])
    assert env.client.calls == []
    assert q(env.conn, "SELECT status FROM matches WHERE cm_id=3")[0][0] == "ambiguous"
    assert "skipped" in out["blind"]
    checks = {r[0] for r in q(env.conn, "SELECT id_check FROM shortlist")}
    assert checks <= {"unchecked", "match", "replaced"}


def test_no_credits_pull_does_not_call_chartmetric(env):
    out = env.make(credits=False).run(["pull"])
    assert env.client.calls == [] and "skipped" in out["pull"]


def test_blind_sheet_hides_group_and_scores_and_ratings_load(env, tmp_path):
    env.make().run()
    items = q(env.conn, "SELECT * FROM blind_items")
    assert sum(r["grp"] == "flagged" for r in items) >= 1 and sum(r["grp"] == "random" for r in items) == 2
    sheet = env.cfg.BLIND_DIR / "daily-2027-01-01.csv"
    text = sheet.read_text()
    assert "flagged" not in text and "random" not in text and "grit" not in text
    assert "https://music.apple.com/us/song/" in text
    rows = list(csv.DictReader(sheet.open()))
    rows[0]["rating_1_to_5"], rows[0]["follow_y_n"] = "4", "y"
    filled = tmp_path / "filled.csv"
    with filled.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    assert daily.import_ratings(env.conn, filled) == 1
    assert tuple(q(env.conn, "SELECT rating, follow FROM ratings")[0]) == (4, 1)


def test_bad_rating_is_refused(env, tmp_path):
    f = tmp_path / "r.csv"
    f.write_text("item_id,artist,songs,rating_1_to_5,follow_y_n,notes\nx-1,A,,7,y,\n")
    with pytest.raises(ValueError):
        daily.import_ratings(env.conn, f)


def test_next_day_reuses_matches_and_never_repeats_shortlist_or_blind_artists(env):
    env.make("2027-01-01").run()
    day1_short = {r[0] for r in q(env.conn, "SELECT cm_id FROM shortlist")}
    day1_blind = {r[0] for r in q(env.conn, "SELECT cm_id FROM blind_items")}
    searched = [c for c in env.apple.calls if c[1] is None]
    env.make("2027-01-02").run()
    lists_day2 = [c for c in env.client.calls if c[0] == "list"]
    assert len(lists_day2) == 2 * 25                 # lists are bought every day
    # artists matched on day 1 aren't name-searched again (day 2 only adds ID checks for newly shown ones)
    assert [c for c in env.apple.calls if c[1] is None] == searched
    day2_short = {r[0] for r in q(env.conn, "SELECT cm_id FROM shortlist WHERE run_id='daily-2027-01-02'")}
    day2_blind = {r[0] for r in q(env.conn, "SELECT cm_id FROM blind_items WHERE run_date='2027-01-02'")}
    assert not (day2_short & day1_short) and not (day2_blind & day1_blind)
    assert q(env.conn, "SELECT COUNT(DISTINCT date) FROM metrics")[0][0] == 2


def test_budget_stop_marks_run_stopped_and_keeps_data(env):
    class Broke(FakeClient):
        def growth_list(self, *a, **k):
            if len(self.calls) == 3:
                raise cm.BudgetExceeded("run budget reached")
            return super().growth_list(*a, **k)
    broke = Broke(ROWS, CM_IDS)
    with pytest.raises(cm.BudgetExceeded):
        env.make(c=broke).run()
    assert q(env.conn, "SELECT status FROM runs")[0][0] == "stopped"
    assert q(env.conn, "SELECT COUNT(*) FROM list_pulls")[0][0] == 3
    env.make().run(["pull"])                         # resume: only the remaining 22 lists
    assert len([c for c in env.client.calls if c[0] == "list"]) == 22


def test_numeric_fields_skip_ids_text_and_nulls():
    out = db.numeric_fields({"cm_artist": "5", "name": "x", "sp_monthly_listeners": 10, "ins_followers": None,
                             "flag": True, "career_status": {"stage": "developing", "score": 3}})
    assert out == {"sp_monthly_listeners": 10.0, "career_stage_score": 3.0}


def test_rescoring_under_a_new_version_keeps_artist_level_styles(env):
    env.make().run(["pull", "screen", "resolve", "embed", "score"])
    env.conn.execute("UPDATE tracks SET style_probs=NULL WHERE cm_id=1")  # like a backfilled test artist
    env.conn.execute("UPDATE scores SET artist_styles=? WHERE cm_id=1", (db.dumps([["Folk---Folk", 0.6]]),))
    p = profiles()
    p.version = "next"
    daily.score_artist(env.conn, p, env.analyser, 1)
    row = q(env.conn, "SELECT artist_styles, grit_raw FROM scores WHERE cm_id=1 AND profile_version='next'")[0]
    assert db.loads(row[0]) == [["Folk---Folk", 0.6]] and row[1] is not None


def _set_sound(conn, cid, sound):
    conn.execute("UPDATE scores SET artist_styles=? WHERE cm_id=?", (db.dumps([[f"{sound}---X", 0.5]]), cid))


def test_folk_is_pushed_down_in_eso_but_used_if_nothing_else(env):
    p = env.make()
    p.run(["pull", "screen", "resolve", "embed", "score"])
    eso = [r[0] for r in q(env.conn, "SELECT cm_id FROM scores WHERE profile='eso' ORDER BY score DESC")]
    assert len(eso) >= 2
    _set_sound(env.conn, eso[0], "Folk, World, & Country")
    p.shortlist()
    assert q(env.conn, "SELECT cm_id FROM shortlist WHERE profile='eso'")[0][0] == eso[1]
    # with every other eso artist excluded, the folk one is still picked
    env.conn.execute("DELETE FROM shortlist")
    for c in eso[1:]:
        _set_sound(env.conn, c, "Folk, World, & Country")
    p.shortlist()
    assert q(env.conn, "SELECT cm_id FROM shortlist WHERE profile='eso'")[0][0] == eso[0]


def test_random_blind_artists_are_rock_sounding_only(env):
    p = env.make()
    p.run(["pull", "screen", "resolve", "embed", "score", "shortlist"])
    listed = {r[0] for r in q(env.conn, "SELECT cm_id FROM shortlist")}
    others = [r[0] for r in q(env.conn, "SELECT cm_id FROM scores WHERE profile IS NOT NULL") if r[0] not in listed]
    rock = others[0]
    for c in others[1:]:
        _set_sound(env.conn, c, "Electronic")
    p.blind()
    assert [r[0] for r in q(env.conn, "SELECT cm_id FROM blind_items WHERE grp='random'")] == [rock]


def test_artists_with_no_song_links_are_never_put_in_a_test(env):
    p = env.make()
    p.run(["pull", "screen", "resolve", "embed", "score", "shortlist"])
    listed = {r[0] for r in q(env.conn, "SELECT cm_id FROM shortlist")}
    others = [r[0] for r in q(env.conn, "SELECT cm_id FROM scores WHERE profile IS NOT NULL") if r[0] not in listed]
    linkless = others[0]
    env.conn.execute("UPDATE tracks SET apple_song_id=NULL, preview_url=NULL WHERE cm_id=?", (linkless,))
    assert not p.showable(linkless) and not p.showable(linkless, require_check=False)
    p.blind()
    assert linkless not in {r[0] for r in q(env.conn, "SELECT cm_id FROM blind_items")}
