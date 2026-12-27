"""Load the December test runs into data/aandr.db as kind="test" runs. No API calls, no credits.

    python src/backfill.py

- 2026-12-16 (indie rock only, IDs bought for everyone) and 2026-12-18 (five genres, the ID rule):
  list rows from the saved raw responses, bought Chartmetric IDs, Apple matches, the songs used and
  their saved embeddings. Artists in both use the 2026-12-18 match.
- The current genre screen, scoring (config.PROFILE_VERSION) and shortlist are then applied. The
  shortlist is "unchecked" (no ID check without credits) and no blind test is built.
- Songs from the 16 Dec run have names but no Apple song IDs (that run didn't store them), and
  dropped songs have no saved embedding; both are kept for the record only.
Safe to re-run: the test runs are deleted and loaded again.
"""
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import chartmetric as cm  # noqa: E402
import config  # noqa: E402
import db  # noqa: E402
from daily import Pipeline  # noqa: E402
from taste import Profiles  # noqa: E402

RAW = config.DATA / "raw" / "chartmetric"
TESTS = config.DATA / "test_runs"
RUNS = {
    "2026-12-16": {"dir": TESTS / "2026-12-16_indie_rock",
                   "raw": ["20261216-165116-f37209", "20261216-171325-3ca2ff", "20261216-171813-36e122"]},
    "2026-12-18": {"dir": TESTS / "2026-12-18_five_genres", "raw": ["20261218-113448-340b33"]},
}
METRIC_BY_SORT = {f"weekly_diff_percent.{f}": k for k, f in cm.GROWTH_METRICS.items()}
TABLES_BY_RUN = ["list_pulls", "list_rows", "pool", "shortlist", "blind_items"]


def _jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.open()] if path.exists() else []


def _sid(v):
    return None if v in (None, "") else str(v)


def clear(conn):
    runs = [r[0] for r in conn.execute("SELECT run_id FROM runs WHERE kind='test'")]
    for t in TABLES_BY_RUN:
        conn.executemany(f"DELETE FROM {t} WHERE run_id=?", [(r,) for r in runs])
    conn.execute("DELETE FROM runs WHERE kind='test'")
    conn.execute("DELETE FROM metrics WHERE date IN (%s)" % ",".join("?" * len(RUNS)), list(RUNS))
    conn.commit()


def load_lists(p: Pipeline, raw_dirs: list[str]) -> int:
    n = 0
    for d in raw_dirs:
        for f in sorted((RAW / p.date / d).glob("*_growth_*.json")):
            rec = json.loads(f.read_text())
            if rec.get("status") != 200:
                continue
            metric = METRIC_BY_SORT[rec["params"]["sortColumn"]]
            obj = rec["body"]["obj"]
            p.store_list(int(rec["params"]["tagId"]), metric, obj["obj"], obj.get("total"),
                         pulled_at=f"{p.date}T00:00:00")
            n += 1
    return n


def load_ids(conn, path: Path, why_default: str) -> int:
    ids = json.loads(path.read_text()) if path.exists() else {}
    for k, v in ids.items():
        conn.execute("INSERT OR REPLACE INTO artist_ids VALUES (?,?,?,?,?,?)",
                     (int(k), _sid(v.get("itunes_artist_id")), _sid(v.get("spotify_artist_id")),
                      None, v.get("why", why_default), v.get("error")))
    conn.commit()
    return len(ids)


def _id_check(conn, cid: int, apple_id, source: str):
    if source == "chartmetric":
        return "match"
    if source == "cm_empty":
        return "cm_empty"
    ids = conn.execute("SELECT itunes_artist_id, error FROM artist_ids WHERE cm_id=?", (cid,)).fetchone()
    if ids is None or ids["error"]:
        return None
    if not ids["itunes_artist_id"]:
        return "cm_none"
    return "match" if ids["itunes_artist_id"] == _sid(apple_id) else None   # differs: re-checked if shown


def insert_match(conn, cid, status, apple_id, apple_artist, store, source, candidates, songs, emb_path, run_id):
    """songs: [(name, apple_song_id, kept, top_styles)]; the saved embeddings are the kept songs, in order."""
    id_source = {"chartmetric": "chartmetric", "cm_empty": "name_search"}.get(source, "name_search" if source else None)
    conn.execute("INSERT OR REPLACE INTO matches VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (cid, status, _sid(apple_id), apple_artist, store, id_source,
                  _id_check(conn, cid, apple_id, source) if source else None, None,
                  db.dumps(candidates), None, run_id))
    conn.execute("DELETE FROM tracks WHERE cm_id=?", (cid,))
    E = list(np.load(emb_path)) if emb_path.exists() else []
    kept_i = 0
    for pos, (name, song_id, kept, styles) in enumerate(songs):
        emb = None
        if kept and kept_i < len(E):
            emb, kept_i = E[kept_i], kept_i + 1
        conn.execute("INSERT INTO tracks (cm_id, apple_song_id, name, storefront, position, active, status, kept, "
                     "embedding, top_styles, embedded_at) VALUES (?,?,?,?,?,1,?,?,?,?,?)",
                     (cid, _sid(song_id), name, store, pos, "ok" if emb is not None else "legacy_no_embedding",
                      int(emb is not None), db.to_blob(emb), db.dumps(styles), None))


