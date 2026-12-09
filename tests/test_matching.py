"""Offline tests for matching and outlier pruning. The iTunes API is stubbed via monkeypatch."""
import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
import itunes_preview as ip
from embed import preview_cache_path, prune_outliers


# --- artist / title matching ---------------------------------------------------------------

@pytest.mark.parametrize("result, query, expected", [
    ("Dean Blunt", "Dean Blunt", True),
    ("The Strokes", "Strokes", True),                  # leading "The" is ignored
    ("Simon & Garfunkel", "Simon and Garfunkel", True),
    ("Mumblr & Friend", "Mumblr", True),               # query is one credited artist of a collab
    ("Vanilla Ice", "Ice", False),                     # the old substring bug
    ("Iceage", "Ice", False),
    ("", "Anyone", False),                             # empty used to match everything
])
def test_artist_matches(result, query, expected):
    assert ip._artist_matches(result, query) is expected


@pytest.mark.parametrize("result, query, expected", [
    ("1000 Nights", "100", False),     # short title no longer substring-matches
    ("100", "50 CENT", False),
    ("Sober (Live)", "Sober", True),   # tag stripped for matching; ranked down separately
    ("Reptilia - Remastered", "Reptilia", True),
    ("夜に駆ける", "夜に駆ける", True),   # non-Latin titles used to normalize to "" and never match
    ("夜に駆ける", "群青", False),
    ("Incinerate (Single Version)", "Incinerate", True),
])
def test_title_matches(result, query, expected):
    assert ip._title_matches(result, query) is expected


def test_alt_version_detection():
    assert ip._is_alt_version("Sober (Live at Brixton)")
    assert ip._is_alt_version("Sober - Sped Up")
    assert not ip._is_alt_version("Sober (feat. Someone)")
    assert not ip._is_alt_version("Live Forever")  # "live" in the title itself isn't a version tag


# --- taste side: find_preview_url ranking ----------------------------------------------------

def _song(artist, title, album="X", ms=200_000, year="2020", url=None, artist_id=1, track_id=None,
          genre="Alternative"):
    return {"wrapperType": "track", "primaryGenreName": genre, "artistName": artist, "trackName": title, "collectionName": album,
            "trackTimeMillis": ms, "releaseDate": f"{year}-01-01T00:00:00Z", "artistId": artist_id,
            "trackId": track_id, "previewUrl": url or f"https://p/{artist}/{title}/{album}"}


def test_find_preview_url_prefers_album_and_studio_version(monkeypatch):
    results = [
        _song("Mumblr", "Sober (Live)", album="Live Set", url="live"),
        _song("Mumblr", "Sober", album="Compilation", year="2023", url="comp"),
        _song("Mumblr", "Sober", album="Full Album - EP", year="2019", url="original"),
    ]
    monkeypatch.setattr(ip, "_search", lambda params, **kw: {"results": results})
    assert ip.find_preview_url("Sober", "Mumblr", duration_sec=200, album="Full Album", year=2019) == "original"


def test_find_preview_url_duration_is_a_hard_filter(monkeypatch):
    results = [_song("Dean Blunt", "50 CENT", ms=90_000, url="wrong-length")]
    monkeypatch.setattr(ip, "_search", lambda params, **kw: {"results": results})
    assert ip.find_preview_url("50 CENT", "Dean Blunt", duration_sec=200) is None


# --- candidate side: find_artist_tracks ------------------------------------------------------

class FakeITunes:
    """artists_by_store answers entity=musicArtist searches, songs_by_store answers entity=song
    searches, songs_by_id answers lookups."""

    def __init__(self, artists_by_store, songs_by_id, songs_by_store=None):
        self.artists_by_store = artists_by_store
        self.songs_by_id = songs_by_id
        self.songs_by_store = songs_by_store or {}
        self.calls = []

    def search(self, params, **kw):
        store, entity = params.get("country"), params.get("entity")
        self.calls.append((entity, store))
        source = self.songs_by_store if entity == "song" else self.artists_by_store
        return {"results": source.get(store, [])}

    def lookup(self, params, **kw):
        self.calls.append(("lookup", params["id"]))
        wrapper = {"wrapperType": "artist", "artistId": params["id"]}
        return {"results": [wrapper, *self.songs_by_id.get(params["id"], [])]}


