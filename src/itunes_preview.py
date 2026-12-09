import json
import re
import time
import unicodedata
from collections import Counter
from pathlib import Path

import requests

SEARCH_URL = "https://itunes.apple.com/search"
LOOKUP_URL = "https://itunes.apple.com/lookup"

# Bump whenever matching logic changes in a way that invalidates previously cached matches.
MATCH_CACHE_VERSION = 2

# Substring title matching is only trusted when the shorter title is at least this long --
# otherwise "100" matches "1000 Nights".
MIN_SUBSTRING_LEN = 5

# Chartmetric exports full country names; the iTunes API wants ISO 3166-1 alpha-2 storefront codes.
COUNTRY_CODES = {
    "united states": "US", "united kingdom": "GB", "canada": "CA", "australia": "AU",
    "ireland": "IE", "new zealand": "NZ", "germany": "DE", "france": "FR", "netherlands": "NL",
    "belgium": "BE", "sweden": "SE", "norway": "NO", "denmark": "DK", "finland": "FI",
    "spain": "ES", "italy": "IT", "portugal": "PT", "japan": "JP", "south korea": "KR",
    "brazil": "BR", "mexico": "MX", "argentina": "AR", "nigeria": "NG", "south africa": "ZA",
    "india": "IN",
}

# Words that mark a non-canonical version when they appear in a title's ()/[] tag or " - " suffix.
_ALT_VERSION_RE = re.compile(
    r"\b(remix|remixed|live|sped up|slowed|reverb|instrumental|karaoke|acapella|a cappella|"
    r"demo|acoustic|radio edit|8d)\b"
)
_ARTIST_SPLIT_RE = re.compile(r"\s*(?:,|&|\bfeat\.?|\bft\.?|\bfeaturing\b)\s*")


def _fold(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "").casefold().strip()


def _normalize(s: str) -> str:
    """Title key: drop ()/[] tags and ' - ...' suffixes, keep letters/digits in any script."""
    s = _fold(s)
    s = re.sub(r"\(.*?\)|\[.*?\]", "", s)
    s = re.sub(r"\s+-\s+.*$", "", s)
    return "".join(c for c in s if c.isalnum())


def _artist_key(s: str) -> str:
    s = _fold(s).replace("&", "and")
    s = re.sub(r"^the\s+", "", s)
    return "".join(c for c in s if c.isalnum())


def _album_key(s: str) -> str:
    return _normalize(re.sub(r"\s+-\s+(single|ep)$", "", _fold(s)))


def _version_tags(title: str) -> str:
    t = _fold(title)
    tags = [a or b for a, b in re.findall(r"\((.*?)\)|\[(.*?)\]", t)]
    suffix = re.search(r"\s+-\s+(.*)$", t)
    if suffix:
        tags.append(suffix.group(1))
    return " ".join(tags)


def _is_alt_version(title: str) -> bool:
    return bool(_ALT_VERSION_RE.search(_version_tags(title)))


def _artist_matches(result_artist: str, query_artist: str) -> bool:
    """Exact (normalized) match, or one side is a single credited artist of the other's
    collaboration ("A" vs "A & B"). Never plain substring: "Ice" must not match "Vanilla Ice"."""
    r, q = _artist_key(result_artist), _artist_key(query_artist)
    if not r or not q:
        return False
    if r == q:
        return True
    r_parts = {_artist_key(p) for p in _ARTIST_SPLIT_RE.split(_fold(result_artist)) if p}
    q_parts = {_artist_key(p) for p in _ARTIST_SPLIT_RE.split(_fold(query_artist)) if p}
    return q in r_parts or r in q_parts


def _title_matches(result_title: str, query_title: str) -> bool:
    r, q = _normalize(result_title), _normalize(query_title)
    if not r or not q:
        return False
    if r == q:
        return True
    shorter, longer = sorted((r, q), key=len)
    return len(shorter) >= MIN_SUBSTRING_LEN and shorter in longer


def _duration_matches(result_ms: int | None, expected_sec: int | None, tolerance_sec: float = 2.5) -> bool:
    if result_ms is None or expected_sec is None:
        return True  # no duration to check against -- fall back to text matching alone
    return abs((result_ms / 1000.0) - expected_sec) <= tolerance_sec


