import re
import time

import requests

SEARCH_URL = "https://itunes.apple.com/search"


def _normalize(s: str) -> str:
    s = s.lower()
    s = re.sub(r"\(.*?\)|\[.*?\]", "", s)
    s = re.sub(r"[^a-z0-9]", "", s)
    return s


def _artist_matches(result_artist: str, query_artist: str) -> bool:
    r = result_artist.lower().strip()
    q = query_artist.lower().strip()
    if r == q:
        return True
    return r in q or q in r


def _title_matches(result_title: str, query_title: str) -> bool:
    r = _normalize(result_title)
    q = _normalize(query_title)
    if not r or not q:
        return False
    return r in q or q in r


def _search(params: dict, max_retries: int = 8) -> dict:
    delay = 3.0
    for attempt in range(max_retries):
        try:
            resp = requests.get(SEARCH_URL, params=params, timeout=10)
        except requests.RequestException:
            time.sleep(delay)
            delay = min(delay * 2, 60.0)
            continue

        if resp.status_code in (429, 403):
            time.sleep(delay)
            delay = min(delay * 2, 60.0)
            continue

        try:
            resp.raise_for_status()
        except requests.HTTPError:
            return {}
        return resp.json()

    print(f"  WARNING: giving up on request after {max_retries} retries, treating as no result: {params}")
    return {}


def _duration_matches(result_ms: int | None, expected_sec: int | None, tolerance_sec: float = 2.5) -> bool:
    if result_ms is None or expected_sec is None:
        return True  # no duration to check against -- fall back to text matching alone
    return abs((result_ms / 1000.0) - expected_sec) <= tolerance_sec


def find_preview_url(track_name: str, artist: str, duration_sec: int | None = None) -> str | None:
    data = _search({"term": f"{artist} {track_name}", "media": "music", "entity": "song", "limit": 10})
    results = data.get("results", [])

    candidates = [
        r for r in results
        if _artist_matches(r.get("artistName", ""), artist)
        and _title_matches(r.get("trackName", ""), track_name)
        and _duration_matches(r.get("trackTimeMillis"), duration_sec)
        and r.get("previewUrl")
    ]
    return candidates[0]["previewUrl"] if candidates else None


def find_artist_top_tracks(artist: str, n: int = 5) -> list[dict]:
    data = _search({"term": artist, "media": "music", "entity": "song", "limit": 25})
    results = data.get("results", [])

    pool = [r for r in results if _artist_matches(r.get("artistName", ""), artist) and r.get("previewUrl")]

    seen_names = set()
    tracks = []
    for r in pool:
        name = r.get("trackName")
        if name in seen_names:
            continue
        seen_names.add(name)
        tracks.append({"name": name, "preview_url": r.get("previewUrl")})
        if len(tracks) >= n:
            break

    return tracks


def match_artists_multi(artists: list[dict], n_tracks: int = 5, delay: float = 3.5, cache_path=None) -> list[dict]:
    import json
    from pathlib import Path

    cache: dict = {}
    if cache_path and Path(cache_path).exists():
        cache = json.loads(Path(cache_path).read_text())

    matched = []
    for i, a in enumerate(artists, 1):
        key = a["artist"]
        if key in cache:
            tracks = cache[key]
        else:
            tracks = find_artist_top_tracks(a["artist"], n=n_tracks)
            cache[key] = tracks
            if cache_path:
                Path(cache_path).write_text(json.dumps(cache, indent=2))
            time.sleep(delay)
        matched.append({**a, "tracks": tracks})
        print(f"  matched [{i}/{len(artists)}] {a['artist']} ({len(tracks)} tracks)")
    return matched


def match_tracks(tracks: list[dict], delay: float = 1.0) -> list[dict]:
    matched = []
    for t in tracks:
        preview_url = find_preview_url(t["name"], t["artist"], duration_sec=t.get("duration_sec"))
        matched.append({**t, "preview_url": preview_url})
        time.sleep(delay)
    return matched


if __name__ == "__main__":
    import json
    import sys

    sys.path.insert(0, "src")
    from apple_music_export import parse_export

    tracks = parse_export(sys.argv[1] if len(sys.argv) > 1 else "the vibe.txt")
    matched = match_tracks(tracks)
    found = sum(1 for m in matched if m["preview_url"])
    print(json.dumps(matched, indent=2))
    print(f"\n{found}/{len(matched)} tracks matched to preview clips", file=sys.stderr)
