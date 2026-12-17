"""Apple Music API (MusicKit) catalog search: match playlist tracks and candidate artists to
catalog songs with 30-second previews. Needs APPLE_TEAM_ID, APPLE_KEY_ID and
APPLE_PRIVATE_KEY_PATH in .env (the developer token is built from the .p8 key, never stored)."""
import json
import os
import re
import time
import unicodedata
from pathlib import Path

import jwt
import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.music.apple.com/v1"

# Bump whenever matching logic changes in a way that invalidates previously cached matches.
# v3: matches come from the Apple Music API instead of the iTunes Search API.
MATCH_CACHE_VERSION = 3

# Substring title matching is only trusted when the shorter title is at least this long --
# otherwise "100" matches "1000 Nights".
MIN_SUBSTRING_LEN = 5

# Duration window when the catalog album name matches the library's exactly (else +/-2.5 s).
ALBUM_DURATION_TOLERANCE_SEC = 8

# Chartmetric exports full country names; Apple Music storefronts are ISO 3166-1 alpha-2 codes.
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



class AppleMusicUnavailable(Exception):
    """The API kept failing (rate limits, server errors, timeouts). Not the same as "no results":
    callers must not cache this as a permanent answer."""


class AppleMusicNotConfigured(Exception):
    """The .env is missing the Apple developer credentials."""


def developer_token(team_id: str, key_id: str, key_path: Path, ttl_sec: int = 3600) -> str:
    """ES256-signed JWT, as MusicKit requires (max lifetime 6 months; 1 hour is plenty here)."""
    now = int(time.time())
    return jwt.encode({"iss": team_id, "iat": now, "exp": now + ttl_sec},
                      key_path.read_text(), algorithm="ES256", headers={"kid": key_id})


_session: requests.Session | None = None
_session_expires = 0.0


def _auth_session() -> requests.Session:
    """A session carrying a fresh developer token, rebuilt a minute before the token expires."""
    global _session, _session_expires
    if _session is None or time.time() > _session_expires - 60:
        load_dotenv(ROOT / ".env")
        missing = [k for k in ("APPLE_TEAM_ID", "APPLE_KEY_ID", "APPLE_PRIVATE_KEY_PATH") if not os.environ.get(k)]
        if missing:
            raise AppleMusicNotConfigured(f"missing from .env: {', '.join(missing)}")
        ttl = 3600
        token = developer_token(os.environ["APPLE_TEAM_ID"], os.environ["APPLE_KEY_ID"],
                                Path(os.environ["APPLE_PRIVATE_KEY_PATH"]).expanduser(), ttl_sec=ttl)
        _session = requests.Session()
        _session.headers["Authorization"] = f"Bearer {token}"
        _session_expires = time.time() + ttl
    return _session


def _get(path: str, params: dict | None = None, max_retries: int = 6) -> dict:
    """GET {API}{path}. Retries rate limits, server errors and timeouts; a 404 or other bad request
    returns {} (nothing there, and retrying won't change that)."""
    global _session
    delay = 2.0
    for _ in range(max_retries):
        try:
            resp = _auth_session().get(f"{API}{path}", params=params, timeout=20)
        except requests.RequestException:
            time.sleep(delay)
            delay = min(delay * 2, 60.0)
            continue
        if resp.status_code == 401:  # token rejected: rebuild it once per attempt
            _session = None
            time.sleep(delay)
            delay = min(delay * 2, 60.0)
            continue
        if resp.status_code == 429 or resp.status_code >= 500:
            time.sleep(delay)
            delay = min(delay * 2, 60.0)
            continue
        if not resp.ok:
            return {}
        return resp.json()
    raise AppleMusicUnavailable(f"gave up after {max_retries} attempts: {path} {params}")


def _storefront(code: str) -> str:
    return code.lower()


def search_songs(term: str, store: str = "US", limit: int = 25) -> list[dict]:
    data = _get(f"/catalog/{_storefront(store)}/search", {"term": term, "types": "songs", "limit": limit})
    return data.get("results", {}).get("songs", {}).get("data", [])