class ITunesUnavailable(Exception):
    """iTunes kept failing (rate limits, server errors, timeouts). Not the same as "no results":
    callers must not cache this as a permanent answer."""


def _get(url: str, params: dict, max_retries: int = 8) -> dict:
    delay = 3.0
    for _ in range(max_retries):
        try:
            resp = requests.get(url, params=params, timeout=10)
        except requests.RequestException:
            time.sleep(delay)
            delay = min(delay * 2, 60.0)
            continue

        if resp.status_code in (429, 403) or resp.status_code >= 500:
            time.sleep(delay)
            delay = min(delay * 2, 60.0)
            continue
        if not resp.ok:
            return {}  # other 4xx: the request itself is bad, and retrying won't change that
        try:
            return resp.json()
        except ValueError:  # iTunes occasionally serves an HTML error page with a 200
            time.sleep(delay)
            delay = min(delay * 2, 60.0)
            continue

    raise ITunesUnavailable(f"gave up after {max_retries} attempts: {params}")


def _search(params: dict, max_retries: int = 8) -> dict:
    return _get(SEARCH_URL, params, max_retries)


def _lookup(params: dict, max_retries: int = 8) -> dict:
    return _get(LOOKUP_URL, params, max_retries)


# --- Taste-profile side: match one known track (from the Apple Music export) -------------------

def find_preview_url(
    track_name: str,
    artist: str,
    duration_sec: int | None = None,
    album: str | None = None,
    year: int | None = None,
) -> str | None:
    """Hard filters: artist, title, duration. Among survivors, rank by exact title, exact artist,
    album, release year, and penalize live/remix/etc. versions the export didn't ask for."""
    data = _search({"term": f"{artist} {track_name}", "media": "music", "entity": "song", "limit": 25})
    wants_alt = _is_alt_version(track_name)

    best, best_score = None, None
    for r in data.get("results", []):
        r_title, r_artist = r.get("trackName", ""), r.get("artistName", "")
        if not (
            r.get("previewUrl")
            and _artist_matches(r_artist, artist)
            and _title_matches(r_title, track_name)
            and _duration_matches(r.get("trackTimeMillis"), duration_sec)
        ):
            continue
        score = 0
        if _normalize(r_title) == _normalize(track_name):
            score += 4
        if _artist_key(r_artist) == _artist_key(artist):
            score += 2
        if album and _album_key(r.get("collectionName", "")) == _album_key(album):
            score += 2
        if year and str(r.get("releaseDate", ""))[:4] == str(year):
            score += 1
        if _is_alt_version(r_title) and not wants_alt:
            score -= 3
        if best_score is None or score > best_score:  # ties keep iTunes' relevance order
            best, best_score = r, score
    return best["previewUrl"] if best else None


def match_tracks(tracks: list[dict], delay: float = 1.0) -> list[dict]:
    matched, failed = [], 0
    for t in tracks:
        try:
            preview_url = find_preview_url(
                t["name"], t["artist"],
                duration_sec=t.get("duration_sec"), album=t.get("album"), year=t.get("year"),
            )
        except ITunesUnavailable as exc:
            print(f"  WARNING: iTunes unavailable for {t['artist']} - {t['name']}: {exc}")
            preview_url, failed = None, failed + 1
        matched.append({**t, "preview_url": preview_url})
        time.sleep(delay)
    if failed:
        print(f"  WARNING: {failed} track(s) skipped because iTunes was unavailable -- re-run to retry them")
    return matched


# --- Candidate side: resolve a Chartmetric artist name to one iTunes artist, then its tracks ----

def _storefronts(country: str | None) -> list[str]:
    c = (country or "").strip()
    code = c.upper() if len(c) == 2 else COUNTRY_CODES.get(_fold(c))
    return [code, "US"] if code and code != "US" else ["US"]


