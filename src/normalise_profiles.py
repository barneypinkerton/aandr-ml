"""Fix a profile version's pool averages (norm.json) and re-score every stored artist under it. Free:
uses the embeddings already in data/aandr.db, no Chartmetric or Apple calls.

    python src/normalise_profiles.py 2026-12-v3 --copy-from 2026-12-v2   # same songs as v2, normalised
    python src/normalise_profiles.py 2026-12-v4      # after src/freeze_profiles.py 2026-12-v4
    python src/normalise_profiles.py 2026-12-v3 --force                  # rebuild norm.json

Why (src/taste.py, "Normalisation"): raw similarity favours the most mixed playlist (eso), so each
profile's similarity is measured against how the candidate pool usually scores on it.

The pool used: every artist that passed the genre screen in any run so far and has kept embeddings.
The averages are then fixed for the version; they are not recalculated as new artists arrive.
"""
import argparse
import datetime as dt
import json
import shutil
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import config  # noqa: E402
import db  # noqa: E402
from daily import SCORABLE, score_artist  # noqa: E402
from taste import PROFILE_NAMES, PROFILES_DIR, Profiles, write_manifest  # noqa: E402


def copy_version(src: str, dst: str) -> None:
    s, d = PROFILES_DIR / src, PROFILES_DIR / dst
    if d.exists():
        raise SystemExit(f"{d} already exists")
    d.mkdir(parents=True)
    for f in [*(f"{p}.npz" for p in PROFILE_NAMES), "reference.npz"]:
        shutil.copy2(s / f, d / f)
    m = json.loads((s / "manifest.json").read_text())
    m.update(version=dst, copied_from=src, copied_at=db.now())
    write_manifest(d, m)


def calibration_pool(conn) -> list[int]:
    marks = ",".join("?" * len(SCORABLE))
    return [r[0] for r in conn.execute(
        "SELECT DISTINCT p.cm_id FROM pool p JOIN matches m ON m.cm_id=p.cm_id "
        f"WHERE p.passes_screen=1 AND m.status IN ({marks}) AND EXISTS (SELECT 1 FROM tracks t "
        "WHERE t.cm_id=p.cm_id AND t.active=1 AND t.status='ok' AND t.kept=1) ORDER BY p.cm_id",
        sorted(SCORABLE))]


def kept_embeddings(conn, cid: int) -> list[np.ndarray]:
    return [db.from_blob(r[0]) for r in conn.execute(
        "SELECT embedding FROM tracks WHERE cm_id=? AND active=1 AND status='ok' AND kept=1 ORDER BY position",
        (cid,))]


def build_norm(conn, version: str, force: bool = False) -> dict:
    d = PROFILES_DIR / version
    if (d / "norm.json").exists() and not force:
        raise SystemExit(f"{d / 'norm.json'} exists; use --force to rebuild it (scores will change)")
    raw_profiles = Profiles.load(version)
    raw_profiles.norm = None
    ids = calibration_pool(conn)
    S = np.array([[raw_profiles.score(kept_embeddings(conn, c))["raw"][p] for p in raw_profiles.names] for c in ids])
    runs = [r[0] for r in conn.execute("SELECT DISTINCT run_id FROM pool WHERE passes_screen=1 ORDER BY run_id")]
    norm = {"version": version, "built_at": db.now(), "n_artists": len(ids), "runs": runs,
            "pool": "artists passing the genre screen in these runs, with kept embeddings",
            "profiles": {p: {"mean": float(S[:, j].mean()), "sd": float(S[:, j].std())}
                         for j, p in enumerate(raw_profiles.names)}}
    (d / "norm.json").write_text(json.dumps(norm, indent=2))
    m = json.loads((d / "manifest.json").read_text())
    m["normalisation"] = "norm.json: (raw - pool mean) / pool sd per profile; see src/taste.py"
    write_manifest(d, m)
    return norm


def rescore(conn, version: str) -> dict:
    from embed import Analyser
    profiles = Profiles.load(version)
    analyser = Analyser(config.AUDIO_CACHE, delete_after=True)  # only its style labels are used here
    marks = ",".join("?" * len(SCORABLE))
    ids = [r[0] for r in conn.execute(f"SELECT cm_id FROM matches WHERE status IN ({marks})", sorted(SCORABLE))]
    out = {}
    for c in ids:
        p = score_artist(conn, profiles, analyser, c) or "no audio"
        out[p] = out.get(p, 0) + 1
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("version")
    ap.add_argument("--copy-from", help="make the version from an existing one's songs")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    if a.copy_from:
        copy_version(a.copy_from, a.version)
    conn = db.connect(config.DB_PATH)
    norm = build_norm(conn, a.version, a.force)
    print(f"{a.version}: pool of {norm['n_artists']} artists")
    for p, v in norm["profiles"].items():
        print(f"   {p}: mean {v['mean']:+.3f}, sd {v['sd']:.3f}")
    print(f"re-scored: {rescore(conn, a.version)}")
    if config.PROFILE_VERSION != a.version:
        print(f"note: config.PROFILE_VERSION is {config.PROFILE_VERSION}; set it to {a.version} to use this version")


if __name__ == "__main__":
    main()
