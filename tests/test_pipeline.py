"""Offline tests for Apple Music API failure handling, the DB, and scoring writes. No network, no model."""
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
import db
import embed
import apple_music as ip
import score_candidates as sc


# --- Apple Music request failures --------------------------------------------------------------

class FakeResponse:
    def __init__(self, status, payload=None):
        self.status_code, self._payload = status, payload

    @property
    def ok(self):
        return self.status_code < 400

    def json(self):
        if self._payload is None:
            raise ValueError("not JSON")
        return self._payload


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(ip.time, "sleep", lambda s: None)


class FakeSession:
    def __init__(self, responses):
        self.calls = iter(responses)

    def get(self, *a, **kw):
        return next(self.calls)


def _serve(monkeypatch, responses):
    session = FakeSession(responses)
    monkeypatch.setattr(ip, "_auth_session", lambda: session)


@pytest.mark.parametrize("status", [401, 429, 500, 503])
def test_get_gives_up_with_an_error_not_an_empty_result(monkeypatch, no_sleep, status):
    _serve(monkeypatch, [FakeResponse(status)] * 3)
    with pytest.raises(ip.AppleMusicUnavailable):
        ip._get("/catalog/us/search", {"term": "x"}, max_retries=3)


def test_get_retries_then_succeeds(monkeypatch, no_sleep):
    _serve(monkeypatch, [FakeResponse(429), FakeResponse(503), FakeResponse(200, {"results": {}})])
    assert ip._get("/catalog/us/search", {"term": "x"}, max_retries=3) == {"results": {}}


def test_get_not_found_is_an_answer_not_a_retry(monkeypatch, no_sleep):
    _serve(monkeypatch, [FakeResponse(404)])
    assert ip._get("/catalog/us/artists/1/view/latest-release", max_retries=3) == {}


def test_api_errors_are_not_cached(monkeypatch, tmp_path, no_sleep):
    def fake_find(name, **kw):
        if name == "Flaky":
            raise ip.AppleMusicUnavailable("down")
        return ip._result("not_found")

    monkeypatch.setattr(ip, "find_artist_tracks", fake_find)
    cache_path = tmp_path / "cache.json"
    matched = ip.match_artists_multi([{"artist": "Flaky"}, {"artist": "Nobody"}], delay=0, cache_path=cache_path)

    assert [m["match_status"] for m in matched] == ["error", "not_found"]
    assert ip.load_match_cache(cache_path) == {"Nobody": ip._result("not_found")}  # real answers cached


def test_taste_matching_survives_an_outage(monkeypatch, no_sleep):
    def fake_find(name, artist, **kw):
        if artist == "Flaky":
            raise ip.AppleMusicUnavailable("down")
        return {"id": "7", "attributes": {"previews": [{"url": "url"}]}}

    monkeypatch.setattr(ip, "find_song", fake_find)
    matched = ip.match_tracks([{"name": "A", "artist": "Flaky"}, {"name": "B", "artist": "Fine"}], delay=0)
    assert [m["preview_url"] for m in matched] == [None, "url"]


# --- DB --------------------------------------------------------------------------------------

def test_old_database_gains_new_columns(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE artist_snapshots (id INTEGER PRIMARY KEY, artist TEXT, snapshot_month TEXT, "
                 "taste_similarity REAL, UNIQUE(artist, snapshot_month))")
    conn.execute("INSERT INTO artist_snapshots (artist, snapshot_month, taste_similarity) VALUES ('A', '2026-08', 0.5)")
    conn.commit()
    conn.close()

    conn = db.get_connection(path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(artist_snapshots)")}
    assert set(db._ADDED_COLUMNS) <= cols
    assert conn.execute("SELECT taste_similarity FROM artist_snapshots").fetchone() == (0.5,)


def test_upsert_updates_instead_of_duplicating(tmp_path):
    conn = db.get_connection(tmp_path / "a.db")
    db.upsert_snapshot(conn, db.snapshot_row({"artist": "A", "taste_similarity": 0.1}, "2026-12"))
    db.upsert_snapshot(conn, db.snapshot_row({"artist": "A", "taste_similarity": 0.9}, "2026-12"))
    assert conn.execute("SELECT taste_similarity FROM artist_snapshots").fetchall() == [(0.9,)]


# --- scoring writes every artist -------------------------------------------------------------

def test_unscored_artists_are_saved_with_null_similarity(monkeypatch, tmp_path):
    db_path = tmp_path / "artists.db"
    monkeypatch.setattr(sc, "get_connection", lambda: db.get_connection(db_path))

    def fake_embed(artists, cache_dir):
        out = []
        for a in artists:
            emb = np.ones(4, dtype=np.float32) if a["tracks"] else None
            out.append({**a, "embedding": emb, "embedded_tracks": [t["name"] for t in a["tracks"]],
                        "dropped_tracks": [], "track_coherence": None})
        return out

    monkeypatch.setattr(sc, "embed_artists_multi", fake_embed)
    profile = tmp_path / "profile.npz"
    np.savez(profile, centroid=np.ones((1, 4), dtype=np.float32))

    # An earlier run's row for this month must be replaced, not kept alongside.
    conn = db.get_connection(db_path)
    db.upsert_snapshot(conn, db.snapshot_row({"artist": "Stale"}, "2026-12"))
    conn.commit()
    conn.close()

    matched = [
        {"artist": "Scored", "tracks": [{"name": "t1"}], "match_status": "ok"},
        {"artist": "Ghost", "tracks": [], "match_status": "not_found"},
        {"artist": "Flaky", "tracks": [], "match_status": "error"},
    ]
    sc.embed_score_and_save(matched, "2026-12", profile)

    rows = dict(sqlite3.connect(db_path).execute(
        "SELECT artist, taste_similarity FROM artist_snapshots WHERE snapshot_month = '2026-12'").fetchall())
    assert rows.keys() == {"Scored", "Ghost", "Flaky"}
    assert rows["Scored"] == pytest.approx(1.0)
    assert rows["Ghost"] is None and rows["Flaky"] is None


# --- model path ------------------------------------------------------------------------------

def test_model_path_must_be_set(monkeypatch):
    monkeypatch.delenv("EFFNET_MODEL_PATH", raising=False)
    with pytest.raises(RuntimeError, match="isn't set"):
        embed.model_path()


def test_model_path_must_exist(monkeypatch, tmp_path):
    monkeypatch.setenv("EFFNET_MODEL_PATH", str(tmp_path / "missing.pb"))
    with pytest.raises(RuntimeError, match="doesn't exist"):
        embed.model_path()
    (tmp_path / "model.pb").write_bytes(b"x")
    monkeypatch.setenv("EFFNET_MODEL_PATH", str(tmp_path / "model.pb"))
    assert embed.model_path() == tmp_path / "model.pb"