# Apple files some genres under a parent Chartmetric doesn't list (e.g. Apple says "Reggae" where
# Chartmetric says "Dancehall, Soca"). Kept small on purpose: aliases only add evidence for a
# namesake, so over-broad ones would manufacture false confidence.
_GENRE_ALIASES = {
    "reggae": ("dancehall", "soca", "dub", "ska", "lovers rock"),
    "hip-hop/rap": ("rap", "hip hop", "hip-hop", "trap", "drill", "grime"),
    "r&b/soul": ("r&b", "soul"),
    "alternative": ("indie", "post-punk", "shoegaze", "emo"),
    "dance": ("house", "edm", "hardstyle", "trance"),
    "electronic": ("electronica", "idm", "techno", "ambient"),
    "singer/songwriter": ("singer-songwriter", "folk"),
}


def _genre_overlap(itunes_genre: str, cm_genres: list[str]) -> int:
    """How many Chartmetric genres support this iTunes genre. Chartmetric mostly uses Apple's own
    names ("Hip-Hop/Rap", "UK Hip-Hop/Rap"), plus a few aliases for Apple parent genres."""
    g = _fold(itunes_genre)
    if not g:
        return 0
    aliases = _GENRE_ALIASES.get(g, ())
    return sum(
        1 for c in map(_fold, cm_genres)
        if c == g or c.endswith(" " + g) or any(re.search(rf"(^|\s){re.escape(a)}($|\s)", c) for a in aliases)
    )


def _result(status: str, **kw) -> dict:
    return {"status": status, "artist_id": None, "itunes_artist": None,
            "storefront": None, "tracks": [], **kw}


def _candidate_artists(artist: str, store: str, delay: float) -> dict:
    """artistId -> {"name", "genre", "songs"} for every iTunes artist whose normalized name equals
    `artist`. Song search finds the artists that actually have songs (and hands us their tracks);
    artist search catches namesakes song search misses, so ambiguity isn't hidden. Neither alone
    is complete: e.g. "Gooseberry"'s artist search returns only a namesake with no songs."""
    key = _artist_key(artist)
    cands: dict = {}

    data = _search({"term": artist, "media": "music", "entity": "song", "limit": 200, "country": store})
    for r in data.get("results", []):
        if r.get("artistId") and _artist_key(r.get("artistName", "")) == key:
            c = cands.setdefault(r["artistId"], {"name": r["artistName"], "genre": None,
                                                 "song_genres": Counter(), "songs": []})
            c["song_genres"][r.get("primaryGenreName", "")] += 1
            c["songs"].append(r)

    time.sleep(delay)
    data = _search({"term": artist, "entity": "musicArtist", "attribute": "artistTerm",
                    "limit": 25, "country": store})
    for r in data.get("results", []):
        if r.get("artistId") and _artist_key(r.get("artistName", "")) == key:
            c = cands.setdefault(r["artistId"], {"name": r["artistName"], "genre": None,
                                                 "song_genres": Counter(), "songs": []})
            c["genre"] = r.get("primaryGenreName")

    for c in cands.values():
        if not c["genre"] and c["song_genres"]:
            c["genre"] = c["song_genres"].most_common(1)[0][0]
    return cands


