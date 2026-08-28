# aandr-ml

A content-based A&R discovery pipeline: it scores emerging artists from Chartmetric's Rising
Index against my own listening taste, using audio embeddings rather than just chart metrics.

**Full write-up with results and visualizations: [notebooks/walkthrough.ipynb](notebooks/walkthrough.ipynb)**

## The idea

Chartmetric's Rising Index scores ~450K emerging artists across seven growth/curation signals
to flag long-term potential. That's useful for finding artists who are *rising*, but it says
nothing about whether their music actually sounds like something I'd like. This project adds
that second axis: for each candidate artist, pull a handful of their tracks, embed them with a
genre-aware audio model, and compare against a taste profile built from my own listening
history.

```
Apple Music playlist export ──┐
                               ├─→ iTunes preview clips ─→ EffNet embeddings ─→ cosine similarity
Chartmetric Rising Index CSV ─┘                                                       │
                                                                                       ▼
                                                                        ranked, taste-matched artists
```

- **Taste profile**: my own liked playlist, matched to 30-second preview clips via the (free,
  public) iTunes Search API, embedded with [Essentia's EffNet](https://essentia.upf.edu/models.html)
  (a Discogs-genre-trained audio model), mean-pooled into a single centroid vector.
- **Candidates**: Chartmetric Rising Index exports (manually downloaded through their UI --
  see *Data* below), matched the same way, up to 5 tracks per artist mean-pooled into one
  vector each.
- **Scoring**: cosine similarity between each candidate and the taste centroid. Results and
  Chartmetric's own metrics are stored side by side in SQLite, one snapshot per month, so the
  same artist can be tracked over time.

## Why this was harder than it sounds

The iTunes Search API is free but does fuzzy full-text search, not exact lookup -- an early
version of this matcher silently paired short/generic titles with the wrong song entirely
(e.g. "Kings of Leon - Genius" matched a Roger Miller cover; a Dean Blunt track called "50 CENT"
matched a different Dean Blunt track called "100"). A wrong 30-second clip embeds as a wrong
point in similarity space with no error thrown -- the pipeline runs fine and just quietly
produces bad results.

The notebook covers this in more detail, but the short version: matching now validates artist,
normalized title, *and* track duration (from the export's own duration column, checked against
`trackTimeMillis` in the API response) before accepting a match, and a separate verification
pass cross-checks matches independently to catch anything the primary matcher's own logic might
rationalize past itself.

## Data

This repo ships code and methodology, not data. Two reasons:

1. **Chartmetric's ToS** prohibits redistributing exported data -- the CSVs used here were
   pulled manually through their UI under my own paid account and are not committed.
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
locally; update `MODEL_PATH` in `src/embed.py` to point at it.
