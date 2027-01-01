"""Likes from the "new" playlist (src/new_music.py), with a fake Music app."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
import db  # noqa: E402
import new_music  # noqa: E402


def fake_music(rows):
    def runner(script, name):
        if rows is None:
            return "MISSING\n"
        return "".join(f"{n}\t{a}\t{t}\n" for n, a, t in rows)
    return runner


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    c.executemany("INSERT INTO artists (cm_id, name) VALUES (?,?)", [(1, "The Hollow Pines"), (2, "Velvet Moth"), (3, "Quiet One")])
    c.executemany("INSERT INTO matches (cm_id, status, apple_artist) VALUES (?,?,?)",
                  [(1, "ok", "Hollow Pines"), (2, "ok", "Velvet Moth"), (3, "ok", "Quiet One")])
    c.executemany("INSERT INTO blind_items VALUES (?,?,?,?,?,?,?,?)", [
        ("r1-1", "rehearsal-2026-12-23", "2026-12-23", "rehearsal", 1, 1, "flagged", "grit"),
        ("r1-2", "rehearsal-2026-12-23", "2026-12-23", "rehearsal", 2, 2, "random", "alt"),
        ("r1-3", "rehearsal-2026-12-23", "2026-12-23", "rehearsal", 3, 3, "random", "eso")])
    c.execute("INSERT INTO sent_emails VALUES ('m1','rehearsal-2026-12-23','blind','2026-12-23T23:16:49')")
    return c


def follows(conn):
    return {r[0]: (r[1], r[2]) for r in conn.execute("SELECT item_id, follow, source FROM ratings")}


def test_song_added_after_the_email_is_a_like_and_names_match_loosely(conn):
    out = new_music.check_playlist(conn, fake_music([
        ("Song A", "Hollow Pines", "2026-12-24T09:00:00"),                  # "The Hollow Pines" in Chartmetric
        ("Song B", "Someone & Velvet Moth", "2026-12-25T10:00:00"),         # a collaboration
        ("Song C", "Not In Any Test", "2026-12-25T10:00:00")]))
    assert out == {"tracks": 3, "new_likes": 2, "added_before_test": 0}
    assert follows(conn) == {"r1-1": (1, "playlist"), "r1-2": (1, "playlist")}
    assert conn.execute("SELECT COUNT(*) FROM playlist_tracks").fetchone()[0] == 3


def test_song_in_the_playlist_before_the_test_was_emailed_does_not_count(conn):
    conn.execute("INSERT INTO playlist_tracks VALUES ('new','Old','Velvet Moth','2026-12-20T09:00:00','2026-12-21T08:00:00')")
    out = new_music.check_playlist(conn, fake_music([("Old", "Velvet Moth", "2026-12-20T09:00:00")]))
    assert out["new_likes"] == 0 and out["added_before_test"] == 1 and follows(conn) == {}


def test_old_library_song_put_in_the_playlist_after_the_test_counts(conn):
    # Music's "date added" is the library date (before the test); the run first sees it now
    out = new_music.check_playlist(conn, fake_music([("Old", "Velvet Moth", "2026-12-20T09:00:00")]))
    assert out["new_likes"] == 1 and follows(conn) == {"r1-2": (1, "playlist")}


def test_reading_again_adds_nothing_and_keeps_reply_ratings(conn):
    conn.execute("INSERT INTO ratings (item_id, rating, follow, notes, rated_at, source) "
                 "VALUES ('r1-1', 4, NULL, 'riffs', 'x', 'reply')")
    rows = [("Song A", "Hollow Pines", "2026-12-24T09:00:00")]
    assert new_music.check_playlist(conn, fake_music(rows))["new_likes"] == 1
    assert new_music.check_playlist(conn, fake_music(rows))["new_likes"] == 0
    r = conn.execute("SELECT rating, follow, notes, source FROM ratings WHERE item_id='r1-1'").fetchone()
    assert tuple(r) == (4, 1, "riffs", "reply")


def test_missing_playlist_is_skipped_not_an_error(conn):
    assert "skipped" in new_music.check_playlist(conn, fake_music(None))


def test_playlist_activity_stops_the_missed_days_notice(conn):
    import daily_email as de
    conn.execute("INSERT INTO sent_emails VALUES ('m2','rehearsal-2026-12-24','blind','2026-12-24T15:55:16')")
    assert de.unanswered_streak(conn, "rehearsal") == 2
    new_music.check_playlist(conn, fake_music([("Any", "Not In Any Test", "2026-12-24T18:00:00")]))
    assert de.unanswered_streak(conn, "rehearsal") == 0


def test_songs_seen_under_the_old_playlist_name_are_kept_after_the_rename(conn):
    conn.execute("INSERT INTO playlist_tracks VALUES ('new music','Old','Velvet Moth','2026-12-20T09:00:00','2026-12-21T08:00:00')")
    db._migrate(conn)
    assert [tuple(r) for r in conn.execute("SELECT playlist, first_seen FROM playlist_tracks")] == [("new", "2026-12-21T08:00:00")]
