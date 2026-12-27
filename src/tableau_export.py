"""Tableau extracts for the dashboards (the user builds them in Tableau Desktop/Creator; never Tableau
Public, which would publish Chartmetric data). Written to data/tableau/ after each run, or with

    python src/daily.py export

ops.hyper       runs, api_calls, credits (budgets and the estimated balance)
analysis.hyper  artists, pool_day, metrics, metric_dictionary, blind_results, likes

Blind-test integrity: until config.BLIND_REVEAL_DATE, artists in a study (kind "daily") blind test
are left out of analysis.hyper entirely (no scores, profile, shortlist rank or metrics), so the
dashboards can't tell which emailed artists were flagged. Rehearsal and test artists are already
revealed and stay in. blind_results holds only revealed items.

Scores are for config.PROFILE_VERSION. Chartmetric's lists give current values only (not the 7-day
growth % they rank on), so growth is shown as each artist's rank on each growth list; growth over
time comes from the daily metric snapshots.
"""
import datetime as dt
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import chartmetric as cm  # noqa: E402
import config  # noqa: E402
from db import loads  # noqa: E402

GROWTH_LISTS = list(cm.GROWTH_METRICS)

# Fields the API returns under two names with identical values (checked on every stored row,
# 2026-12-27): the second name is dropped from the extract and listed in the dictionary.
DUPLICATES = {
    "sp_playlist_total_reach": "spotify_playlist_total_reach", "num_sp_playlists": "spotify_playlist_count",
    "num_sp_editorial_playlists": "spotify_ed_playlist_count",
    "sp_editorial_playlist_total_reach": "spotify_ed_playlist_total_reach",
    "de_playlist_total_reach": "deezer_playlist_total_reach", "num_de_playlists": "deezer_playlist_count",
    "de_editorial_playlist_total_reach": "deezer_ed_playlist_total_reach",
    "num_de_editorial_playlists": "deezer_ed_playlist_count",
    "num_am_playlists": "itunes_playlist_count", "num_am_editorial_playlists": "itunes_ed_playlist_count",
    "num_yt_playlists": "youtube_playlist_count", "yt_playlist_total_reach": "youtube_playlist_total_reach",
    "num_yt_editorial_playlists": "youtube_ed_playlist_count",
    "yt_editorial_playlist_total_reach": "youtube_ed_playlist_total_reach",
    "num_az_playlists": "amazon_playlist_count", "num_az_editorial_playlists": "amazon_ed_playlist_count",
    "fs_likes": "facebook_likes", "fs_talks": "facebook_talks",
}

GLOSSARY = "https://learning.chartmetric.com/glossary"
CAREER = "https://hmc.chartmetric.com/chartmetric-artist-career-stage-growth/"

