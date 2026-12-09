import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from apple_music_export import DEFAULT_EXPORT, parse_export
from itunes_preview import ITunesUnavailable, _search


def normalize(s: str) -> str:
    s = s.lower()
    s = re.sub(r"\(.*?\)|\[.*?\]", "", s)
    s = re.sub(r"[^a-z0-9]", "", s)
    return s


def verify(export_path: str) -> None:
    tracks = parse_export(export_path)
    suspect = []

    for i, t in enumerate(tracks, 1):
        try:
            data = _search({"term": f"{t['artist']} {t['name']}", "media": "music", "entity": "song", "limit": 5})
        except ITunesUnavailable:
            suspect.append((t, None, "iTunes unavailable -- not checked"))
            print(f"[{i}/{len(tracks)}] {t['artist']} - {t['name']}  ERROR")
            continue
        results = data.get("results", [])
        matches = [r for r in results if r.get("previewUrl")]

        best = None
        for r in matches:
            r_artist = r.get("artistName", "")
            if r_artist.lower().strip() == t["artist"].lower().strip():
                best = r
                break
        if best is None and matches:
            best = matches[0]

        flagged = False
        if best is None:
            suspect.append((t, None, "no result"))
            flagged = True
        else:
            title_sim = normalize(t["name"]) in normalize(best.get("trackName", "")) or normalize(best.get("trackName", "")) in normalize(t["name"])
            artist_exact = best.get("artistName", "").lower().strip() == t["artist"].lower().strip()
            if not title_sim or not artist_exact:
                suspect.append((t, best, "title/artist mismatch"))
                flagged = True

        print(f"[{i}/{len(tracks)}] {t['artist']} - {t['name']}  {'FLAG' if flagged else 'ok'}")
        time.sleep(1.0)

    print(f"\n{len(suspect)}/{len(tracks)} tracks need review:\n")
    for t, best, reason in suspect:
        matched_str = f"{best.get('artistName')} - {best.get('trackName')}" if best else "NONE"
        print(f"  [{reason}] wanted: {t['artist']} - {t['name']}  |  got: {matched_str}")


if __name__ == "__main__":
    verify(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_EXPORT)
