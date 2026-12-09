import argparse
import sys
from collections import Counter
from datetime import date
from pathlib import Path

import numpy as np
from sklearn.metrics.pairwise import cosine_similarity

sys.path.insert(0, str(Path(__file__).parent))
from chartmetric_export import parse_export
from db import get_connection, snapshot_row, upsert_snapshot
from embed import LOW_COHERENCE, embed_artists_multi
from itunes_preview import match_artists_multi

DATA_DIR = Path(__file__).parent.parent / "data"
DEFAULT_PROFILE = DATA_DIR / "taste_profile.npz"


def match_cache_path(snapshot_month: str) -> Path:
    return DATA_DIR / f"itunes_match_cache_{snapshot_month}.json"


def embed_score_and_save(
    matched: list[dict], snapshot_month: str, profile_path: Path, label: str = ""
) -> list[dict]:
    """Shared by the full and cached-only runs: embed, score against the taste centroid, and
    replace this month's snapshot rows. Every artist gets a row; ones that couldn't be scored
    (not found, ambiguous, iTunes error, nothing embeddable) are kept with taste_similarity NULL,
    so the number excluded is visible in the DB."""
    statuses = Counter(m.get("match_status", "?") for m in matched)
    print("Match status: " + ", ".join(f"{k}={v}" for k, v in statuses.most_common()))

    centroid = np.load(profile_path)["centroid"]
    embedded = embed_artists_multi(matched, cache_dir=DATA_DIR / "preview_cache" / snapshot_month)
    valid = [e for e in embedded if e["embedding"] is not None]
    print(f"Embedded {len(valid)}/{len(embedded)} artists (multi-track mean-pooled)")
    if not valid:
        raise RuntimeError("No artists could be embedded -- check matching results and model path.")

    matrix = np.array([e["embedding"] for e in valid], dtype=np.float32)
    sims = cosine_similarity(matrix, centroid).ravel()
    for e, s in zip(valid, sims):
        e["taste_similarity"] = float(s)

    conn = get_connection()
    with conn:  # one transaction: the old month is never left half-replaced
        conn.execute("DELETE FROM artist_snapshots WHERE snapshot_month = ?", (snapshot_month,))
        for e in embedded:
            upsert_snapshot(conn, snapshot_row(e, snapshot_month))
    conn.close()
    print(f"Saved {len(embedded)} {label}snapshots ({len(valid)} scored, {len(embedded) - len(valid)} "
          f"unscored) to {DATA_DIR / 'artists.db'} (month={snapshot_month})")

    dropped = sum(1 for e in valid if e["dropped_tracks"])
    low = sum(1 for e in valid if e["track_coherence"] is not None and e["track_coherence"] < LOW_COHERENCE)
    print(f"{dropped} artists had outlier tracks dropped; {low} flagged low-coherence (< {LOW_COHERENCE})")

    valid.sort(key=lambda e: e["taste_similarity"], reverse=True)
    print(f"\nTop 10 by taste similarity{' (' + label.strip() + ')' if label else ''}:")
    for e in valid[:10]:
        flag = "" if e.get("match_status") == "ok" else f"  [{e.get('match_status')}]"
        print(f"  {e['taste_similarity']:.4f}  {e['artist']}{flag}")
    return valid


def score(
    chartmetric_csv: str,
    snapshot_month: str,
    n_tracks: int = 5,
    profile_path: Path = DEFAULT_PROFILE,
) -> None:
    artists = parse_export(chartmetric_csv)
    print(f"Parsed {len(artists)} candidate artists for {snapshot_month}")

    matched = match_artists_multi(artists, n_tracks=n_tracks, cache_path=match_cache_path(snapshot_month))
    embed_score_and_save(matched, snapshot_month, profile_path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("csv_path")
    parser.add_argument("--month", default=date.today().strftime("%Y-%m"), help="Snapshot month, e.g. 2026-08")
    parser.add_argument("--n-tracks", type=int, default=5)
    parser.add_argument("--profile", type=Path, default=DEFAULT_PROFILE, help="Taste profile .npz to score against")
    args = parser.parse_args()

    score(args.csv_path, snapshot_month=args.month, n_tracks=args.n_tracks, profile_path=args.profile)