def search_artists(term: str, store: str = "US", limit: int = 25) -> list[dict]:
    data = _get(f"/catalog/{_storefront(store)}/search", {"term": term, "types": "artists", "limit": limit})
    return data.get("results", {}).get("artists", {}).get("data", [])


def top_songs(artist_id, store: str = "US", limit: int = 30) -> list[dict]:
    data = _get(f"/catalog/{_storefront(store)}/artists/{artist_id}/view/top-songs", {"limit": limit})
    return data.get("data", [])


def playlist_songs(playlist_id: str, store: str = "US") -> list[dict]:
    """Every song in a catalog playlist, with its credited artists (id, name, genreNames) under
    relationships.artists. Readable with the developer token alone for public/editorial playlists."""
    songs, path, params = [], f"/catalog/{_storefront(store)}/playlists/{playlist_id}/tracks", {"limit": 100, "include": "artists"}
    while path:
        data = _get(path, params)
        songs += data.get("data", [])
        nxt = data.get("next")
        path, params = (nxt.removeprefix("/v1"), {"include": "artists"}) if nxt else (None, None)
    return songs


def _preview(song: dict) -> str | None:
    previews = song.get("attributes", {}).get("previews") or []
    return previews[0].get("url") if previews else None


# --- Taste-profile side: match one known track (from the Apple Music export) -------------------

def find_song(
    track_name: str,
    artist: str,
    duration_sec: int | None = None,
    album: str | None = None,
    year: int | None = None,
) -> dict | None:
    """Best catalog song with a preview, or None. Hard filters: artist, title, duration. Among
    survivors, rank by exact title, exact artist, album, release year, and penalize live/remix/etc.
    versions the export didn't ask for."""
    wants_alt = _is_alt_version(track_name)
    best, best_score = None, None
    for s in search_songs(f"{artist} {track_name}"):
        a = s.get("attributes", {})
        r_title, r_artist = a.get("name", ""), a.get("artistName", "")
        if not (
            _preview(s)
            and _artist_matches(r_artist, artist)
            and _title_matches(r_title, track_name)
            and (_duration_matches(a.get("durationInMillis"), duration_sec)
                 # Same album, different master (e.g. Bloc Party "Banquet": 196 s in the library,
                 # 201 s in the catalog): the album name is strong enough evidence to widen the window.
                 or (album and _album_key(a.get("albumName", "")) == _album_key(album)
                     and _duration_matches(a.get("durationInMillis"), duration_sec, ALBUM_DURATION_TOLERANCE_SEC)))
        ):
            continue
        score = 0
        if _normalize(r_title) == _normalize(track_name):
            score += 4
        if _artist_key(r_artist) == _artist_key(artist):
            score += 2
        if album and _album_key(a.get("albumName", "")) == _album_key(album):
            score += 2
        if year and str(a.get("releaseDate", ""))[:4] == str(year):
            score += 1
        if _is_alt_version(r_title) and not wants_alt:
            score -= 3
        if best_score is None or score > best_score:  # ties keep Apple's relevance order
            best, best_score = s, score
    return best


def find_preview_url(track_name: str, artist: str, **kw) -> str | None:
    s = find_song(track_name, artist, **kw)
    return _preview(s) if s else None


def match_tracks(tracks: list[dict], delay: float = 0.2) -> list[dict]:
    matched, failed = [], 0
    for t in tracks:
        try:
            song = find_song(t["name"], t["artist"], duration_sec=t.get("duration_sec"),
                             album=t.get("album"), year=t.get("year"))
        except AppleMusicUnavailable as exc:
            print(f"  WARNING: Apple Music unavailable for {t['artist']} - {t['name']}: {exc}")
            song, failed = None, failed + 1
        matched.append({**t, "preview_url": _preview(song) if song else None,
                        "apple_song_id": song["id"] if song else None})
        time.sleep(delay)
    if failed:
        print(f"  WARNING: {failed} track(s) skipped because Apple Music was unavailable -- re-run to retry them")
    return matched


