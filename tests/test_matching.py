"""Offline tests for matching and outlier pruning. The Apple Music API is stubbed via monkeypatch."""
import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
import apple_music as ip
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

def _song(artist, title, album="X", ms=200_000, year="2020", url=None, song_id="1"):
    """An Apple Music catalog song resource."""
    url = f"https://p/{artist}/{title}/{album}" if url is None else url
    return {"id": str(song_id), "type": "songs", "attributes": {
        "artistName": artist, "name": title, "albumName": album, "durationInMillis": ms,
        "releaseDate": f"{year}-01-01", "previews": [{"url": url}] if url else []}}


def test_find_preview_url_prefers_album_and_studio_version(monkeypatch):
    results = [
        _song("Mumblr", "Sober (Live)", album="Live Set", url="live"),
        _song("Mumblr", "Sober", album="Compilation", year="2023", url="comp"),
        _song("Mumblr", "Sober", album="Full Album - EP", year="2019", url="original"),
    ]
    monkeypatch.setattr(ip, "search_songs", lambda term, *a, **kw: results)
    assert ip.find_preview_url("Sober", "Mumblr", duration_sec=200, album="Full Album", year=2019) == "original"


def test_find_preview_url_duration_is_a_hard_filter(monkeypatch):
    results = [_song("Dean Blunt", "50 CENT", ms=90_000, url="wrong-length")]
    monkeypatch.setattr(ip, "search_songs", lambda term, *a, **kw: results)
    assert ip.find_preview_url("50 CENT", "Dean Blunt", duration_sec=200) is None


def test_same_album_allows_a_different_master_length(monkeypatch):
    results = [_song("Bloc Party", "Banquet", album="Silent Alarm", ms=201_000, url="album"),
               _song("Bloc Party", "Banquet", album="Banquet - Single", ms=201_000, url="single")]
    monkeypatch.setattr(ip, "search_songs", lambda term, *a, **kw: results)
    assert ip.find_preview_url("Banquet", "Bloc Party", duration_sec=196, album="Silent Alarm") == "album"
    assert ip.find_preview_url("Banquet", "Bloc Party", duration_sec=196, album="Other") is None


def test_match_tracks_records_the_apple_song_id(monkeypatch):
    monkeypatch.setattr(ip, "search_songs", lambda term, *a, **kw: [_song("Kyuss", "One Inch Man", song_id="207915026")])
    [m] = ip.match_tracks([{"name": "One Inch Man", "artist": "Kyuss", "duration_sec": 200}], delay=0)
    assert m["apple_song_id"] == "207915026" and m["preview_url"]


# --- candidate side: find_artist_tracks ------------------------------------------------------

class FakeAppleMusic:
    """artists_by_store answers artist searches; songs_by_id answers top-songs requests."""

    def __init__(self, artists_by_store, songs_by_id):
        self.artists_by_store, self.songs_by_id = artists_by_store, songs_by_id
        self.calls = []

    def search_artists(self, term, store="US", limit=25):
        self.calls.append(("search", store))
        return self.artists_by_store.get(store, [])

    def top_songs(self, artist_id, store="US", limit=30):
        self.calls.append(("top", str(artist_id), store))
        return self.songs_by_id.get(str(artist_id), [])


def _artist(name, artist_id, *genres):
    return {"id": str(artist_id), "type": "artists", "attributes": {"name": name, "genreNames": [*genres, "Music"]}}


@pytest.fixture
def fake(monkeypatch):
    def install(artists_by_store, songs_by_id):
        f = FakeAppleMusic(artists_by_store, {str(k): v for k, v in songs_by_id.items()})
        monkeypatch.setattr(ip, "search_artists", f.search_artists)
        monkeypatch.setattr(ip, "top_songs", f.top_songs)
        return f
    return install


def test_namesakes_resolved_by_chartmetric_genre(fake):
    f = fake(
        {"GB": [_artist("Bloom", 10, "Worship"), _artist("Bloom", 20, "Alternative"),
                _artist("Bloom Twins", 30, "Pop")]},
        {20: [_song("Bloom", "Right One")], 10: [_song("Bloom", "Wrong One")]},
    )
    m = ip.find_artist_tracks("Bloom", country="United Kingdom",
                              genres=["Alternative", "UK Alternative", "Shoegaze"], delay=0)
    assert m["status"] == "ok" and m["artist_id"] == "20"
    assert [t["name"] for t in m["tracks"]] == ["Right One"]
    assert f.calls[0] == ("search", "GB")  # home storefront searched first


