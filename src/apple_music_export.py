import csv
from pathlib import Path

# The main taste playlist export (Music app: File -> Library -> Export Playlist -> Text files).
DEFAULT_EXPORT = Path(__file__).parent.parent / "data" / "playlists" / "the vibe.txt"


def parse_export(path: str) -> list[dict]:
    with open(path, "r", encoding="utf-8", newline=None) as f:
        content = f.read()
    reader = csv.DictReader(content.split("\n"), delimiter="\t")
    tracks = []
    for row in reader:
        if not row.get("Name") or not row.get("Artist"):
            continue
        time_str = (row.get("Time") or "").strip()
        year_str = (row.get("Year") or "").strip()
        tracks.append({
            "name": row["Name"],
            "artist": row["Artist"],
            "album": row.get("Album", ""),
            "duration_sec": int(time_str) if time_str.isdigit() else None,
            "year": int(year_str) if year_str.isdigit() else None,
        })
    return tracks


if __name__ == "__main__":
    import json
    import sys

    tracks = parse_export(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_EXPORT)
    print(json.dumps(tracks, indent=2))
    print(f"\n{len(tracks)} tracks parsed", file=sys.stderr)