def find_artist_tracks(
    artist: str,
    n: int = 5,
    country: str | None = None,
    genres: list[str] | tuple = (),
    delay: float = 3.5,
) -> dict:
    """Resolve `artist` to exactly one iTunes artistId (exact normalized name, home storefront
    first), then take that artist's own songs. Namesakes are separated by, in order: Chartmetric
    genre overlap, exact spelling ("J.T.S" vs "J.T.S."), and whether they have any songs at all.
    Anything still tied is left unscored rather than guessed.
    Returns {"status", "artist_id", "itunes_artist", "storefront", "tracks"}.

    status: "ok" | "genre_mismatch" (single namesake, but no genre overlap -- kept, flagged)
            | "ambiguous" (several namesakes that can't be told apart -- no tracks)
            | "not_found" | "no_previews"
    Raises ITunesUnavailable if iTunes keeps failing; match_artists_multi turns that into "error".
    """
    cands, store = {}, None
    for store in _storefronts(country):
        cands = _candidate_artists(artist, store, delay)
        if cands:
            break
        time.sleep(delay)
    if not cands:
        return _result("not_found")

    # A namesake with no songs in a 200-result song search for its exact name can't be scored and
    # is very unlikely to be the artist Chartmetric is tracking -- only compete those with songs.
    pool = {i: c for i, c in cands.items() if c["songs"]} or cands

    def rank(item):
        _, c = item
        return (_genre_overlap(c["genre"] or "", list(genres)), _fold(c["name"]) == _fold(artist))

    ranked = sorted(pool.items(), key=rank, reverse=True)
    top_rank = rank(ranked[0])
    if len(ranked) == 1:
        status = "ok" if top_rank[0] or not genres else "genre_mismatch"
    elif top_rank[0] > 0 and top_rank > rank(ranked[1]):
        status = "ok"
    else:
        return _result("ambiguous", storefront=store,
                       candidates=[f"{c['name']} ({c['genre'] or '?'}, id={i}, {len(c['songs'])} songs)"
                                   for i, c in sorted(cands.items(), key=rank, reverse=True)])
    artist_id, chosen = ranked[0]

    songs = list(chosen["songs"])
    if len({_normalize(s.get("trackName", "")) for s in songs if s.get("previewUrl")}) < n:
        time.sleep(delay)
        data = _lookup({"id": artist_id, "entity": "song", "limit": 200, "country": store})
        songs += data.get("results", [])
    songs = [
        r for r in songs
        if r.get("wrapperType") == "track" and r.get("artistId") == artist_id and r.get("previewUrl")
    ]
    # Prefer canonical versions; one track per normalized title (no "Sober" + "Sober (Live)").
    songs.sort(key=lambda r: _is_alt_version(r.get("trackName", "")))
    seen, tracks = set(), []
    for r in songs:
        key = _normalize(r.get("trackName", ""))
        if not key or key in seen:
            continue
        seen.add(key)
        tracks.append({"name": r["trackName"], "preview_url": r["previewUrl"], "track_id": r.get("trackId")})
        if len(tracks) >= n:
            break

    return _result(status if tracks else "no_previews", artist_id=artist_id,
                   itunes_artist=chosen["name"], storefront=store, tracks=tracks)


def load_match_cache(cache_path) -> dict:
    """Artist -> find_artist_tracks() result. Caches written by an older matcher are ignored,
    since their matches are exactly what this version exists to fix."""
    if not cache_path or not Path(cache_path).exists():
        return {}
    data = json.loads(Path(cache_path).read_text())
    if not isinstance(data, dict) or data.get("version") != MATCH_CACHE_VERSION:
        print(f"  NOTE: ignoring {cache_path} -- written by an older matcher (re-matching from scratch)")
        return {}
    return data["artists"]


def save_match_cache(cache_path, cache: dict) -> None:
    Path(cache_path).write_text(json.dumps({"version": MATCH_CACHE_VERSION, "artists": cache}, indent=2))


def apply_match(a: dict, m: dict) -> dict:
    return {**a, "tracks": m["tracks"], "match_status": m["status"], "itunes_artist_id": m["artist_id"]}


def match_artists_multi(artists: list[dict], n_tracks: int = 5, delay: float = 3.5, cache_path=None) -> list[dict]:
    cache = load_match_cache(cache_path)
    matched, errors = [], 0
    for i, a in enumerate(artists, 1):
        key = a["artist"]
        if key in cache:
            m = cache[key]
        else:
            try:
                m = find_artist_tracks(
                    key, n=n_tracks, country=a.get("country"), genres=a.get("genres", []), delay=delay,
                )
            except ITunesUnavailable as exc:
                # Transient: recorded for this run but never cached, so the next run retries it.
                m, errors = _result("error", error=str(exc)), errors + 1
            else:
                cache[key] = m
                if cache_path:
                    save_match_cache(cache_path, cache)
            time.sleep(delay)
        matched.append(apply_match(a, m))
        print(f"  matched [{i}/{len(artists)}] {key}: {m['status']} ({len(m['tracks'])} tracks)")
    if errors:
        print(f"  WARNING: {errors} artist(s) hit iTunes errors and weren't cached -- re-run to retry them")
    return matched


if __name__ == "__main__":
    import sys

    sys.path.insert(0, str(Path(__file__).parent))
    from apple_music_export import DEFAULT_EXPORT, parse_export

    tracks = parse_export(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_EXPORT)
    matched = match_tracks(tracks)
    found = sum(1 for m in matched if m["preview_url"])
    print(json.dumps(matched, indent=2))
    print(f"\n{found}/{len(matched)} tracks matched to preview clips", file=sys.stderr)
