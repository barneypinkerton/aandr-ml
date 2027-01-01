"""Likes from the user's Apple Music playlist "new" (replaces rating by email reply, 2026-12-27; the
playlist was called "new music" until 2027-01-01).

The user adds a song by any artist they like to the playlist. Each daily run (its first step) and
`python src/daily.py likes` read the playlist from the Music app, store every track in
`playlist_tracks`, and record a like (ratings.follow = 1, source 'playlist') for a blind-test artist
when one of their songs entered the playlist AFTER that artist's blind test was emailed. Songs added
earlier, or by artists who were never in a blind test, are stored but count for nothing.

When a song entered the playlist: Music only reports the date it was added to the LIBRARY, so a song
counts if either that date or the time a run first saw it in the playlist (first_seen; the playlist
is read every day) is after the email. A song already in the library before the test, put in the
playlist afterwards, is caught by first_seen.

No like means "not liked" only once the item is old enough (the analysis decides the window): the
playlist can't say "no", so nothing is written for artists that weren't added.

Reading needs the Music app on this Mac (osascript). Under launchd macOS asks once for permission
to control Music; until it's given, the step reports an error and the run carries on.
"""
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import apple_music as am  # noqa: E402
import db  # noqa: E402

PLAYLIST = "new"

_SCRIPT = '''
on run argv
  set pname to item 1 of argv
  tell application "Music"
    if not (exists user playlist pname) then return "MISSING"
    set out to ""
    repeat with t in (tracks of user playlist pname)
      set added to ""
      try
        set added to (date added of t) as «class isot» as string
      end try
      set out to out & (name of t) & tab & (artist of t) & tab & added & linefeed
    end repeat
    return out
  end tell
end run
'''


class PlaylistMissing(Exception):
    pass


def read_playlist(name: str = PLAYLIST, runner=None) -> list[dict]:
    """[{"name", "artist", "added"}] from the Music app. `runner(script, name) -> stdout` for tests."""
    if runner is None:
        def runner(script, pname):
            r = subprocess.run(["osascript", "-", pname], input=script, capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                raise RuntimeError(f"osascript: {r.stderr.strip()[:300]}")
            return r.stdout
    out = runner(_SCRIPT, name)
    if out.strip() == "MISSING":
        raise PlaylistMissing(f'no playlist called "{name}" in Music')
    tracks = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 3 and parts[0].strip() and parts[1].strip():
            tracks.append({"name": parts[0].strip(), "artist": parts[1].strip(), "added": parts[2].strip() or None})
    return tracks


def _keys(artist: str) -> set[str]:
    return {k for a in am._ARTIST_SPLIT_RE.split(artist or "") if (k := am._artist_key(a))}


def record_likes(conn, tracks: list[dict]) -> dict:
    now = db.now()
    for t in tracks:
        conn.execute("INSERT OR IGNORE INTO playlist_tracks (playlist, name, artist, added_at, first_seen) "
                     "VALUES (?,?,?,?,?)", (PLAYLIST, t["name"], t["artist"], t["added"], now))
    # each blind item: the names it may appear under in Music, and when its test was emailed
    items = conn.execute(
        "SELECT b.item_id, b.run_date, a.name, m.apple_artist, r.follow, r.source, "
        "  (SELECT MIN(sent_at) FROM sent_emails s WHERE s.run_id=b.run_id AND s.kind='blind') AS sent_at "
        "FROM blind_items b LEFT JOIN artists a ON a.cm_id=b.cm_id LEFT JOIN matches m ON m.cm_id=b.cm_id "
        "LEFT JOIN ratings r ON r.item_id=b.item_id").fetchall()
    rows = conn.execute("SELECT name, artist, added_at, first_seen FROM playlist_tracks WHERE playlist=?",
                        (PLAYLIST,)).fetchall()
    liked, too_early = [], 0
    for it in items:
        names = _keys(it["name"] or "") | _keys(it["apple_artist"] or "")
        since = it["sent_at"] or it["run_date"]
        hits = [r for r in rows if names & _keys(r["artist"])]
        if not hits:
            continue
        # when each song entered the playlist, as best we can tell (see the module docstring)
        after = [r["added_at"] if r["added_at"] and r["added_at"] >= since else r["first_seen"]
                 for r in hits if (r["added_at"] and r["added_at"] >= since) or r["first_seen"] >= since]
        if not after:
            too_early += 1
            continue
        if it["follow"] == 1:
            continue  # already liked (by playlist or reply)
        first = min(after)
        if conn.execute("UPDATE ratings SET follow=1, source=COALESCE(source,'playlist'), rated_at=? WHERE item_id=?",
                        (first, it["item_id"])).rowcount == 0:
            conn.execute("INSERT INTO ratings (item_id, rating, follow, notes, rated_at, source) VALUES (?,?,?,?,?,?)",
                         (it["item_id"], None, 1, None, first, "playlist"))
        liked.append(it["item_id"])
    conn.commit()
    return {"tracks": len(tracks), "new_likes": len(liked), "added_before_test": too_early}


def check_playlist(conn, runner=None) -> dict:
    try:
        return record_likes(conn, read_playlist(runner=runner))
    except PlaylistMissing as exc:
        return {"skipped": str(exc)}
