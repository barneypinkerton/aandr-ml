"""Taste scoring against the three frozen profiles (PLAN.md, "Taste").

A profile version lives in data/profiles/<version>/:
    {grit,alt,eso}.npz   filenames (\"Artist - Title\"), embeddings (n x 1280), centroid
    reference.npz        mean: the reference average subtracted from every embedding
    manifest.json        what was frozen, when, from which playlists
    norm.json            optional (from 2026-12-v3): each profile's pool average and spread

Normalisation (norm.json): eso's playlist is the most mixed, so its centroid sits nearest "music in
general" and raw similarity to it beats grit and alt for most artists (75% went to eso under v2).
With norm.json each profile's similarity is turned into (raw - pool average) / pool spread, so the
artist goes to the profile it stands out on most, compared with the candidate pool. The averages are
fixed when the version is built (src/normalise_profiles.py), never recalculated per run. Ranking
within a profile is unchanged; scores and margins are then in pool standard deviations.

Scoring a candidate (method "playlist", the default since 2026-12-09): centre each of its track
embeddings on the reference average and take its cosine similarity to each profile's whole
playlist (the centroid of the profile's centred tracks), then average across the candidate's
tracks. Method "closest" instead averages the K closest profile tracks; it found more niche
matches in the first dry run but let a few central tracks dominate, and was dropped.
No pooling of a candidate's tracks before scoring, so its score doesn't depend on how many tracks
it has. The artist goes to the profile it matches best, and the profile tracks it was closest to
are kept as the explanation ("sounds like").
"""
import json
from collections import defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
PROFILES_DIR = ROOT / "data" / "profiles"
PROFILE_NAMES = ("grit", "alt", "eso")
PROFILE_DESCRIPTIONS = {
    "grit": "heavy / stoner / hard guitar rock",
    "alt": "guitar indie / alternative",
    "eso": "quiet / experimental",
}
SCORING_METHOD = "playlist"   # or "closest" (K closest profile tracks)
K_CLOSEST = 5
SOUNDS_LIKE_N = 3


def _unit(X: np.ndarray) -> np.ndarray:
    X = np.asarray(X, dtype=np.float64)
    n = np.linalg.norm(X, axis=-1, keepdims=True)
    return X / np.where(n == 0, 1, n)


class Profiles:
    def __init__(self, tracks: dict[str, list[str]], embeddings: dict[str, np.ndarray],
                 reference: np.ndarray, version: str = "adhoc", norm: dict | None = None):
        self.version = version
        self.norm = norm  # {profile: {"mean": float, "sd": float}} or None for raw similarity
        self.names = list(embeddings)
        self.tracks = tracks
        self.reference = np.asarray(reference, dtype=np.float64)
        self.unit = {p: _unit(embeddings[p] - self.reference) for p in self.names}
        self.centroid_unit = {p: _unit(self.unit[p].mean(axis=0)) for p in self.names}

    @classmethod
    def load(cls, version: str, root: Path = PROFILES_DIR) -> "Profiles":
        d = root / version
        ref = d / "reference.npz"
        if not ref.exists():
            raise FileNotFoundError(f"{ref} missing -- run src/freeze_profiles.py {version} first")
        tracks, embs = {}, {}
        for p in PROFILE_NAMES:
            z = np.load(d / f"{p}.npz", allow_pickle=True)
            tracks[p], embs[p] = [str(x) for x in z["filenames"]], z["embeddings"]
        norm = json.loads((d / "norm.json").read_text())["profiles"] if (d / "norm.json").exists() else None
        return cls(tracks, embs, np.load(ref)["mean"], version=version, norm=norm)

    def score(self, track_embeddings: list[np.ndarray], method: str = SCORING_METHOD,
              k: int = K_CLOSEST) -> dict:
        """{"scores": {profile: float}, "raw": {profile: similarity}, "profile": best, "score": best
        score, "margin": over the runner-up, "sounds_like": [profile tracks]} -- or None scores if there
        are no tracks. "scores" are normalised when the version has norm.json, else equal to "raw"."""
        if len(track_embeddings) == 0:
            return {"scores": {}, "raw": {}, "profile": None, "score": None, "margin": None, "sounds_like": []}
        if method not in ("playlist", "closest"):
            raise ValueError(f"unknown scoring method {method!r}")
        V = _unit(np.asarray(track_embeddings) - self.reference)
        scores, closeness = {}, {}
        for p in self.names:
            S = V @ self.unit[p].T                       # candidate tracks x profile tracks
            kk = min(k, S.shape[1])
            if method == "playlist":
                scores[p] = float((V @ self.centroid_unit[p]).mean())
            else:
                scores[p] = float(np.sort(S, axis=1)[:, -kk:].mean())
            # explanation: how strongly each profile track was among a candidate track's K closest
            agg = defaultdict(float)
            for row in S:
                for j in np.argsort(row)[-kk:]:
                    agg[j] += float(row[j])
            closeness[p] = agg
        raw = dict(scores)
        if self.norm:
            scores = {p: (raw[p] - self.norm[p]["mean"]) / self.norm[p]["sd"] for p in self.names}
        ranked = sorted(scores, key=scores.get, reverse=True)
        best = ranked[0]
        margin = scores[best] - scores[ranked[1]] if len(ranked) > 1 else None
        top_tracks = sorted(closeness[best], key=closeness[best].get, reverse=True)[:SOUNDS_LIKE_N]
        return {"scores": scores, "raw": raw, "profile": best, "score": scores[best], "margin": margin,
                "sounds_like": [self.tracks[best][j] for j in top_tracks]}


def write_manifest(version_dir: Path, manifest: dict) -> None:
    (version_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False))