# Our own short wording (Chartmetric's glossary text is theirs and isn't copied into this public
# repo). field: (label, platform, what it counts)
DICTIONARY = {
    "sp_monthly_listeners": ("Spotify monthly listeners", "Spotify", "Unique listeners over the last 28 days"),
    "sp_followers": ("Spotify followers", "Spotify", "Accounts following the artist"),
    "sp_popularity": ("Spotify popularity", "Spotify", "Spotify's own 0-100 popularity index"),
    "sp_followers_to_listeners_ratio": ("Spotify followers / listeners", "Spotify",
                                        "Followers divided by monthly listeners: how well listeners convert to fans"),
    "sp_listeners_to_followers_ratio": ("Spotify listeners / followers", "Spotify", "Monthly listeners divided by followers"),
    "spotify_playlist_count": ("Spotify playlists", "Spotify", "Playlists the artist is currently on"),
    "spotify_playlist_total_reach": ("Spotify playlist reach", "Spotify", "Total followers of those playlists"),
    "spotify_ed_playlist_count": ("Spotify editorial playlists", "Spotify", "Spotify-curated playlists the artist is on"),
    "spotify_ed_playlist_total_reach": ("Spotify editorial reach", "Spotify", "Total followers of those editorial playlists"),
    "itunes_playlist_count": ("Apple Music playlists", "Apple Music", "Playlists the artist is currently on"),
    "itunes_ed_playlist_count": ("Apple Music editorial playlists", "Apple Music", "Apple-curated playlists the artist is on"),
    "deezer_fans": ("Deezer fans", "Deezer", "Accounts following the artist"),
    "deezer_playlist_count": ("Deezer playlists", "Deezer", "Playlists the artist is currently on"),
    "deezer_playlist_total_reach": ("Deezer playlist reach", "Deezer", "Total followers of those playlists"),
    "deezer_ed_playlist_count": ("Deezer editorial playlists", "Deezer", "Deezer-curated playlists the artist is on"),
    "deezer_ed_playlist_total_reach": ("Deezer editorial reach", "Deezer", "Total followers of those editorial playlists"),
    "amazon_playlist_count": ("Amazon Music playlists", "Amazon Music", "Playlists the artist is currently on"),
    "amazon_ed_playlist_count": ("Amazon Music editorial playlists", "Amazon Music", "Amazon-curated playlists the artist is on"),
    "youtube_playlist_count": ("YouTube playlists", "YouTube", "Playlists the artist is currently on"),
    "youtube_playlist_total_reach": ("YouTube playlist reach", "YouTube", "Total followers of those playlists"),
    "youtube_ed_playlist_count": ("YouTube editorial playlists", "YouTube", "YouTube-curated playlists the artist is on"),
    "youtube_ed_playlist_total_reach": ("YouTube editorial reach", "YouTube", "Total followers of those editorial playlists"),
    "ycs_subscribers": ("YouTube subscribers", "YouTube", "Channel subscribers"),
    "ycs_views": ("YouTube channel views", "YouTube", "Lifetime channel views"),
    "youtube_daily_video_views": ("YouTube daily views", "YouTube", "Video views in the latest day"),
    "youtube_monthly_video_views": ("YouTube monthly views", "YouTube", "Video views in the latest month"),
    "tiktok_followers": ("TikTok followers", "TikTok", "Accounts following the artist"),
    "tiktok_likes": ("TikTok likes", "TikTok", "Lifetime likes on the artist's own videos"),
    "tiktok_track_posts": ("TikTok posts using the songs", "TikTok", "Videos made with the artist's tracks"),
    "tiktok_top_video_views": ("TikTok top video views", "TikTok", "Views of the most-viewed video using the artist's tracks"),
    "ins_followers": ("Instagram followers", "Instagram", "Accounts following the artist"),
    "ins_engagement_rate": ("Instagram engagement rate", "Instagram", "Average likes and comments per post relative to followers"),
    "facebook_followers": ("Facebook followers", "Facebook", "Accounts following the page"),
    "facebook_likes": ("Facebook likes", "Facebook", "Page likes"),
    "facebook_talks": ("Facebook talking about", "Facebook", "People interacting with the page recently"),
    "ts_followers": ("X (Twitter) followers", "X / Twitter", "Accounts following the artist"),
    "ts_likes": ("X (Twitter) likes", "X / Twitter", "Likes on the artist's posts"),
    "ts_tweet_count": ("X (Twitter) posts", "X / Twitter", "Posts by the artist"),
    "shazam_count": ("Shazams", "Shazam", "Lifetime Shazam lookups of the artist's songs"),
    "soundcloud_followers": ("SoundCloud followers", "SoundCloud", "Accounts following the artist"),
    "soundcloud_plays": ("SoundCloud plays", "SoundCloud", "Lifetime plays"),
    "pandora_listeners_28_day": ("Pandora listeners (28 days)", "Pandora", "Unique listeners over the last 28 days"),
    "pandora_lifetime_streams": ("Pandora streams", "Pandora", "Lifetime streams"),
    "pandora_lifetime_stations_added": ("Pandora stations", "Pandora", "Lifetime stations created from the artist"),
    "songkick_fans": ("Songkick fans", "Songkick", "Users tracking the artist for gigs"),
    "genius_pageviews": ("Genius page views", "Genius", "Views of the artist's lyrics pages"),
    "ws_views": ("Wikipedia views", "Wikipedia", "Views of the artist's Wikipedia page"),
    "twitch_followers": ("Twitch followers", "Twitch", "Accounts following the channel"),
    "twitch_views": ("Twitch views", "Twitch", "Lifetime channel views"),
    "twitch_weekly_viewer_hours": ("Twitch viewer hours (week)", "Twitch", "Hours watched in the latest week"),
    "twitch_monthly_viewer_hours": ("Twitch viewer hours (month)", "Twitch", "Hours watched in the latest month"),
    "snap_subscribers": ("Snapchat subscribers", "Snapchat", "Subscribers"),
    "anghami_followers": ("Anghami followers", "Anghami", "Accounts following the artist"),
    "anghami_plays": ("Anghami plays", "Anghami", "Lifetime plays"),
    "boomplay_plays": ("Boomplay plays", "Boomplay", "Lifetime plays"),
    "boomplay_favorites": ("Boomplay favourites", "Boomplay", "Times favourited"),
    "boomplay_comments": ("Boomplay comments", "Boomplay", "Comments"),
    "boomplay_shares": ("Boomplay shares", "Boomplay", "Shares"),
    "boomplay_ranking_current": ("Boomplay ranking", "Boomplay", "Current Boomplay chart position (lower is higher)"),
    "line_music_plays": ("LINE MUSIC plays", "LINE MUSIC", "Lifetime plays"),
    "line_music_likes": ("LINE MUSIC likes", "LINE MUSIC", "Likes on songs"),
    "line_music_artist_likes": ("LINE MUSIC artist likes", "LINE MUSIC", "Likes on the artist"),
    "line_music_mv_plays": ("LINE MUSIC video plays", "LINE MUSIC", "Music video plays"),
    "melon_artist_fans": ("Melon fans", "Melon", "Accounts following the artist"),
    "melon_likes": ("Melon likes", "Melon", "Likes on songs"),
    "melon_video_likes": ("Melon video likes", "Melon", "Likes on videos"),
    "melon_video_views": ("Melon video views", "Melon", "Video views"),
    "cm_artist_rank": ("Chartmetric artist rank", "Chartmetric", "Rank among all artists by Chartmetric's overall score (1 = top)"),
    "rank_fb": ("Chartmetric fan-base rank", "Chartmetric", "Rank on long-term, accumulated audience (1 = top)"),
    "rank_eg": ("Chartmetric engagement rank", "Chartmetric", "Rank on recent activity and short-term change (1 = top)"),
    "career_stage_score": ("Career stage (number)", "Chartmetric",
                           "Career stage as a number, from undiscovered (lowest) up to legendary"),
}


