"""The local SQLite database (data/aandr.db, gitignored: it holds Chartmetric data).

Everything the daily job learns goes here, keyed by ID, so the February review and the Tableau
extract read one place. It can be rebuilt from the raw responses in data/raw/ plus the saved
embeddings. Tables:

    runs            one row per pipeline run (kind: daily | rehearsal | test)
    genres          Chartmetric genre IDs and names
    list_pulls      each growth list pulled (genre x metric), for resuming without paying twice
    list_rows       every row of every list, raw JSON included
    metrics         long format: (date, artist, field, value), every numeric list-row field
    artists         one row per Chartmetric artist
    pool            each run's candidates: lists they were on, career stage, genre screen result
    artist_ids      Chartmetric get-ids results (bought once per artist)
    matches         the current Apple Music match for each artist, and how its ID was checked
    tracks          Apple songs used per artist, with the embedding and style probabilities
    scores          taste scores per artist per profile version
    shortlist       the daily top N per profile
    blind_items     blind-test items (each artist at most once); `grp` stays hidden until February
    ratings         the user's blind-test ratings
    sent_emails     blind-test, confirmation and failure emails sent (daily_email.py)
    email_replies   rating replies read from the inbox
    api_calls       a copy of the Chartmetric call log (data/ops/chartmetric_calls.jsonl)
    metric_dictionary  what each stored field means (Chartmetric's definitions; filled later)
"""
import datetime as dt
import json
import sqlite3
from pathlib import Path

import numpy as np

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, run_date TEXT NOT NULL, kind TEXT NOT NULL,
    started_at TEXT, finished_at TEXT, status TEXT, step TEXT, profile_version TEXT,
    credits INTEGER DEFAULT 0, error TEXT, notes TEXT,
    UNIQUE (run_date, kind));
