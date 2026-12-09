# aandr-ml

A content-based A&R discovery pipeline: it scores emerging artists from Chartmetric's Rising
Index against my own listening taste, using audio embeddings rather than just chart metrics.

**Full write-up with results and visualizations: [walkthrough.ipynb](walkthrough.ipynb)**

## The idea

Chartmetric's Rising Index scores ~450K emerging artists across seven growth/curation signals
to flag long-term potential. That's useful for finding artists who are *rising*, but it says
nothing about whether their music actually sounds like something I'd like. This project adds
that second axis: for each candidate artist, pull a handful of their tracks, embed them with a
genre-aware audio model, and compare against a taste profile built from my own listening
history.

```
Apple Music playlist export ──┐
                               ├─→ Apple Music previews ─→ EffNet embeddings ─→ cosine similarity
Chartmetric Rising Index CSV ─┘                                                       │
                                                                                       ▼
                                                                        ranked, taste-matched artists
```

- **Taste profile**: my own liked playlist, matched to 30-second preview clips via the Apple Music
  API (catalog search; a developer token from an Apple Developer Program key), embedded with [Essentia's EffNet](https://essentia.upf.edu/models.html)
  (a Discogs-genre-trained audio model), mean-pooled into a single centroid vector.
- **Candidates**: Chartmetric Rising Index exports (manually downloaded through their UI --
  see *Data* below), matched the same way, up to 5 tracks per artist mean-pooled into one
  vector each.
- **Scoring**: cosine similarity between each candidate and the taste centroid. Results and
  Chartmetric's own metrics are stored side by side in SQLite, one snapshot per month, so the
  same artist can be tracked over time.

## Why this was harder than it sounds

Catalog search is fuzzy full-text search, not exact lookup -- an early (iTunes Search API)
version of this matcher silently paired short/generic titles with the wrong song entirely
(e.g. "Kings of Leon - Genius" matched a Roger Miller cover; a Dean Blunt track called "50 CENT"
matched a different Dean Blunt track called "100"). A wrong 30-second clip embeds as a wrong
point in similarity space with no error thrown -- the pipeline runs fine and just quietly
produces bad results.

The notebook covers this in more detail, but the short version: matching now validates artist,
normalized title, *and* track duration (from the export's own duration column, checked against
`durationInMillis` in the API response; widened to +/-8 s only when the album name matches too)
before accepting a match. The early version was on the free iTunes Search API, which also simply
missed ~15% of tracks; the Apple Music API finds them.

Candidate artists are a harder version of the same problem, since there's no known track to check
against -- just a name, and emerging artists often share one. So each Chartmetric artist is resolved
to a single Apple Music artist ID (taken straight from Chartmetric when it has one; otherwise exact
normalized name, searched in the artist's home storefront first),
with namesakes told apart by Chartmetric's genres and left unscored when they can't be, rather than
pooling several artists' songs into one vector. Then, since a wrong track still embeds without error,
each artist's tracks are checked against each other: a track that doesn't sound like the rest of that
artist's tracks is dropped as a likely mis-match, and artists whose tracks don't cohere are flagged
(`match_status`, `track_coherence`, `dropped_tracks` columns in the DB).

## Data

This repo ships code and methodology, not data. Two reasons:

1. **Chartmetric's ToS** prohibits redistributing exported data -- the August 2026 CSVs used here
   were exported manually through their UI via my university's (NYU) Chartmetric access, and are
   not committed. The API-based pipeline uses my own personal API subscription.
2. My personal listening history/taste profile also isn't included, though it's less of a
   licensing issue and more that it's just mine.

To reproduce: export a Chartmetric Rising Index view as CSV, export an Apple Music playlist
(File -> Library -> Export Playlist -> Text), and point the scripts in `src/` at them. See the
notebook for the exact commands.

## Setup

```
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

Requires the [Discogs-EffNet model](https://essentia.upf.edu/models.html) file downloaded
locally. Copy `.env.example` to `.env` and set `EFFNET_MODEL_PATH` to it (or export the variable
in your shell), plus `APPLE_TEAM_ID`, `APPLE_KEY_ID` and `APPLE_PRIVATE_KEY_PATH` (a MusicKit key
from the Apple Developer Program) for catalog search.

Matching and outlier-pruning tests run offline (the Apple Music API is stubbed):

```
python -m pytest tests
```