def _d(s):
    return dt.date.fromisoformat(s[:10]) if s else None


def _ts(s):
    return dt.datetime.fromisoformat(s) if s else None


def hidden_artists(conn, today: str) -> set[int]:
    """Study artists whose blind-test result must stay hidden on `today`."""
    if today >= config.BLIND_REVEAL_DATE:
        return set()
    return {r[0] for r in conn.execute("SELECT cm_id FROM blind_items WHERE kind='daily'")}


def revealed_kinds(today: str) -> tuple:
    return ("rehearsal", "test", "daily") if today >= config.BLIND_REVEAL_DATE else ("rehearsal", "test")


# --- table builders: (name, [(column, type)], rows) with type in int/float/text/bool/date/ts --------
def ops_tables(conn, budgets: dict, balance: tuple | None, now: dt.datetime):
    q = lambda sql, *a: conn.execute(sql, a).fetchall()  # noqa: E731
    runs = []
    for r in q("SELECT * FROM runs ORDER BY run_date, kind"):
        rid = r["run_id"]
        one = lambda sql: conn.execute(sql, (rid,)).fetchone()[0]  # noqa: E731
        start, end = _ts(r["started_at"]), _ts(r["finished_at"])
        runs.append((rid, _d(r["run_date"]), r["kind"], r["status"], r["step"], start, end,
                     round((end - start).total_seconds() / 60, 1) if start and end else None,
                     r["credits"], r["profile_version"], r["error"],
                     one("SELECT COUNT(*) FROM list_pulls WHERE run_id=? AND error IS NULL"),
                     one("SELECT COUNT(*) FROM pool WHERE run_id=?"),
                     one("SELECT COUNT(*) FROM pool WHERE run_id=? AND passes_screen=1"),
                     one("SELECT COUNT(*) FROM matches WHERE run_id=?"),
                     one("SELECT COUNT(*) FROM tracks t JOIN matches m USING (cm_id) WHERE m.run_id=? AND t.status='ok'"),
                     one("SELECT COUNT(*) FROM shortlist WHERE run_id=?"),
                     one("SELECT COUNT(*) FROM blind_items WHERE run_id=?"),
                     _ts(one("SELECT MIN(sent_at) FROM sent_emails WHERE run_id=? AND kind='blind'")),
                     one("SELECT COUNT(*) FROM ratings JOIN blind_items USING (item_id) WHERE run_id=? AND follow=1")))
    runs_cols = [("run_id", "text"), ("run_date", "date"), ("kind", "text"), ("status", "text"), ("last_step", "text"),
                 ("started_at", "ts"), ("finished_at", "ts"), ("duration_min", "float"), ("credits", "int"),
                 ("profile_version", "text"), ("error", "text"), ("lists_pulled", "int"), ("artists_listed", "int"),
                 ("artists_in_pool", "int"), ("new_artists_matched", "int"), ("songs_embedded", "int"),
                 ("shortlisted", "int"), ("blind_items", "int"), ("email_sent_at", "ts"), ("likes", "int")]
    calls = [(_ts(r["ts"]), _d(r["ts"]), r["run_id"], "chartmetric", r["endpoint"], r["name"], r["status"],
              bool(r["ok"]), r["ms"], r["credits"] or 0, r["attempt"], r["error"])
             for r in q("SELECT * FROM api_calls ORDER BY ts")]
    calls_cols = [("ts", "ts"), ("date", "date"), ("run_id", "text"), ("service", "text"), ("endpoint", "text"),
                  ("call", "text"), ("http_status", "int"), ("ok", "bool"), ("ms", "int"), ("credits", "int"),
                  ("attempt", "int"), ("error", "text")]
    day, month = now.date().isoformat(), now.date().isoformat()[:7]
    used = lambda where, *a: conn.execute(f"SELECT COALESCE(SUM(credits),0) FROM api_calls WHERE {where}", a).fetchone()[0]  # noqa: E731
    bal, bal_at = balance if balance else (None, None)
    since = used("ts > ?", bal_at) if bal_at else None
    credits = [(now, budgets.get("run"), budgets.get("day"), budgets.get("month"), used("substr(ts,1,10)=?", day),
                used("substr(ts,1,7)=?", month), used("1=1"), bal, _ts(bal_at), since,
                bal - since if bal is not None and since is not None else None)]
    credits_cols = [("as_of", "ts"), ("cap_run", "int"), ("cap_day", "int"), ("cap_month", "int"), ("used_today", "int"),
                    ("used_this_month", "int"), ("used_all_time", "int"), ("balance_checked", "int"),
                    ("balance_checked_at", "ts"), ("used_since_check", "int"), ("balance_estimated", "int")]
    return [("runs", runs_cols, runs), ("api_calls", calls_cols, calls), ("credits", credits_cols, credits)]


