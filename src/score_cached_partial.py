import argparse
import json
import sys
from pathlib import Path

import numpy as np
from sklearn.metrics.pairwise import cosine_similarity

sys.path.insert(0, str(Path(__file__).parent))
from chartmetric_export import parse_export
from db import get_connection, upsert_snapshot
from embed import embed_artists_multi

DATA_DIR = Path(__file__).parent.parent / "data"


def score_partial(chartmetric_csv: str, snapshot_month: str, profile_path: Path = DATA_DIR / "taste_profile.npz") -> None:
    cache_path = DATA_DIR / f"itunes_match_cache_{snapshot_month}.json"
    cache = json.loads(cache_path.read_text())
    print(f"{len(cache)} artists available in match cache (no network calls needed)")

    profile = np.load(profile_path)
    centroid = profile["centroid"]

    artists = parse_export(chartmetric_csv)
    matched = [{**a, "tracks": cache[a["artist"]]} for a in artists if a["artist"] in cache]
    print(f"{len(matched)}/{len(artists)} candidate artists have cached matches")

    embedded = embed_artists_multi(matched, cache_dir=DATA_DIR / "preview_cache" / snapshot_month)
    valid = [e for e in embedded if e["embedding"] is not None]
    print(f"Embedded {len(valid)}/{len(embedded)} artists (multi-track mean-pooled)")

    matrix = np.array([e["embedding"] for e in valid], dtype=np.float32)
    sims = cosine_similarity(matrix, centroid).ravel()
    for e, s in zip(valid, sims):
        e["taste_similarity"] = float(s)

    conn = get_connection()
    conn.execute("DELETE FROM artist_snapshots WHERE snapshot_month = ?", (snapshot_month,))
    for e in valid:
        upsert_snapshot(
            conn,
            {
                "artist": e["artist"],
                "snapshot_month": snapshot_month,
                "country": e.get("country"),
                "genres": ", ".join(e.get("genres", [])),
                "career_stage": e.get("career_stage"),
                "recent_momentum": e.get("recent_momentum"),
                "consistent_growth": e.get("consistent_growth"),
                "synchronous_growth": e.get("synchronous_growth"),
                "user_engagement": e.get("user_engagement"),
                "user_curation": e.get("user_curation"),
                "editorial_curation": e.get("editorial_curation"),
                "trigger_cities": e.get("trigger_cities"),
                "international_development": e.get("international_development"),
                "taste_similarity": e["taste_similarity"],
                "embedded_tracks": "; ".join(e.get("embedded_tracks", [])),
            },
        )
    conn.commit()
    print(f"Saved {len(valid)} partial snapshots -> {DATA_DIR / 'artists.db'} (month={snapshot_month})")

    valid.sort(key=lambda e: e["taste_similarity"], reverse=True)
    print("\nTop 10 by taste similarity (partial cohort):")
    for e in valid[:10]:
        print(f"  {e['taste_similarity']:.4f}  {e['artist']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("csv_path")
    parser.add_argument("--month", required=True)
    args = parser.parse_args()
    score_partial(args.csv_path, snapshot_month=args.month)