def _artist(name, artist_id, genre):
    return {"wrapperType": "artist", "artistName": name, "artistId": artist_id, "primaryGenreName": genre}


@pytest.fixture
def fake(monkeypatch):
    def install(artists_by_store, songs_by_id, songs_by_store=None):
        f = FakeITunes(artists_by_store, songs_by_id, songs_by_store)
        monkeypatch.setattr(ip, "_search", f.search)
        monkeypatch.setattr(ip, "_lookup", f.lookup)
        return f
    return install


def test_namesakes_resolved_by_chartmetric_genre(fake):
    f = fake(
        {"GB": [_artist("Bloom", 10, "Worship"), _artist("Bloom", 20, "Alternative"),
                _artist("Bloom Twins", 30, "Pop")]},
        {20: [_song("Bloom", "Right One", artist_id=20, track_id=1)],
         10: [_song("Bloom", "Wrong One", artist_id=10, track_id=2)]},
    )
    m = ip.find_artist_tracks("Bloom", country="United Kingdom",
                              genres=["Alternative", "UK Alternative", "Shoegaze"], delay=0)
    assert m["status"] == "ok" and m["artist_id"] == 20
    assert [t["name"] for t in m["tracks"]] == ["Right One"]
    assert f.calls[0] == ("song", "GB")  # home storefront searched first


def test_artist_only_found_by_song_search(fake):
    # Real case: artist search for "Gooseberry" returns only a namesake with no songs of its own;
    # the actual artist (a different artistId) only shows up in song search.
    real = [_song("Gooseberry", t, artist_id=2, track_id=k) for k, t in enumerate(["Cattle", "Golden"])]
    f = fake({"US": [_artist("Gooseberry", 1, "Alternative")]},
             {1: [_song("GelattoMusic", "Chloe Castro (feat. Gooseberry)", artist_id=9)]},
             songs_by_store={"US": real})
    m = ip.find_artist_tracks("Gooseberry", country="United States", genres=["Alternative", "Indie"], delay=0)
    assert m["status"] == "ok" and m["artist_id"] == 2
    assert [t["name"] for t in m["tracks"]] == ["Cattle", "Golden"]


def test_exact_spelling_breaks_genre_tie(fake):
    # Real case: "J.T.S" (Trance) vs "J.T.S." (Rock); Chartmetric lists both Trance and Australian Rock.
    fake({"AU": [_artist("J.T.S.", 1, "Rock"), _artist("J.T.S", 2, "Trance")]},
         {2: [_song("J.T.S", "Hard One", artist_id=2)]})
    m = ip.find_artist_tracks("J.T.S", country="Australia", genres=["Trance", "Australian Rock"], delay=0)
    assert m["status"] == "ok" and m["artist_id"] == 2


def test_song_search_hits_skip_the_lookup_call(fake):
    songs = [_song("Mumblr", t, artist_id=5) for t in ["A1", "B2", "C3"]]
    f = fake({"US": [_artist("Mumblr", 5, "Alternative")]}, {}, songs_by_store={"US": songs})
    m = ip.find_artist_tracks("Mumblr", n=3, country="US", genres=["Alternative"], delay=0)
    assert len(m["tracks"]) == 3 and not any(c[0] == "lookup" for c in f.calls)


def test_namesakes_without_genre_signal_are_ambiguous(fake):
    fake({"US": [_artist("Bloom", 10, "Rock"), _artist("Bloom", 20, "Rock")]}, {})
    m = ip.find_artist_tracks("Bloom", country="United States", genres=["Jazz"], delay=0)
    assert m["status"] == "ambiguous" and m["tracks"] == []