def analysis_tables(conn, today: str, version: str = None):
    version = version or config.PROFILE_VERSION
    hide = hidden_artists(conn, today)
    q = lambda sql, *a: conn.execute(sql, a).fetchall()  # noqa: E731
    ok = lambda cid: cid not in hide  # noqa: E731

    artists = []
    for r in q("SELECT a.*, m.status AS match_status, m.apple_artist, m.id_check, s.profile, s.score, s.margin, "
               "s.grit, s.alt, s.eso, s.grit_raw, s.alt_raw, s.eso_raw, s.n_tracks, s.coherence, s.artist_styles, "
               "s.sounds_like FROM artists a LEFT JOIN matches m USING (cm_id) "
               "LEFT JOIN scores s ON s.cm_id=a.cm_id AND s.profile_version=?", version):
        if not ok(r["cm_id"]):
            continue
        st = loads(r["artist_styles"]) if r["artist_styles"] else []
        st = [x[0] for x in st] + [None] * 3
        sl = (loads(r["sounds_like"]) if r["sounds_like"] else []) + [None]
        artists.append((r["cm_id"], r["name"], r["country"], r["career_stage"], _d(r["first_seen"]), _d(r["last_seen"]),
                        r["match_status"], r["apple_artist"], r["id_check"], st[0].split("---")[0] if st[0] else None,
                        *[(x.split("---")[1] if x else None) for x in st[:3]], version, r["profile"], r["score"],
                        r["margin"], r["grit"], r["alt"], r["eso"], r["grit_raw"], r["alt_raw"], r["eso_raw"],
                        r["n_tracks"], r["coherence"], sl[0]))
    artists_cols = [("cm_id", "int"), ("artist", "text"), ("country", "text"), ("career_stage", "text"),
                    ("first_seen", "date"), ("last_seen", "date"), ("match_status", "text"), ("apple_artist", "text"),
                    ("id_check", "text"), ("main_sound", "text"), ("style_1", "text"), ("style_2", "text"),
                    ("style_3", "text"), ("profile_version", "text"), ("profile", "text"), ("score", "float"),
                    ("margin", "float"), ("score_grit", "float"), ("score_alt", "float"), ("score_eso", "float"),
                    ("similarity_grit", "float"), ("similarity_alt", "float"), ("similarity_eso", "float"),
                    ("songs_scored", "int"), ("coherence", "float"), ("closest_profile_song", "text")]

    ranks = {}
    for r in q("SELECT run_id, cm_id, metric, MIN(rank) AS rk FROM list_rows GROUP BY run_id, cm_id, metric"):
        ranks.setdefault((r["run_id"], r["cm_id"]), {})[r["metric"]] = r["rk"]
    short = {(r["run_id"], r["cm_id"]): (r["profile"], r["rank"]) for r in q("SELECT * FROM shortlist")}
    pool = []
    for r in q("SELECT p.*, r.run_date, r.kind FROM pool p JOIN runs r USING (run_id) ORDER BY r.run_date"):
        if not ok(r["cm_id"]):
            continue
        rk = ranks.get((r["run_id"], r["cm_id"]), {})
        sp, srank = short.get((r["run_id"], r["cm_id"]), (None, None))
        pool.append((r["run_id"], _d(r["run_date"]), r["kind"], r["cm_id"], bool(r["passes_screen"]), r["career_stage"],
                     r["n_lists"], r["best_rank"], *[rk.get(m) for m in GROWTH_LISTS], srank is not None, sp, srank))
    pool_cols = [("run_id", "text"), ("run_date", "date"), ("kind", "text"), ("cm_id", "int"), ("passes_screen", "bool"),
                 ("career_stage", "text"), ("lists_on", "int"), ("best_rank", "int"),
                 *[(f"rank_{m}", "int") for m in GROWTH_LISTS], ("shortlisted", "bool"), ("shortlist_profile", "text"),
                 ("shortlist_rank", "int")]

    metrics = [(_d(r["date"]), r["cm_id"], r["field"], r["value"])
               for r in q("SELECT * FROM metrics ORDER BY date") if ok(r["cm_id"]) and r["field"] not in DUPLICATES]
    metrics_cols = [("date", "date"), ("cm_id", "int"), ("field", "text"), ("value", "float")]

    stored = {r[0] for r in q("SELECT DISTINCT field FROM metrics")}
    dictionary = []
    for f in sorted(stored | set(DICTIONARY)):
        canon = DUPLICATES.get(f)
        label, platform, what = DICTIONARY.get(canon or f, (f, None, None))
        dictionary.append((f, label, platform, what, canon, canon is None, CAREER if f == "career_stage_score" else GLOSSARY))
    dict_cols = [("field", "text"), ("label", "text"), ("platform", "text"), ("definition", "text"),
                 ("duplicate_of", "text"), ("in_extract", "bool"), ("source", "text")]

    kinds = revealed_kinds(today)
    marks = ",".join("?" * len(kinds))
    blind = []
    for r in q("SELECT b.*, a.name, rt.follow, rt.rating, rt.source, rt.rated_at, "
               "(SELECT MIN(sent_at) FROM sent_emails s WHERE s.run_id=b.run_id AND s.kind='blind') AS sent_at, "
               "r.profile_version FROM blind_items b JOIN runs r USING (run_id) LEFT JOIN artists a USING (cm_id) "
               f"LEFT JOIN ratings rt USING (item_id) WHERE b.kind IN ({marks}) ORDER BY b.run_date, b.position", *kinds):
        sent = _ts(r["sent_at"])
        closed = bool(r["follow"] == 1 or (sent and (dt.datetime.fromisoformat(today) - sent).days >= config.LIKE_WINDOW_DAYS))
        blind.append((r["item_id"], r["run_id"], _d(r["run_date"]), r["kind"], r["position"], r["cm_id"], r["name"],
                      r["grp"], r["profile"], r["profile_version"], sent, bool(r["follow"] == 1), r["rating"], r["source"],
                      _ts(r["rated_at"]) if r["follow"] == 1 else None, closed))
    blind_cols = [("item_id", "text"), ("run_id", "text"), ("run_date", "date"), ("kind", "text"), ("position", "int"),
                  ("cm_id", "int"), ("artist", "text"), ("group", "text"), ("profile", "text"),
                  ("profile_version", "text"), ("emailed_at", "ts"), ("liked", "bool"), ("rating", "int"),
                  ("like_source", "text"), ("liked_at", "ts"), ("result_final", "bool")]

    likes = [(r["name"], r["artist"], _ts(r["added_at"]), _ts(r["first_seen"]))
             for r in q("SELECT * FROM playlist_tracks ORDER BY added_at")]
    likes_cols = [("song", "text"), ("artist", "text"), ("added_to_library_at", "ts"), ("first_seen_in_playlist", "ts")]
    return [("artists", artists_cols, artists), ("pool_day", pool_cols, pool), ("metrics", metrics_cols, metrics),
            ("metric_dictionary", dict_cols, dictionary), ("blind_results", blind_cols, blind), ("likes", likes_cols, likes)]


