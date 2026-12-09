import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from chartmetric_export import parse_export
from itunes_preview import apply_match, load_match_cache
from score_candidates import DEFAULT_PROFILE, embed_score_and_save, match_cache_path


def score_partial(chartmetric_csv: str, snapshot_month: str, profile_path: Path = DEFAULT_PROFILE) -> None:
    """Score only the artists already in this month's match cache -- no iTunes calls."""
    cache = load_match_cache(match_cache_path(snapshot_month))
    print(f"{len(cache)} artists available in match cache (no network calls needed)")

    artists = parse_export(chartmetric_csv)
    matched = [apply_match(a, cache[a["artist"]]) for a in artists if a["artist"] in cache]
    print(f"{len(matched)}/{len(artists)} candidate artists have cached matches")

    embed_score_and_save(matched, snapshot_month, profile_path, label="partial ")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("csv_path")
    parser.add_argument("--month", required=True)
    parser.add_argument("--profile", type=Path, default=DEFAULT_PROFILE, help="Taste profile .npz to score against")
    args = parser.parse_args()
    score_partial(args.csv_path, snapshot_month=args.month, profile_path=args.profile)