def test_falls_back_to_us_storefront(fake):
    f = fake({"US": [_artist("Mumblr", 5, "Alternative")]},
             {5: [_song("Mumblr", "Got It", artist_id=5, track_id=1)]})
    m = ip.find_artist_tracks("Mumblr", country="Canada", genres=["Alternative"], delay=0)
    assert m["status"] == "ok" and m["storefront"] == "US"
    assert [c for c in f.calls if c[0] == "musicArtist"] == [("musicArtist", "CA"), ("musicArtist", "US")]


def test_lookup_tracks_filtered_deduped_and_canonical_first(fake):
    songs = [
        _song("Mumblr", "Sober (Live)", artist_id=5, url="live"),
        _song("Other Artist", "Guest Spot", artist_id=99, url="other"),  # different primary artist
        _song("Mumblr", "Sober", artist_id=5, url="studio"),
        _song("Mumblr", "Got It", artist_id=5, url="gotit"),
        {**_song("Mumblr", "No Preview", artist_id=5), "previewUrl": None},
    ]
    fake({"US": [_artist("Mumblr", 5, "Alternative")]}, {5: songs})
    m = ip.find_artist_tracks("Mumblr", country="United States", genres=["Alternative"], delay=0)
    assert [t["preview_url"] for t in m["tracks"]] == ["studio", "gotit"]


def test_single_namesake_with_wrong_genre_is_kept_but_flagged(fake):
    fake({"US": [_artist("Mumblr", 5, "Children's Music")]},
         {5: [_song("Mumblr", "Lullaby", artist_id=5)]})
    m = ip.find_artist_tracks("Mumblr", country="US", genres=["Alternative", "Punk"], delay=0)
    assert m["status"] == "genre_mismatch" and len(m["tracks"]) == 1


def test_superstring_artist_names_never_resolve(fake):
    fake({"US": [_artist("Vanilla Ice", 1, "Hip-Hop/Rap")]}, {})
    assert ip.find_artist_tracks("Ice", country="US", delay=0)["status"] == "not_found"


# --- caches ----------------------------------------------------------------------------------

def test_old_format_match_cache_is_ignored(tmp_path):
    p = tmp_path / "cache.json"
    p.write_text(json.dumps({"Mumblr": [{"name": "x", "preview_url": "y"}]}))  # v1: artist -> tracks
    assert ip.load_match_cache(p) == {}
    ip.save_match_cache(p, {"Mumblr": {"status": "ok", "tracks": []}})
    assert ip.load_match_cache(p) == {"Mumblr": {"status": "ok", "tracks": []}}


def test_preview_cache_keyed_by_url_not_name(tmp_path):
    a = preview_cache_path(tmp_path, "https://audio/one.m4a")
    b = preview_cache_path(tmp_path, "https://audio/two.m4a")
    assert a != b and a == preview_cache_path(tmp_path, "https://audio/one.m4a")


# --- outlier pruning -------------------------------------------------------------------------

def _near(base, rng, noise=0.15):
    v = base + rng.normal(0, noise, base.shape)
    return v / np.linalg.norm(v)


def test_prune_outliers_drops_the_namesake_track():
    rng = np.random.default_rng(0)
    artist, other = rng.normal(size=64), rng.normal(size=64)
    embs = [_near(artist, rng) for _ in range(4)] + [_near(other, rng)]
    keep, coherence = prune_outliers(embs)
    assert keep == [0, 1, 2, 3]
    assert coherence > 0.8


def test_prune_outliers_keeps_consistent_artist_and_needs_three_tracks():
    rng = np.random.default_rng(1)
    artist = rng.normal(size=64)
    assert prune_outliers([_near(artist, rng) for _ in range(5)])[0] == [0, 1, 2, 3, 4]
    two = [_near(artist, rng), _near(rng.normal(size=64), rng)]
    keep, coherence = prune_outliers(two)
    assert keep == [0, 1] and coherence < 0.45  # can't tell which is wrong -> keep, but flag