# --- writing ----------------------------------------------------------------------------------------
def write_hyper(path: Path, tables) -> dict:
    from tableauhyperapi import (Connection, CreateMode, HyperProcess, Inserter, SqlType, TableDefinition,
                                 TableName, Telemetry)
    types = {"int": SqlType.big_int(), "float": SqlType.double(), "text": SqlType.text(), "bool": SqlType.bool(),
             "date": SqlType.date(), "ts": SqlType.timestamp()}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.hyper")
    tmp.unlink(missing_ok=True)
    with HyperProcess(Telemetry.DO_NOT_SEND_USAGE_DATA_TO_TABLEAU, parameters={"log_dir": str(path.parent)}) as hp:
        with Connection(hp.endpoint, str(tmp), CreateMode.CREATE_AND_REPLACE) as c:
            c.catalog.create_schema_if_not_exists("Extract")
            for name, cols, rows in tables:
                t = TableDefinition(TableName("Extract", name),
                                    [TableDefinition.Column(n, types[ty]) for n, ty in cols])
                c.catalog.create_table(t)
                with Inserter(c, t) as ins:
                    ins.add_rows(rows)
                    ins.execute()
    os.replace(tmp, path)  # atomic: an open workbook sees the old or the new file, never half of one
    return {name: len(rows) for name, _, rows in tables}


def balance_from_env() -> tuple | None:
    """(credits, ISO time) from CHARTMETRIC_BALANCE / CHARTMETRIC_BALANCE_AT in .env: the balance last
    read off Chartmetric's dashboard. Credits logged since are subtracted for the estimate."""
    b, at = os.environ.get("CHARTMETRIC_BALANCE"), os.environ.get("CHARTMETRIC_BALANCE_AT")
    return (int(b), at) if b and at else None


def export(conn, out_dir: Path = None, today: str = None, now: dt.datetime = None) -> dict:
    out_dir = Path(out_dir or config.DATA / "tableau")
    now = now or dt.datetime.now().replace(microsecond=0)
    today = today or now.date().isoformat()
    ops = write_hyper(out_dir / "ops.hyper", ops_tables(conn, cm.load_budgets(), balance_from_env(), now))
    ana = write_hyper(out_dir / "analysis.hyper", analysis_tables(conn, today))
    for f in out_dir.glob("hyperd*.log"):
        f.unlink(missing_ok=True)
    return {"ops": ops, "analysis": ana, "hidden_until_reveal": len(hidden_artists(conn, today)), "dir": str(out_dir)}
