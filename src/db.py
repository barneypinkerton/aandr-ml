import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "data" / "artists.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS artist_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    artist TEXT NOT NULL,
    snapshot_month TEXT NOT NULL,
    country TEXT,
    genres TEXT,
    career_stage TEXT,
    recent_momentum TEXT,
    consistent_growth TEXT,
    synchronous_growth TEXT,
    user_engagement TEXT,
    user_curation TEXT,
    editorial_curation TEXT,
    trigger_cities TEXT,
    international_development TEXT,
    taste_similarity REAL,
    embedded_tracks TEXT,
    itunes_artist_id INTEGER,
    match_status TEXT,
    track_coherence REAL,
    dropped_tracks TEXT,
    UNIQUE(artist, snapshot_month)
);
"""

# Columns added after the original schema; get_connection() adds them to existing databases.
_ADDED_COLUMNS = {
    "itunes_artist_id": "INTEGER",
    "match_status": "TEXT",
    "track_coherence": "REAL",
    "dropped_tracks": "TEXT",
}

_FIELDS = [
    "artist", "snapshot_month", "country", "genres", "career_stage", "recent_momentum",
    "consistent_growth", "synchronous_growth", "user_engagement", "user_curation",
    "editorial_curation", "trigger_cities", "international_development",
    "taste_similarity", "embedded_tracks", *_ADDED_COLUMNS,
]


def get_connection(db_path: Path = DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute(SCHEMA)
    existing = {r[1] for r in conn.execute("PRAGMA table_info(artist_snapshots)")}
    for col, typ in _ADDED_COLUMNS.items():
        if col not in existing:
            conn.execute(f"ALTER TABLE artist_snapshots ADD COLUMN {col} {typ}")
    return conn


def snapshot_row(e: dict, snapshot_month: str) -> dict:
    """Flatten a scored artist (parsed Chartmetric row + match + embedding results) into a DB row."""
    return {
        **{f: e.get(f) for f in _FIELDS},
        "snapshot_month": snapshot_month,
        "genres": ", ".join(e.get("genres", [])),
        "embedded_tracks": "; ".join(e.get("embedded_tracks", [])),
        "dropped_tracks": "; ".join(e.get("dropped_tracks", [])),
    }


def upsert_snapshot(conn: sqlite3.Connection, row: dict) -> None:
    cols = ", ".join(_FIELDS)
    marks = ", ".join("?" for _ in _FIELDS)
    updates = ", ".join(f"{f}=excluded.{f}" for f in _FIELDS if f not in ("artist", "snapshot_month"))
    conn.execute(
        f"INSERT INTO artist_snapshots ({cols}) VALUES ({marks}) "
        f"ON CONFLICT(artist, snapshot_month) DO UPDATE SET {updates}",
        [row.get(f) for f in _FIELDS],
    )


def artist_history(conn: sqlite3.Connection, artist: str) -> list[dict]:
    cur = conn.execute(
        "SELECT * FROM artist_snapshots WHERE artist = ? ORDER BY snapshot_month", (artist,)
    )
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def latest_snapshot(conn: sqlite3.Connection, snapshot_month: str) -> list[dict]:
    cur = conn.execute(
        "SELECT * FROM artist_snapshots WHERE snapshot_month = ? ORDER BY taste_similarity DESC",
        (snapshot_month,),
    )
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]
