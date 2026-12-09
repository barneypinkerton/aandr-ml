import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from apple_music_export import DEFAULT_EXPORT, parse_export
from embed import embed_preview_urls
from itunes_preview import match_tracks

DATA_DIR = Path(__file__).parent.parent / "data"


def build_profile(export_path: str, out_path: Path = DATA_DIR / "taste_profile.npz") -> Path:
    tracks = parse_export(export_path)
    print(f"Parsed {len(tracks)} tracks from export")

    matched = match_tracks(tracks)
    found = sum(1 for m in matched if m["preview_url"])
    print(f"Matched {found}/{len(matched)} tracks to preview clips")

    embedded = embed_preview_urls(matched, cache_dir=DATA_DIR / "preview_cache" / "favorites")
    valid = [e for e in embedded if e["embedding"] is not None]
    print(f"Embedded {len(valid)}/{len(embedded)} tracks")

    if not valid:
        raise RuntimeError("No tracks could be embedded — check preview matching and model path.")

    matrix = np.array([e["embedding"] for e in valid], dtype=np.float32)
    centroid = matrix.mean(axis=0, keepdims=True)
    names = [f"{e['artist']} - {e['name']}" for e in valid]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    np.savez(out_path, filenames=names, embeddings=matrix, centroid=centroid)
    print(f"Saved taste profile -> {out_path}")
    return out_path


if __name__ == "__main__":
    export_path = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_EXPORT
    out_path = Path(sys.argv[2]) if len(sys.argv) > 2 else DATA_DIR / "taste_profile.npz"
    build_profile(export_path, out_path=out_path)