# --- Candidate side: resolve a Chartmetric artist to one Apple Music artist, then its tracks ---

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


def _genre_overlap(apple_genre: str, cm_genres: list[str]) -> int:
    """How many Chartmetric genres support this Apple genre. Chartmetric mostly uses Apple's own
    names ("Hip-Hop/Rap", "UK Hip-Hop/Rap"), plus a few aliases for Apple parent genres."""
    g = _fold(apple_genre)
    if not g:
        return 0
    aliases = _GENRE_ALIASES.get(g, ())
    return sum(
        1 for c in map(_fold, cm_genres)
        if c == g or c.endswith(" " + g) or any(re.search(rf"(^|\s){re.escape(a)}($|\s)", c) for a in aliases)
    )


def _artist_genres(artist: dict) -> list[str]:
    return [g for g in artist.get("attributes", {}).get("genreNames", []) if g != "Music"]


def _result(status: str, **kw) -> dict:
    return {"status": status, "artist_id": None, "apple_artist": None,
            "storefront": None, "tracks": [], **kw}


def _pick_tracks(songs: list[dict], artist_name: str, n: int) -> list[dict]:
    """The artist's own songs with previews, canonical versions first, one per normalized title
    (no "Sober" + "Sober (Live)")."""
    songs = [s for s in songs if _preview(s) and _artist_matches(s["attributes"].get("artistName", ""), artist_name)]
    songs.sort(key=lambda s: _is_alt_version(s["attributes"].get("name", "")))
    seen, tracks = set(), []
    for s in songs:
        key = _normalize(s["attributes"].get("name", ""))
        if not key or key in seen:
            continue
        seen.add(key)
        tracks.append({"name": s["attributes"]["name"], "preview_url": _preview(s), "track_id": s["id"]})
        if len(tracks) >= n:
            break
    return tracks


def _consistent_alias(songs: list[dict], min_songs: int = 2, min_share: float = 0.6) -> str | None:
    """When none of an Apple artist ID's top songs are credited to the Chartmetric name, the name
    credited on most of them (counting each artist in a joint credit), if it covers at least
    `min_songs` songs and `min_share` of the list. One song, or a scatter of names, is a guest spot
    or a cover, not a rename."""
    counts: dict[str, int] = {}
    shown: dict[str, str] = {}
    for s in songs:
        for part in {p.strip() for p in _ARTIST_SPLIT_RE.split(s["attributes"].get("artistName", "")) if p.strip()}:
            k = _artist_key(part)
            counts[k] = counts.get(k, 0) + 1
            shown.setdefault(k, part)
    if not counts:
        return None
    best = max(counts, key=counts.get)
    return shown[best] if counts[best] >= min_songs and counts[best] / len(songs) >= min_share else None