def load_matches(conn) -> dict:
    styles = {}
    d18, d16 = RUNS["2026-12-18"]["dir"], RUNS["2026-12-16"]["dir"]
    old = {int(r["cm_id"]): r for r in _jsonl(d16 / "results.jsonl")}
    old_styles = {int(r["cm_id"]): r.get("artist_styles") for r in _jsonl(d16 / "styles.jsonl")}
    seen = set()
    for r in _jsonl(d18 / "results.jsonl"):
        cid = int(r["cm_id"])
        seen.add(cid)
        status = r["match"].replace(" (no Apple ID)", "")
        src = r.get("id_source")
        if src == "dec16 (cached audio)":
            o = old.get(cid, {})
            src = o.get("apple_id_source") or "chartmetric"
            emb = d16 / "embeddings" / f"{cid}.npy"
        else:
            src = {"chartmetric": "chartmetric", "name search": "name_search",
                   "name search (fallback)": "cm_empty"}.get(src, src)
            emb = d18 / "embeddings" / f"{cid}.npy"
        songs = [(s["name"], s.get("track_id"), s.get("kept"), s.get("styles")) for s in r.get("songs") or []]
        insert_match(conn, cid, status, r.get("apple_artist_id"), r.get("apple_artist"), r.get("storefront"),
                     src if status != "in_profile" else None, r.get("candidates"), songs, emb, "test-2026-12-18")
        styles[cid] = r.get("artist_styles")
    for cid, r in old.items():
        if cid in seen:
            continue
        src = {"chartmetric": "chartmetric", "name_search": "name_search"}.get(r.get("apple_id_source"), "name_search")
        songs = ([(n, None, True, None) for n in r.get("tracks") or []]
                 + [(n, None, False, None) for n in r.get("dropped_tracks") or []])
        insert_match(conn, cid, r["match"], r.get("apple_artist_id"), r.get("apple_artist"), r.get("storefront"),
                     src, r.get("candidates"), songs, d16 / "embeddings" / f"{cid}.npy", "test-2026-12-16")
        styles[cid] = old_styles.get(cid)
    conn.commit()
    return styles


def main():
    conn = db.connect(config.DB_PATH)
    clear(conn)
    profiles = Profiles.load(config.PROFILE_VERSION)
    quiet = lambda *a: None  # noqa: E731
    pipes = {d: Pipeline(conn, d, profiles, kind="test", log=quiet, call_log=None) for d in RUNS}
    for d, spec in RUNS.items():
        print(f"{d}: {load_lists(pipes[d], spec['raw'])} growth lists")
    print(f"IDs: {load_ids(conn, RUNS['2026-12-16']['dir'] / 'ids.json', 'all (16 Dec rule)')} (16 Dec), "
          f"{load_ids(conn, RUNS['2026-12-18']['dir'] / 'ids.json', 'unsure')} (18 Dec)")
    styles = load_matches(conn)
    n_emb = conn.execute("SELECT COUNT(*) FROM tracks WHERE status='ok'").fetchone()[0]
    print(f"matches: {conn.execute('SELECT COUNT(*) FROM matches').fetchone()[0]}, songs with embeddings: {n_emb}")
    conn.execute("DELETE FROM scores WHERE profile_version=?", (profiles.version,))  # re-scored below
    for d, p in pipes.items():
        out = p.run(["screen", "score", "shortlist"])
        print(f"{d}: {out['screen']}, scored {out['score']}")
        print(f"   shortlist (unchecked IDs): {out['shortlist']}")
    for cid, st in styles.items():
        if st:
            conn.execute("UPDATE scores SET artist_styles=? WHERE cm_id=? AND (artist_styles IS NULL OR artist_styles='[]')",
                         (db.dumps(st), cid))
    db.load_call_log(conn, cm.read_log(cm.CALL_LOG))
    conn.commit()
    print(f"database: {config.DB_PATH}")


if __name__ == "__main__":
    main()
