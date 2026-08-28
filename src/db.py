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
    UNIQUE(artist, snapshot_month)
);
"""


def get_connection(db_path: Path = DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute(SCHEMA)
    return conn


def upsert_snapshot(conn: sqlite3.Connection, row: dict) -> None:
    conn.execute(
        """
        INSERT INTO artist_snapshots (
            artist, snapshot_month, country, genres, career_stage, recent_momentum,
            consistent_growth, synchronous_growth, user_engagement, user_curation,
            editorial_curation, trigger_cities, international_development,
            taste_similarity, embedded_tracks
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(artist, snapshot_month) DO UPDATE SET
            country=excluded.country, genres=excluded.genres, career_stage=excluded.career_stage,
            recent_momentum=excluded.recent_momentum, consistent_growth=excluded.consistent_growth,
            synchronous_growth=excluded.synchronous_growth, user_engagement=excluded.user_engagement,
            user_curation=excluded.user_curation, editorial_curation=excluded.editorial_curation,
            trigger_cities=excluded.trigger_cities, international_development=excluded.international_development,
            taste_similarity=excluded.taste_similarity, embedded_tracks=excluded.embedded_tracks
        """,
        (
            row["artist"], row["snapshot_month"], row.get("country"), row.get("genres"),
            row.get("career_stage"), row.get("recent_momentum"), row.get("consistent_growth"),
            row.get("synchronous_growth"), row.get("user_engagement"), row.get("user_curation"),
            row.get("editorial_curation"), row.get("trigger_cities"), row.get("international_development"),
            row.get("taste_similarity"), row.get("embedded_tracks"),
        ),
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