CREATE TABLE IF NOT EXISTS genres (tag_id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE IF NOT EXISTS list_pulls (
    run_id TEXT, tag_id INTEGER, metric TEXT, pulled_at TEXT,
    n_rows INTEGER, total INTEGER, error TEXT,
    PRIMARY KEY (run_id, tag_id, metric));
CREATE TABLE IF NOT EXISTS list_rows (
    run_id TEXT, tag_id INTEGER, metric TEXT, rank INTEGER, cm_id INTEGER,
    career_stage TEXT, row_json TEXT,
    PRIMARY KEY (run_id, tag_id, metric, rank));
CREATE INDEX IF NOT EXISTS list_rows_artist ON list_rows (cm_id);
CREATE TABLE IF NOT EXISTS metrics (
    date TEXT, cm_id INTEGER, field TEXT, value REAL,
    PRIMARY KEY (date, cm_id, field));
CREATE INDEX IF NOT EXISTS metrics_artist ON metrics (cm_id, field, date);
CREATE TABLE IF NOT EXISTS artists (
    cm_id INTEGER PRIMARY KEY, name TEXT, country TEXT, career_stage TEXT,
    genres TEXT, top_genre_ids TEXT, first_seen TEXT, last_seen TEXT);
CREATE TABLE IF NOT EXISTS pool (
    run_id TEXT, cm_id INTEGER, n_lists INTEGER, best_rank INTEGER, lists TEXT,
    career_stage TEXT, passes_screen INTEGER,
    PRIMARY KEY (run_id, cm_id));
CREATE TABLE IF NOT EXISTS artist_ids (
    cm_id INTEGER PRIMARY KEY, itunes_artist_id TEXT, spotify_artist_id TEXT,
    fetched_at TEXT, why TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS matches (
    cm_id INTEGER PRIMARY KEY, status TEXT, apple_artist_id TEXT, apple_artist TEXT,
    storefront TEXT, id_source TEXT, id_check TEXT, prev_apple_artist_id TEXT,
    candidates TEXT, matched_at TEXT, run_id TEXT);
CREATE TABLE IF NOT EXISTS tracks (
    track_pk INTEGER PRIMARY KEY AUTOINCREMENT, cm_id INTEGER, apple_song_id TEXT,
    name TEXT, preview_url TEXT, storefront TEXT, position INTEGER,
    active INTEGER DEFAULT 1, status TEXT, kept INTEGER,
    embedding BLOB, style_probs BLOB, top_styles TEXT, embedded_at TEXT);
CREATE INDEX IF NOT EXISTS tracks_artist ON tracks (cm_id, active);
CREATE TABLE IF NOT EXISTS scores (
    cm_id INTEGER, profile_version TEXT, grit REAL, alt REAL, eso REAL,
    profile TEXT, score REAL, margin REAL, sounds_like TEXT, n_tracks INTEGER,
    coherence REAL, artist_styles TEXT, scored_at TEXT,
    grit_raw REAL, alt_raw REAL, eso_raw REAL,
    PRIMARY KEY (cm_id, profile_version));
CREATE TABLE IF NOT EXISTS shortlist (
    run_id TEXT, profile TEXT, rank INTEGER, cm_id INTEGER, score REAL, id_check TEXT,
    PRIMARY KEY (run_id, profile, rank));
CREATE TABLE IF NOT EXISTS blind_items (
    item_id TEXT PRIMARY KEY, run_id TEXT, run_date TEXT, kind TEXT, position INTEGER,
    cm_id INTEGER, grp TEXT, profile TEXT,
    UNIQUE (kind, cm_id));
CREATE TABLE IF NOT EXISTS ratings (
    item_id TEXT PRIMARY KEY, rating INTEGER, follow INTEGER, notes TEXT, rated_at TEXT,
    source TEXT);                       -- 'playlist' (the "new" playlist), 'reply' (email) or 'sheet'
CREATE TABLE IF NOT EXISTS playlist_tracks (   -- every song seen in the "new" playlist
    playlist TEXT, name TEXT, artist TEXT, added_at TEXT, first_seen TEXT,
    PRIMARY KEY (playlist, name, artist, added_at));
CREATE TABLE IF NOT EXISTS api_calls (
    ts TEXT, run_id TEXT, endpoint TEXT, name TEXT, status INTEGER, ok INTEGER,
    ms INTEGER, credits INTEGER, attempt INTEGER, error TEXT);
CREATE TABLE IF NOT EXISTS sent_emails (
    message_id TEXT PRIMARY KEY, run_id TEXT, kind TEXT, sent_at TEXT);
CREATE TABLE IF NOT EXISTS email_replies (
    message_id TEXT PRIMARY KEY, run_id TEXT, read_at TEXT, n_ratings INTEGER, unread TEXT);
CREATE TABLE IF NOT EXISTS metric_dictionary (
    field TEXT PRIMARY KEY, label TEXT, platform TEXT, definition TEXT, source_url TEXT);
"""


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Columns added after the first database was made (CREATE TABLE IF NOT EXISTS won't add them).
    grit/alt/eso hold the profile scores (normalised from 2026-12-v3); *_raw the cosine similarities."""
    have = {r[1] for r in conn.execute("PRAGMA table_info(scores)")}
    for col in ("grit_raw", "alt_raw", "eso_raw"):
        if col not in have:
            conn.execute(f"ALTER TABLE scores ADD COLUMN {col} REAL")
    if "source" not in {r[1] for r in conn.execute("PRAGMA table_info(ratings)")}:
        conn.execute("ALTER TABLE ratings ADD COLUMN source TEXT")
    # the likes playlist was renamed "new music" -> "new" (2027-01-01): keep the songs already seen, so
    # they aren't taken as newly added
    conn.execute("UPDATE OR IGNORE playlist_tracks SET playlist='new' WHERE playlist='new music'")
    conn.commit()


def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def to_blob(v) -> bytes | None:
    return None if v is None else np.asarray(v, dtype=np.float32).tobytes()


def from_blob(b) -> np.ndarray | None:
    return None if b is None else np.frombuffer(b, dtype=np.float32)


def dumps(v) -> str | None:
    return None if v is None else json.dumps(v, ensure_ascii=False, default=float)


def loads(s):
    return None if s is None else json.loads(s)


def numeric_fields(row: dict) -> dict[str, float]:
    """The numeric fields of a list row (current values), for the long `metrics` table."""
    out = {}
    for k, v in row.items():
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, (int, float)) and k not in ("cm_artist",):
            out[k] = float(v)
    stage = row.get("career_status") or {}
    if isinstance(stage.get("score"), (int, float)):
        out["career_stage_score"] = float(stage["score"])
    return out


def load_call_log(conn: sqlite3.Connection, entries: list[dict]) -> int:
    """Replace api_calls with the call log's contents (the log file stays the source of truth)."""
    conn.execute("DELETE FROM api_calls")
    conn.executemany(
        "INSERT INTO api_calls VALUES (?,?,?,?,?,?,?,?,?,?)",
        [(e.get("ts"), e.get("run_id"), e.get("endpoint"), e.get("name"), e.get("status"),
          int(bool(e.get("ok"))), e.get("ms"), e.get("credits"), e.get("attempt"), e.get("error"))
         for e in entries])
    conn.commit()
    return len(entries)
