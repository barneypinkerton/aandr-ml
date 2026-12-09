"""Build and freeze a taste-profile version from the three playlist exports.

    python src/freeze_profiles.py 2026-12            # reads data/playlists/2026-12/{grit,alt,eso}.txt
    python src/freeze_profiles.py 2026-12 --force    # overwrite an already-frozen version

Each track is matched through the Apple Music API, its preview embedded, and the profile saved to
data/profiles/<version>/. The reference average is the mean of all profile tracks: provisional
until the calibration week replaces it with the candidate-pool mean (PLAN.md, "Running it").
"""
import argparse
import datetime as dt
import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from apple_music import _ARTIST_SPLIT_RE, match_tracks  # noqa: E402
from apple_music_export import parse_export  # noqa: E402
from embed import embed_preview_urls  # noqa: E402
from taste import PROFILE_DESCRIPTIONS, PROFILE_NAMES, PROFILES_DIR, write_manifest  # noqa: E402

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
MAX_PER_ARTIST = 5


def freeze(version: str, force: bool = False) -> Path:
    out = PROFILES_DIR / version
    if (out / "manifest.json").exists() and not force:
        raise SystemExit(f"{out} is already frozen (manifest.json exists). Use --force to rebuild it.")
    out.mkdir(parents=True, exist_ok=True)

    manifest = {"version": version, "frozen_at": dt.datetime.now().isoformat(timespec="seconds"),
                "source": f"data/playlists/{version}/<profile>.txt (Apple Music playlist exports)",
                "reference": "mean of all profile tracks (provisional until calibration)",
                "profiles": {}}
    all_embs = []
    for p in PROFILE_NAMES:
        tracks = parse_export(DATA_DIR / "playlists" / version / f"{p}.txt")
        matched = match_tracks(tracks)
        embedded = embed_preview_urls(matched, cache_dir=DATA_DIR / "preview_cache" / f"profiles-{version}")
        ok = [e for e in embedded if e["embedding"] is not None]
        missing = [f"{e['artist']} - {e['name']}" for e in embedded if e["embedding"] is None]
        M = np.array([e["embedding"] for e in ok], dtype=np.float32)
        np.savez(out / f"{p}.npz", filenames=[f"{e['artist']} - {e['name']}" for e in ok],
                 embeddings=M, centroid=M.mean(axis=0, keepdims=True))
        all_embs.append(M)
        per_artist = Counter(a.strip() for e in ok for a in _ARTIST_SPLIT_RE.split(e["artist"]) if a.strip())
        manifest["profiles"][p] = {
            "description": PROFILE_DESCRIPTIONS[p],
            "tracks": [{"track": f"{e['artist']} - {e['name']}", "apple_song_id": e.get("apple_song_id")} for e in ok],
            "not_embedded": missing,
            "over_artist_cap": {a: n for a, n in per_artist.items() if n > MAX_PER_ARTIST},
        }
        print(f"{p}: {len(ok)}/{len(tracks)} tracks embedded" + (f"; missing {missing}" if missing else ""))

    np.savez(out / "reference.npz", mean=np.concatenate(all_embs).mean(axis=0).astype(np.float32))
    write_manifest(out, manifest)
    print(f"Frozen -> {out}")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("version")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    freeze(a.version, a.force)
