"""Offline tests for taste scoring (whole-playlist and closest-K, reference subtraction, explanation)."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
from taste import Profiles


def _cluster(center, n, rng, noise=0.1):
    return center + rng.normal(0, noise, (n, center.size))


def _profiles(rng, dim=32):
    centers = {p: rng.normal(size=dim) for p in ("grit", "alt", "eso")}
    embs = {p: _cluster(c, 8, rng) for p, c in centers.items()}
    tracks = {p: [f"{p}-artist - song {i}" for i in range(8)] for p in centers}
    ref = np.concatenate(list(embs.values())).mean(axis=0)
    return Profiles(tracks, embs, ref), centers, embs


@pytest.mark.parametrize("method", ["playlist", "closest"])
def test_candidate_goes_to_the_profile_it_sounds_like(method):
    rng = np.random.default_rng(0)
    prof, centers, _ = _profiles(rng)
    s = prof.score(list(_cluster(centers["eso"], 4, rng)), method=method)
    assert s["profile"] == "eso" and s["margin"] > 0
    assert all(t.startswith("eso-") for t in s["sounds_like"]) and len(s["sounds_like"]) == 3


def test_sounds_like_names_the_closest_profile_track():
    rng = np.random.default_rng(1)
    prof, _, embs = _profiles(rng)
    s = prof.score([embs["alt"][5] + rng.normal(0, 0.01, embs["alt"][5].shape)])
    assert s["sounds_like"][0] == "alt-artist - song 5"


@pytest.mark.parametrize("method", ["playlist", "closest"])
def test_score_does_not_depend_on_track_count(method):
    rng = np.random.default_rng(2)
    prof, centers, _ = _profiles(rng)
    one = _cluster(centers["grit"], 1, rng)
    assert np.isclose(prof.score(list(one), method=method)["score"],
                      prof.score(list(np.repeat(one, 5, axis=0)), method=method)["score"])


def test_whole_playlist_score_is_similarity_to_the_centroid():
    rng = np.random.default_rng(4)
    prof, centers, _ = _profiles(rng)
    v = _cluster(centers["alt"], 1, rng)[0]
    u = (v - prof.reference) / np.linalg.norm(v - prof.reference)
    assert np.isclose(prof.score([v])["scores"]["alt"], u @ prof.centroid_unit["alt"])


def test_no_tracks_means_no_score():
    rng = np.random.default_rng(3)
    prof, _, _ = _profiles(rng)
    assert prof.score([])["profile"] is None


def test_norm_turns_similarity_into_pool_standard_deviations():
    rng = np.random.default_rng(5)
    prof, centers, _ = _profiles(rng)
    v = list(_cluster(centers["alt"], 2, rng))
    raw = prof.score(v)["raw"]
    prof.norm = {p: {"mean": 0.1, "sd": 0.2} for p in prof.names}
    s = prof.score(v)
    assert s["raw"] == raw
    assert all(np.isclose(s["scores"][p], (raw[p] - 0.1) / 0.2) for p in prof.names)


def test_norm_stops_a_broad_profile_winning_by_default():
    rng = np.random.default_rng(6)
    prof, centers, _ = _profiles(rng)
    v = list(_cluster(centers["alt"], 2, rng))
    raw = prof.score(v)["raw"]
    # a profile the whole pool sits close to: high average, so the same raw score means less
    prof.norm = {p: {"mean": 0.0, "sd": 1.0} for p in prof.names}
    prof.norm["eso"] = {"mean": raw["alt"] + 0.5, "sd": 1.0}
    assert prof.score(v)["profile"] == "alt"


def test_load_reads_norm_json(tmp_path):
    rng = np.random.default_rng(7)
    prof, _, embs = _profiles(rng)
    for p in prof.names:
        np.savez(tmp_path / f"{p}.npz", filenames=prof.tracks[p], embeddings=embs[p])
    np.savez(tmp_path / "reference.npz", mean=prof.reference)
    assert Profiles.load(tmp_path.name, root=tmp_path.parent).norm is None
    import json
    (tmp_path / "norm.json").write_text(json.dumps({"profiles": {p: {"mean": 0, "sd": 1} for p in prof.names}}))
    assert Profiles.load(tmp_path.name, root=tmp_path.parent).norm["eso"]["sd"] == 1
