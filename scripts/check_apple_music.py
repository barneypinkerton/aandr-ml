"""Check the Apple Music API key works: build a developer token from the .p8 key, then make the
catalog calls the daily job needs (artist search, top songs, latest release).

    python scripts/check_apple_music.py               # default artist: Mumblr
    python scripts/check_apple_music.py "Gooseberry"

Needs APPLE_TEAM_ID, APPLE_KEY_ID and APPLE_PRIVATE_KEY_PATH in .env. Never prints the token.
"""
import os
import sys
import time
from pathlib import Path

import jwt
import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.music.apple.com/v1"
STOREFRONT = "us"


def developer_token(team_id: str, key_id: str, key_path: Path, ttl_sec: int = 3600) -> str:
    """ES256-signed JWT, as MusicKit requires (max lifetime 6 months; 1 hour is plenty here)."""
    now = int(time.time())
    return jwt.encode({"iss": team_id, "iat": now, "exp": now + ttl_sec},
                      key_path.read_text(), algorithm="ES256", headers={"kid": key_id})


def get(session, path, params=None):
    resp = session.get(f"{API}{path}", params=params, timeout=20)
    print(f"  {resp.status_code}  GET {path}")
    if not resp.ok:
        print(f"       {resp.text[:300]}")
        return None
    return resp.json()


def song_line(s: dict) -> str:
    a = s.get("attributes", {})
    preview = "preview" if a.get("previews") else "NO preview"
    secs = round(a.get("durationInMillis", 0) / 1000)
    return f"{a.get('name')}  [{a.get('albumName')}, {a.get('releaseDate')}, {secs}s, ISRC {a.get('isrc')}, {preview}, id {s.get('id')}]"


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    artist = argv[0] if argv else "Mumblr"
    load_dotenv(ROOT / ".env")
    missing = [k for k in ("APPLE_TEAM_ID", "APPLE_KEY_ID", "APPLE_PRIVATE_KEY_PATH") if not os.environ.get(k)]
    if missing:
        print(f"Missing from .env: {', '.join(missing)}", file=sys.stderr)
        return 1
    key_path = Path(os.environ["APPLE_PRIVATE_KEY_PATH"]).expanduser()
    if not key_path.is_file():
        print(f"APPLE_PRIVATE_KEY_PATH points at {key_path}, which doesn't exist.", file=sys.stderr)
        return 1

    token = developer_token(os.environ["APPLE_TEAM_ID"], os.environ["APPLE_KEY_ID"], key_path)
    print("Developer token built (not shown).")
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {token}"

    found = get(s, f"/catalog/{STOREFRONT}/search", {"term": artist, "types": "artists", "limit": 5})
    if found is None:
        print("\nToken rejected or API unavailable -- see the response above.")
        return 2
    artists = found.get("results", {}).get("artists", {}).get("data", [])
    print(f"\nArtists matching '{artist}':")
    for a in artists:
        attrs = a.get("attributes", {})
        print(f"  {attrs.get('name')}  (id {a['id']}, genres {attrs.get('genreNames')})")
    if not artists:
        return 0

    first = artists[0]
    print(f"\nTop songs for {first['attributes']['name']} (id {first['id']}):")
    top = get(s, f"/catalog/{STOREFRONT}/artists/{first['id']}/view/top-songs", {"limit": 5})
    for song in (top or {}).get("data", []):
        print(f"  - {song_line(song)}")

    print("\nLatest release:")
    latest = get(s, f"/catalog/{STOREFRONT}/artists/{first['id']}/view/latest-release")
    for album in (latest or {}).get("data", []):
        a = album.get("attributes", {})
        print(f"  - {a.get('name')}  [{a.get('releaseDate')}, {a.get('trackCount')} tracks, id {album.get('id')}]")
    print("\nApple Music API key works." if top is not None else "\nSearch worked, top songs didn't -- see above.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
