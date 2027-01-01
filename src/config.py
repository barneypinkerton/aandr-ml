"""Settings for the daily pipeline (PLAN.md). Secrets and credit budgets live in .env, not here."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DB_PATH = DATA / "aandr.db"
BLIND_DIR = DATA / "blind"                    # one rating sheet per day (names and Apple links only)
AUDIO_CACHE = DATA / "preview_cache" / "daily"
# Saved /api/genres response, used to seed the genres table without spending a credit.
GENRES_SNAPSHOT = DATA / "raw" / "chartmetric_probe" / "2026-12-15_194937" / "02_genres.json"

# Study runs (kind "daily") are refused before this date; use --kind rehearsal to try a full run.
STUDY_START = "2027-01-01"

# Catch-up (catchup.py): launchd checks at 8am, at login and hourly; a check runs today's study run
# only if it's due. Battery: wait for mains power until BATTERY_OK_FROM, then run anyway.
DAILY_START = "08:00"
BATTERY_OK_FROM = "12:00"
MAX_ATTEMPTS = 3                 # runs started per day before the checks give up (failures only)

# --- Candidate pool (PLAN.md, "Daily candidate pool") ---
# chartmetric.POOL_GENRES and GROWTH_METRICS hold the genre list and the five ranking metrics.
LIST_LIMIT = 100                 # rows per growth list (1 credit per list)
MIN_LISTENERS = 1000             # Spotify monthly listeners
# Career stages kept: chartmetric.KEEP_CAREER_STAGES. Genre screen: chartmetric.passes_genre_screen.

# --- Matching (PLAN.md, "Audio and matching": the ID rule, 2026-12-18) ---
SONGS_PER_ARTIST = 5
ACCEPT_NAME_MATCH = {"ok", "genre_mismatch"}       # name-search results kept without buying IDs
BUY_IDS_FOR = {"ambiguous", "not_found"}           # name-search results that need Chartmetric's ID
# Shown to the user (shortlist, blind test) only if: status ok/genre_mismatch and the Apple ID was
# confirmed against Chartmetric's, or status ok where Chartmetric has no usable Apple ID.
SHOWABLE_STATUS = {"ok", "genre_mismatch"}
CONFIRMED_ID = {"match", "replaced"}
UNCONFIRMABLE_ID = {"cm_none", "cm_empty"}

# --- Audio ---
DELETE_AUDIO_AFTER_EMBED = True  # previews are ~1 MB each; embeddings and Apple song IDs are kept

# --- Taste ---
# The study's profile version (v4: user's eso edit, normalised). Final freeze before 2027-01-01.
PROFILE_VERSION = "2026-12-v4"
SHORTLIST_PER_PROFILE = 3
# Minimum similarity per profile: None during the calibration week (set from week 1's 75th percentile).
MIN_SCORE = {"grit": None, "alt": None, "eso": None}
# Skip artists already shortlisted on an earlier day, so each day's shortlist is new names.
SHORTLIST_ONCE = True
# Push-down (2026-12-27): in these profiles, artists whose main sound (the top audio-style label's
# parent, scores.artist_styles) is listed come after every other artist, so they're shortlisted only
# if there aren't enough others. Folk-tinged indie (folk as a second style) isn't affected.
PUSH_DOWN = {"eso": {"Folk, World, & Country"}}

# --- Blind test (PLAN.md, "Blind test") ---
BLIND_RANDOM = 3                 # plus 1 flagged artist per profile
# Random artists are drawn only from artists whose main sound is one of these (2026-12-27), so the
# test asks "does taste scoring beat a random rock artist?", not "beat the whole pool". Artists with
# no style labels are left out of the random draw.
BLIND_RANDOM_SOUNDS = {"Rock"}
# An artist not added to the "new music" playlist within this many days of its blind test counts as
# not liked (decided 2026-12-27). For the analysis: younger items are still open.
LIKE_WINDOW_DAYS = 7
# Study blind-test artists (who was flagged, their scores and shortlist rank) stay out of the Tableau
# extracts until this date (PLAN.md: hidden until February). Rehearsal results are already revealed.
BLIND_REVEAL_DATE = "2027-02-01"
