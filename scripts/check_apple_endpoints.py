"""Exercise the Apple Music catalog endpoints the daily pipeline relies on, beyond the basic key
check in check_apple_music.py: reading a public playlist (developer token only), batch song lookup
by ID and by ISRC, a latest-release album's tracks vs. top songs, and exact-name artist search for
some taste-profile artists.

    python scripts/check_apple_endpoints.py

Needs APPLE_TEAM_ID, APPLE_KEY_ID and APPLE_PRIVATE_KEY_PATH in .env. Never prints the token.
Uses public catalog data only (Apple editorial playlist, Gooseberry as the example artist).
"""
import os, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import requests
from dotenv import load_dotenv
load_dotenv(ROOT / ".env")
from check_apple_music import developer_token

API, SF = "https://api.music.apple.com/v1", "us"
tok = developer_token(os.environ["APPLE_TEAM_ID"], os.environ["APPLE_KEY_ID"], Path(os.environ["APPLE_PRIVATE_KEY_PATH"]).expanduser())
s = requests.Session(); s.headers["Authorization"] = f"Bearer {tok}"
calls = []
def get(path, **params):
    t = time.time(); r = s.get(f"{API}{path}", params=params, timeout=20); calls.append((r.status_code, time.time() - t))
    return r.status_code, (r.json() if r.headers.get("content-type", "").startswith("application/json") else {})

print("1) Public playlist via developer token only")
st, d = get(f"/catalog/{SF}/search", term="indie rock", types="playlists", limit=3)
pls = d.get("results", {}).get("playlists", {}).get("data", [])
for p in pls: print(f"   found: {p['attributes']['name']!r} by {p['attributes'].get('curatorName')} (id {p['id']})")
pl = pls[0]
st, d = get(f"/catalog/{SF}/playlists/{pl['id']}/tracks", limit=100)
tracks = d.get("data", []); n_prev = sum(1 for t in tracks if t["attributes"].get("previews"))
print(f"   {st} tracks: {len(tracks)} returned (page limit 100, next page: {'yes' if d.get('next') else 'no'}), {n_prev} with previews")
for t in tracks[:3]: a = t["attributes"]; print(f"     - {a['artistName']} - {a['name']} (ISRC {a.get('isrc')}, song id {t['id']})")

print("2) Song lookup by ID (batch) and by ISRC")
ids = ",".join(t["id"] for t in tracks[:5])
st, d = get(f"/catalog/{SF}/songs", ids=ids); print(f"   {st} batch by id: {len(d.get('data', []))}/5 songs")
isrc = tracks[0]["attributes"]["isrc"]
st, d = get(f"/catalog/{SF}/songs", **{"filter[isrc]": isrc}); print(f"   {st} by ISRC {isrc}: {[x['attributes']['name'] for x in d.get('data', [])]}")

print("3) Latest-release album -> its tracks (Gooseberry 1507506085)")
st, d = get(f"/catalog/{SF}/artists/1507506085/view/latest-release")
alb = d["data"][0]; st2, d2 = get(f"/catalog/{SF}/albums/{alb['id']}/tracks")
st3, d3 = get(f"/catalog/{SF}/artists/1507506085/view/top-songs", limit=10)
top = {x["id"] for x in d3.get("data", [])}
alb_tracks = d2.get("data", [])
print(f"   {st}/{st2} album {alb['attributes']['name']!r}: {len(alb_tracks)} tracks; also in top songs: "
      f"{[t['attributes']['name'] for t in alb_tracks if t['id'] in top]}")

print("4) Taste-profile artists: exact-name artist search")
for name in ["Queens of the Stone Age", "bar italia", "Turnstile", "Mount Kimbie", "Dean Blunt"]:
    st, d = get(f"/catalog/{SF}/search", term=name, types="artists", limit=5)
    hits = [a for a in d.get("results", {}).get("artists", {}).get("data", []) if a["attributes"]["name"].casefold() == name.casefold()]
    print(f"   {name!r}: {len(hits)} exact match(es) {[ (h['id'], h['attributes'].get('genreNames')) for h in hits]}")

ok = sum(1 for c, _ in calls if c == 200)
print(f"\n{len(calls)} calls with one token: {ok} OK, statuses {sorted({c for c, _ in calls})}, "
      f"mean {sum(t for _, t in calls)/len(calls):.2f}s per call")
