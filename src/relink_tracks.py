"""Fill in missing Apple song IDs and preview links for embedded songs (free: Apple Music API only).

The pre-pipeline backfill saved song names and embeddings but not Apple song IDs, so those artists
had nothing to link to in a blind test. This matches each song by title against the artist's top
songs, then a song search limited to the same Apple artist. Unmatched songs are left as they are.

    .venv/bin/python src/relink_tracks.py [--dry-run]
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time

import apple_music as am
import config


def _artist_ids(song: dict) -> set[str]:
    rel = song.get("relationships", {}).get("artists", {}).get("data", [])
    return {str(a.get("id")) for a in rel}


def _pick(songs: list[dict], title: str, artist_id: str, artist: str) -> dict | None:
    for s in songs:
        a = s.get("attributes", {})
        if not am._title_matches(a.get("name", ""), title):
            continue
        ids = _artist_ids(s)
        if (ids and artist_id in ids) or (not ids and am._artist_matches(a.get("artistName", ""), artist)):
            return s
    return None


def relink(conn: sqlite3.Connection, dry_run: bool = False, delay: float = 0.2) -> dict:
    conn.row_factory = sqlite3.Row
    artists = conn.execute(
        "SELECT m.cm_id, m.apple_artist_id, m.apple_artist, m.storefront FROM matches m "
        "WHERE m.apple_artist_id IS NOT NULL AND EXISTS (SELECT 1 FROM tracks t WHERE t.cm_id=m.cm_id "
        "AND t.active=1 AND t.status='ok' AND t.apple_song_id IS NULL)").fetchall()
    out = {"artists": len(artists), "songs_fixed": 0, "songs_left": 0, "artists_now_linked": 0}
    for i, m in enumerate(artists, 1):
        store = m["storefront"] or "US"
        todo = conn.execute("SELECT track_pk, name FROM tracks WHERE cm_id=? AND active=1 AND status='ok' "
                            "AND apple_song_id IS NULL", (m["cm_id"],)).fetchall()
        try:
            top = am.top_songs(m["apple_artist_id"], store)
        except Exception as e:  # one artist's failure never stops the rest
            print(f"   {m['cm_id']}: top songs failed ({e})", file=sys.stderr)
            top = []
        fixed = 0
        for t in todo:
            s = _pick(top, t["name"], str(m["apple_artist_id"]), m["apple_artist"] or "")
            if s is None:
                try:
                    s = _pick(am.search_songs(f"{m['apple_artist'] or ''} {t['name']}", store),
                              t["name"], str(m["apple_artist_id"]), m["apple_artist"] or "")
                except Exception:
                    s = None
                time.sleep(delay)
            if s is None:
                out["songs_left"] += 1
                continue
            fixed += 1
            if not dry_run:
                conn.execute("UPDATE tracks SET apple_song_id=?, preview_url=? WHERE track_pk=?",
                             (str(s["id"]), am._preview(s), t["track_pk"]))
        out["songs_fixed"] += fixed
        out["artists_now_linked"] += int(fixed > 0)
        if not dry_run:
            conn.commit()
        if i % 25 == 0:
            print(f"   relinked {i}/{len(artists)} artists", flush=True)
        time.sleep(delay)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    conn = sqlite3.connect(config.DB_PATH)
    print(relink(conn, dry_run=args.dry_run))
    return 0


if __name__ == "__main__":
    sys.exit(main())