def test_known_apple_id_skips_search(fake):
    # Chartmetric gives itunes_artist_id for most artists: no name search, no namesake risk.
    f = fake({}, {2: [_song("Gooseberry", "Cattle"), _song("Gooseberry", "Golden")]})
    m = ip.find_artist_tracks("Gooseberry", country="US", genres=["Alternative"], artist_id=2, delay=0)
    assert m["status"] == "ok" and m["artist_id"] == "2"
    assert [t["name"] for t in m["tracks"]] == ["Cattle", "Golden"]
    assert not any(c[0] == "search" for c in f.calls)


def test_known_id_with_only_a_cover_is_not_scored(fake):
    # Real case (2026-12-16): BAILEN's only Apple "top song" was a bossa nova cover featuring them,
    # credited to other artists; the old fallback scored that cover as BAILEN.
    fake({}, {7: [_song("Bossa Nova Meets, Roberto Menescal & Claudio Duarte", "With a Little Help (with BAILEN)")]})
    m = ip.find_artist_tracks("BAILEN", country="US", artist_id=7, delay=0)
    assert m["status"] == "no_own_songs" and m["tracks"] == []


def test_known_id_under_a_consistent_other_name_is_flagged_alias(fake):
    # Real case: Indoor Pets' Apple songs are all credited to their former name, Get Inuit.
    fake({}, {8: [_song("Get Inuit", f"Song {i}") for i in range(4)]})
    m = ip.find_artist_tracks("Indoor Pets", country="GB", artist_id=8, delay=0)
    assert m["status"] == "alias" and m["apple_artist"] == "Get Inuit" and len(m["tracks"]) == 4


def test_scattered_other_artists_are_not_an_alias(fake):
    fake({}, {9: [_song("Someone", "A"), _song("Another", "B"), _song("Third & Fourth", "C")]})
    assert ip.find_artist_tracks("rob", artist_id=9, delay=0)["status"] == "no_own_songs"


def test_exact_spelling_breaks_genre_tie(fake):
    # Real case: "J.T.S" (Trance) vs "J.T.S." (Rock); Chartmetric lists both Trance and Australian Rock.
    fake({"AU": [_artist("J.T.S.", 1, "Rock"), _artist("J.T.S", 2, "Trance")]},
         {2: [_song("J.T.S", "Hard One")]})
    m = ip.find_artist_tracks("J.T.S", country="Australia", genres=["Trance", "Australian Rock"], delay=0)
    assert m["status"] == "ok" and m["artist_id"] == "2"


def test_tied_namesakes_without_songs_drop_out(fake):
    # Real case: two "Gooseberry"s; only one has songs with previews.
    fake({"US": [_artist("Gooseberry", 1, "Rock"), _artist("Gooseberry", 2, "Rock")]},
         {2: [_song("Gooseberry", "Cattle")]})
    m = ip.find_artist_tracks("Gooseberry", country="US", genres=["Rock", "Indie Rock"], delay=0)
    assert m["status"] == "ok" and m["artist_id"] == "2"


def test_namesakes_without_genre_signal_are_ambiguous(fake):
    fake({"US": [_artist("Bloom", 10, "Rock"), _artist("Bloom", 20, "Rock")]}, {})
    m = ip.find_artist_tracks("Bloom", country="United States", genres=["Jazz"], delay=0)
    assert m["status"] == "ambiguous" and m["tracks"] == []


def test_falls_back_to_us_storefront(fake):
    f = fake({"US": [_artist("Mumblr", 5, "Alternative")]}, {5: [_song("Mumblr", "Got It")]})
    m = ip.find_artist_tracks("Mumblr", country="Canada", genres=["Alternative"], delay=0)
    assert m["status"] == "ok" and m["storefront"] == "US"
    assert [c for c in f.calls if c[0] == "search"] == [("search", "CA"), ("search", "US")]


def test_tracks_filtered_deduped_and_canonical_first(fake):
    songs = [
        _song("Mumblr", "Sober (Live)", url="live"),
        _song("Other Artist", "Guest Spot", url="other"),  # different primary artist
        _song("Mumblr", "Sober", url="studio"),
        _song("Mumblr", "Got It", url="gotit"),
        _song("Mumblr", "No Preview", url=""),
    ]
    fake({"US": [_artist("Mumblr", 5, "Alternative")]}, {5: songs})
    m = ip.find_artist_tracks("Mumblr", country="United States", genres=["Alternative"], delay=0)
    assert [t["preview_url"] for t in m["tracks"]] == ["studio", "gotit"]


def test_single_namesake_with_wrong_genre_is_kept_but_flagged(fake):
    fake({"US": [_artist("Mumblr", 5, "Children's Music")]}, {5: [_song("Mumblr", "Lullaby")]})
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
