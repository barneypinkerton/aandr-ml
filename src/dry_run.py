"""End-to-end dry run of taste scoring with no Chartmetric: Apple Music editorial playlists stand in
for the daily candidate pool.

    python src/dry_run.py                     # default playlists, profiles 2026-12
    python src/dry_run.py --profiles 2026-12 --top 10
    python src/dry_run.py --rescore data/dry_runs/2026-12-09   # re-score saved embeddings only

For each artist on the playlists (by exact Apple artist ID, so no name matching): top 5 songs ->
preview embeddings -> outlier pruning -> score against the frozen profiles. Writes
data/dry_runs/<date>/results.json and report.md (top N per profile, with "sounds like").
"""
import argparse
import datetime as dt
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import apple_music as am  # noqa: E402
from embed import _load_model, embed_preview_url, prune_outliers  # noqa: E402
from taste import PROFILE_DESCRIPTIONS, Profiles  # noqa: E402

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

# Apple Music editorial playlists, US storefront. The "Breaking" ones are closest to an
# emerging-artist pool; the others add ~500 more artists (about an hour of embedding).
DEFAULT_PLAYLISTS = {
    "pl.03c1eea28c2b4f4c97b5d9b660e9f42e": "Breaking Rock",
    "pl.cbb3df8d3dec44a09fd44a9c18583ef9": "Breaking Alternative",
}
MORE_PLAYLISTS = {
    "pl.aea893d092ed40a393d217ced33bde62": "New in Rock",
    "pl.132b9a231cbf464086b4f838b2726f94": "New in Alternative",
    "pl.58c2477d86ea46db997048afd159d01d": "The Riff",
}


def collect_artists(playlists: dict[str, str], exclude_names: set[str]) -> dict[str, dict]:
    """Primary artist of every playlist song, keyed by Apple artist ID."""
    artists = {}
    for pid, label in playlists.items():
        songs = am.playlist_songs(pid)
        print(f"{label}: {len(songs)} songs")
        for s in songs:
            credited = s.get("relationships", {}).get("artists", {}).get("data", [])
            if not credited:
                continue
            a = credited[0]
            name = a.get("attributes", {}).get("name", "")
            if am._artist_key(name) in exclude_names:
                continue
            entry = artists.setdefault(a["id"], {
                "artist": name, "apple_artist_id": a["id"], "url": a.get("attributes", {}).get("url"),
                "genres": [g for g in a.get("attributes", {}).get("genreNames", []) if g != "Music"],
                "sources": []})
            if label not in entry["sources"]:
                entry["sources"].append(label)
    return artists


def run(profile_version: str, playlists: dict[str, str], n_tracks: int = 5, top: int = 10) -> Path:
    profiles = Profiles.load(profile_version)
    in_profiles = {am._artist_key(p.strip()) for ts in profiles.tracks.values() for t in ts
                   for p in am._ARTIST_SPLIT_RE.split(t.split(" - ")[0]) if p.strip()}
    artists = collect_artists(playlists, in_profiles)
    print(f"{len(artists)} unique artists (excluding artists already in the taste profiles)")

    model = _load_model()
    cache = DATA_DIR / "preview_cache" / "dry_run"
    cache.mkdir(parents=True, exist_ok=True)
    results, kept_embs = [], {}
    for i, a in enumerate(artists.values(), 1):
        try:
            m = am.find_artist_tracks(a["artist"], n=n_tracks, artist_id=a["apple_artist_id"])
        except am.AppleMusicUnavailable as exc:
            print(f"  [{i}/{len(artists)}] {a['artist']}: Apple Music error ({exc}) -- skipped")
            continue
        embs, names = [], []
        for t in m["tracks"]:
            v = embed_preview_url(t["preview_url"], cache, model)
            if v is not None:
                embs.append(v)
                names.append(t["name"])
        keep, coherence = prune_outliers(embs) if embs else ([], None)
        kept_embs[a["apple_artist_id"]] = np.array([embs[k] for k in keep], dtype=np.float32)
        s = profiles.score([embs[k] for k in keep])
        results.append({**a, "tracks": [names[k] for k in keep],
                        "dropped_tracks": [n for k, n in enumerate(names) if k not in keep],
                        "track_coherence": coherence, **s})
        print(f"  [{i}/{len(artists)}] {a['artist']}: {s['profile']} {s['score'] if s['score'] is None else round(s['score'], 3)}")

    out = DATA_DIR / "dry_runs" / dt.date.today().isoformat()
    out.mkdir(parents=True, exist_ok=True)
    np.savez(out / "candidate_embeddings.npz", **kept_embs)
    (out / "results.json").write_text(json.dumps(
        {"profile_version": profile_version, "playlists": playlists, "artists": results},
        indent=2, ensure_ascii=False, default=float))
    (out / "report.md").write_text(report(results, profile_version, playlists, top))
    print(f"\nWrote {out}/report.md")
    return out


def rescore(run_dir: Path, profile_version: str, top: int = 10) -> Path:
    """Re-score a finished dry run's saved candidate embeddings (no downloads, no API calls)."""
    data = json.loads((run_dir / "results.json").read_text())
    embs = np.load(run_dir / "candidate_embeddings.npz")
    profiles = Profiles.load(profile_version)
    for r in data["artists"]:
        r.update(profiles.score(list(embs[r["apple_artist_id"]])))
    data["profile_version"] = profile_version
    (run_dir / "results.json").write_text(json.dumps(data, indent=2, ensure_ascii=False, default=float))
    (run_dir / "report.md").write_text(report(data["artists"], profile_version, data["playlists"], top))
    print(f"Re-scored {len(data['artists'])} artists -> {run_dir}/report.md")
    return run_dir


def report(results: list[dict], version: str, playlists: dict[str, str], top: int) -> str:
    scored = [r for r in results if r["profile"]]
    lines = [f"# Dry run {dt.date.today().isoformat()}",
             f"Profiles `{version}`; candidates from Apple Music editorial playlists: "
             f"{', '.join(playlists.values())}. {len(scored)} artists scored, "
             f"{len(results) - len(scored)} with no usable previews.", ""]
    for p in ("grit", "alt", "eso"):
        mine = sorted((r for r in scored if r["profile"] == p), key=lambda r: r["score"], reverse=True)
        sc = np.array([r["score"] for r in mine]) if mine else np.array([])
        lines += [f"## {p} -- {PROFILE_DESCRIPTIONS[p]}",
                  f"{len(mine)} artists assigned" + (
                      f"; score median {np.median(sc):.2f}, 75th percentile {np.percentile(sc, 75):.2f}, max {sc.max():.2f}"
                      if len(sc) else ""), "",
                  "| # | Artist | Score | Margin | Genres | Sounds like | Source |", "|---|---|---|---|---|---|---|"]
        for k, r in enumerate(mine[:top], 1):
            lines.append(f"| {k} | [{r['artist']}]({r['url']}) | {r['score']:.2f} | {r['margin']:.2f} | "
                         f"{', '.join(r['genres'])} | {'; '.join(r['sounds_like'])} | {', '.join(r['sources'])} |")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--profiles", default="2026-12")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--all", action="store_true", help="also use the New in Rock/Alternative and The Riff playlists")
    ap.add_argument("--rescore", metavar="RUN_DIR", help="re-score a finished run's saved embeddings")
    args = ap.parse_args()
    if args.rescore:
        rescore(Path(args.rescore), args.profiles, args.top)
        sys.exit()
    run(args.profiles, {**DEFAULT_PLAYLISTS, **(MORE_PLAYLISTS if args.all else {})}, top=args.top)