def find_artist_tracks(
    artist: str,
    n: int = 5,
    country: str | None = None,
    genres: list[str] | tuple = (),
    artist_id=None,
    delay: float = 0.2,
) -> dict:
    """Resolve `artist` to exactly one Apple Music artist, then take its top songs.
    If Chartmetric already gave us the Apple artist ID, no search is needed. Otherwise: artist
    search (home storefront, then US), exact normalized name only, namesakes separated by
    Chartmetric genre overlap, then exact spelling ("J.T.S" vs "J.T.S."), then whether they have any
    songs with previews. Anything still tied is left unscored rather than guessed.
    Returns {"status", "artist_id", "apple_artist", "storefront", "tracks"}.

    status: "ok" | "genre_mismatch" (single namesake, but no genre overlap -- kept, flagged)
            | "alias" (known ID whose songs are all credited to one other name -- kept, flagged)
            | "no_own_songs" (known ID whose top songs are other artists' -- no tracks)
            | "ambiguous" (several namesakes that can't be told apart -- no tracks)
            | "not_found" | "no_previews"
    Raises AppleMusicUnavailable if the API keeps failing; match_artists_multi turns that into "error".
    """
    stores = _storefronts(country)
    if artist_id:
        for store in stores:
            songs = top_songs(artist_id, store)
            if songs:
                tracks = _pick_tracks(songs, artist, n)
                if tracks:
                    return _result("ok", artist_id=str(artist_id), apple_artist=artist, storefront=store, tracks=tracks)
                alias = _consistent_alias(songs)
                if alias:
                    # Same act under another name (Indoor Pets on Apple as "Get Inuit"): scored, but
                    # flagged for a human check before it can be shown.
                    tracks = _pick_tracks(songs, alias, n)
                    return _result("alias" if tracks else "no_previews", artist_id=str(artist_id),
                                   apple_artist=alias, storefront=store, tracks=tracks)
                # Only other artists' songs (e.g. a cover that features them): never score those.
                return _result("no_own_songs", artist_id=str(artist_id), apple_artist=artist, storefront=store,
                               candidates=sorted({s["attributes"].get("artistName", "") for s in songs}))
            time.sleep(delay)
        # ID unknown to these storefronts: fall through to name search.

    key = _artist_key(artist)
    cands, store = {}, None
    for store in stores:
        cands = {a["id"]: a for a in search_artists(artist, store)
                 if _artist_key(a.get("attributes", {}).get("name", "")) == key}
        if cands:
            break
        time.sleep(delay)
    if not cands:
        return _result("not_found")

    def rank(a):
        overlap = sum(_genre_overlap(g, list(genres)) for g in _artist_genres(a))
        return (overlap, _fold(a["attributes"]["name"]) == _fold(artist))

    ranked = sorted(cands.values(), key=rank, reverse=True)
    top = [a for a in ranked if rank(a) == rank(ranked[0])]
    songs_by_id = {}
    if len(top) > 1 and rank(ranked[0])[0] > 0:
        # Genre and spelling can't split them: drop namesakes with no previewable songs.
        for a in top:
            songs_by_id[a["id"]] = top_songs(a["id"], store)
            time.sleep(delay)
        top = [a for a in top if _pick_tracks(songs_by_id[a["id"]], a["attributes"]["name"], 1)] or top

    if len(top) > 1 or (len(ranked) > 1 and rank(ranked[0])[0] == 0):
        return _result("ambiguous", storefront=store,
                       candidates=[f"{a['attributes']['name']} ({', '.join(_artist_genres(a)) or '?'}, id={a['id']})"
                                   for a in ranked[:10]])
    chosen = top[0]
    status = "ok" if rank(chosen)[0] or not genres else "genre_mismatch"
    songs = songs_by_id.get(chosen["id"])
    if songs is None:
        songs = top_songs(chosen["id"], store)
    tracks = _pick_tracks(songs, chosen["attributes"]["name"], n)
    return _result(status if tracks else "no_previews", artist_id=chosen["id"],
                   apple_artist=chosen["attributes"]["name"], storefront=store, tracks=tracks)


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
                    key, n=n_tracks, country=a.get("country"), genres=a.get("genres", []),
                    artist_id=a.get("itunes_artist_id"), delay=delay,
                )
            except AppleMusicUnavailable as exc:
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
        print(f"  WARNING: {errors} artist(s) hit Apple Music errors and weren't cached -- re-run to retry them")
    return matched



if __name__ == "__main__":
    import sys

    sys.path.insert(0, str(Path(__file__).parent))
    from apple_music_export import parse_export

    tracks = parse_export(sys.argv[1])  # path to an Apple Music playlist text export
    matched = match_tracks(tracks)
    found = sum(1 for m in matched if m["preview_url"])
    print(json.dumps(matched, indent=2, ensure_ascii=False))
    print(f"\n{found}/{len(matched)} tracks matched to preview clips", file=sys.stderr)
