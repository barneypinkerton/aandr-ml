# aandr-ml

A taste-based A&R scouting tool: each day it takes the fastest-growing emerging artists in a set of
genres and ranks them by how closely their music matches a label's taste, using audio embeddings
rather than chart metrics alone.

The proof of concept runs on my own taste, as if I were head of an indie rock label. The code is
built so other labels could plug in their own taste profiles and settings.

**Status:** in development. Taste profiles, matching and scoring work end to end (tested on Apple
Music editorial playlists as a stand-in candidate pool); the daily Chartmetric pull is being built.

## How it works

```
Chartmetric growth lists ─→ genre filter, size, career stage ─→ daily candidate pool
                                                                       │
                         Apple Music API: each artist's top songs ◄───┘
                                         │
                     30-second previews ─→ EffNet audio embeddings
                                         │
  three taste profiles (my playlists) ──→ similarity per profile ─→ top artists per profile
```

- **Taste:** three Apple Music playlists of 20–30 songs each, one per corner of the label's taste:
  **grit** (heavy, stoner and hard guitar rock), **alt** (guitar indie and alternative) and **eso**
  (quiet and experimental). Each song's 30-second preview is embedded with
  [Essentia's Discogs-EffNet](https://essentia.upf.edu/models.html) model. The profiles are frozen
  for the length of a study, with a version recorded on every result.
- **Candidates:** artists with the biggest 7-day % growth in Spotify listeners and followers and in
  social followers, from [Chartmetric](https://chartmetric.com)'s API, filtered to the label's
  genres, a minimum size, and emerging career stages.
- **Audio:** each candidate is resolved to an exact Apple Music artist ID (from Chartmetric where
  it has one), and their top songs are embedded the same way.
- **Scoring:** a common reference average is subtracted from every embedding (otherwise scores
  mostly measure "sounds like guitar music"). Each candidate track is compared with each profile's
  whole playlist; the scores are averaged across the candidate's tracks, and the artist is assigned
  to the profile it matches best. The profile songs it sounds closest to are kept as an
  explanation ("sounds like: ...").
- **Evaluation:** a daily blind listening test mixes flagged artists with random in-genre ones;
  ratings are compared against later growth.

## Why matching is harder than it sounds

Catalog search is fuzzy full-text search, not exact lookup. An early version of this matcher
(on the free iTunes Search API) silently paired short or generic titles with the wrong song
(e.g. "Kings of Leon - Genius" matched a Roger Miller cover; a Dean Blunt track called "50 CENT"
matched a different Dean Blunt track called "100"). A wrong 30-second clip embeds as a wrong point
in similarity space with no error thrown.

So matching validates artist, normalized title *and* track duration before accepting a song
(widening the duration window only when the album name matches too), and penalizes live, remix
and sped-up versions the playlist didn't ask for.

Candidate artists are a harder version of the same problem, since emerging artists often share a
name. Exact Apple Music IDs are used wherever possible; the name-search fallback tells namesakes
apart by genre and spelling and leaves them unscored rather than guessing. Since a wrong track
still embeds without error, each artist's tracks are also checked against each other, and a track
that doesn't sound like the rest is dropped as a likely mismatch.

## Code

- `src/apple_music.py`: Apple Music API client (developer token, catalog search, artist top
  songs, playlists) and the song and artist matching.
- `src/embed.py`: preview download, EffNet embeddings, outlier-track pruning.
- `src/taste.py`: taste profiles and scoring.
- `src/freeze_profiles.py`: build and freeze a profile version from playlist exports.
- `src/dry_run.py`: end-to-end run with Apple Music editorial playlists as the candidate pool.
- `scripts/`: API checks, including a one-off Chartmetric probe.

## Data

This repo ships code and methodology, not data. Chartmetric's terms don't allow redistributing
their data, so nothing pulled from the API is committed, and my playlists and listening history
stay local.

## Setup

```
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

Download the [Discogs-EffNet model](https://essentia.upf.edu/models.html) file, copy `.env.example`
to `.env` and fill in:

- `EFFNET_MODEL_PATH`: the model file;
- `APPLE_TEAM_ID`, `APPLE_KEY_ID`, `APPLE_PRIVATE_KEY_PATH`: a MusicKit key from the Apple
  Developer Program;
- `CHARTMETRIC_REFRESH_TOKEN`: a Chartmetric API refresh token.

Tests run offline (the APIs are stubbed):

```
python -m pytest tests
```
