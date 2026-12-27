import hashlib
import logging
import os
from pathlib import Path

import numpy as np
import requests

logger = logging.getLogger(__name__)

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

# Calibrated on the taste profile (126 tracks): a track's cosine similarity to the mean of its own
# artist's other tracks has median 0.83 / 5th pct 0.53; a different artist's track against that
# mean has median 0.50. Below this, a candidate's track is treated as a probable mis-match.
OUTLIER_MIN_SIM = 0.5
# Median different-artist pair similarity is ~0.45 (same-artist 25th pct ~0.62): an artist whose
# kept tracks average below this probably isn't one artist.
LOW_COHERENCE = 0.45


def model_path() -> Path:
    """The EffNet model file, from EFFNET_MODEL_PATH (set in the environment or in .env)."""
    value = os.environ.get("EFFNET_MODEL_PATH")
    if not value:
        raise RuntimeError("EFFNET_MODEL_PATH isn't set. Put the path to the Discogs-EffNet .pb file in .env "
                           "(see .env.example) or export it in your shell.")
    path = Path(value).expanduser()
    if not path.is_file():
        raise RuntimeError(f"EFFNET_MODEL_PATH points at {path}, which doesn't exist.")
    return path


def _load_model():
    path = model_path()  # checked first, so a bad path fails before the slow TensorFlow import
    import essentia.standard as es

    return es.TensorflowPredictEffnetDiscogs(graphFilename=str(path), output="PartitionedCall:1")


def preview_cache_path(cache_dir: Path, url: str) -> Path:
    """Keyed by the preview URL itself, so a corrected match can never reuse a wrong clip."""
    return cache_dir / f"{hashlib.sha1(url.encode()).hexdigest()[:20]}.m4a"


def download_preview(url: str, dest: Path) -> Path | None:
    tmp = dest.with_suffix(".part")
    try:
        resp = requests.get(url, timeout=15)
        resp.raise_for_status()
        tmp.write_bytes(resp.content)
        tmp.replace(dest)  # atomic: an interrupted download never leaves a half-file in the cache
        return dest
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        logger.warning("Preview download failed for %s: %s", url, exc)
        return None


def embed_audio_file(audio_path: Path, model) -> np.ndarray | None:
    import essentia.standard as es

    try:
        loader = es.MonoLoader(filename=str(audio_path), sampleRate=16000, resampleQuality=4)
        audio = loader()
        if len(audio) == 0:
            return None
        embeddings = model(audio)
        if embeddings is None or len(embeddings) == 0:
            return None
        return np.mean(embeddings, axis=0).astype(np.float32)
    except Exception as exc:
        logger.warning("Embedding failed for %s: %s", audio_path, exc)
        return None


def embed_preview_url(url: str, cache_dir: Path, model) -> np.ndarray | None:
    path = preview_cache_path(cache_dir, url)
    if not path.exists() and download_preview(url, path) is None:
        return None
    emb = embed_audio_file(path, model)
    if emb is None:
        path.unlink(missing_ok=True)  # unreadable file: re-download next run instead of caching the failure
    return emb


def _unit(x: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(x, axis=-1, keepdims=True)
    return x / np.where(n == 0, 1, n)


def prune_outliers(
    embeddings: list[np.ndarray], min_sim: float = OUTLIER_MIN_SIM, min_keep: int = 2
) -> tuple[list[int], float | None]:
    """Repeatedly drop the track least similar to the mean of the artist's other tracks while it's
    below `min_sim`. Needs >= 3 tracks to tell which one is the odd one out. Returns the kept
    indices and the kept tracks' mean pairwise cosine similarity (None if < 2 tracks)."""
    U = _unit(np.asarray(embeddings, dtype=np.float32))
    keep = list(range(len(U)))

    while len(keep) > max(min_keep, 2):
        loo = [
            float(U[i] @ _unit(U[[j for j in keep if j != i]].mean(axis=0)))
            for i in keep
        ]
        worst = int(np.argmin(loo))
        if loo[worst] >= min_sim:
            break
        keep.pop(worst)

    if len(keep) < 2:
        return keep, None
    S = U[keep] @ U[keep].T
    coherence = float(S[np.triu_indices(len(keep), k=1)].mean())
    return keep, coherence


STYLE_EMBED_MODEL = "discogs-effnet-bs64-1.pb"           # kept next to EFFNET_MODEL_PATH
STYLE_HEAD_MODEL = "genre_discogs400-discogs-effnet-1.pb"
STYLE_LABELS = "genre_discogs400-discogs-effnet-1.json"


class Analyser:
    """One pass per preview: the taste embedding (Discogs-EffNet artist model, 1280 values) and the
    400 Discogs style probabilities (separate style model + head). Models load on first use.
    `delete_after` removes the clip once analysed, since only the numbers are kept."""

    def __init__(self, cache_dir: Path, delete_after: bool = True):
        self.cache_dir, self.delete_after = Path(cache_dir), delete_after
        self._models = None
        self._labels: list[str] | None = None

    @property
    def labels(self) -> list[str]:
        """The 400 style names (read from the head's .json; no models loaded)."""
        if self._labels is None:
            import json

            f = model_path().parent / STYLE_LABELS
            self._labels = json.loads(f.read_text())["classes"] if f.is_file() else []
        return self._labels

    def _load(self):
        if self._models is None:
            import essentia
            import essentia.standard as es

            essentia.log.warningActive = False
            artist = _load_model()
            md = model_path().parent
            style = None
            if (md / STYLE_EMBED_MODEL).is_file() and (md / STYLE_HEAD_MODEL).is_file():
                style = (es.TensorflowPredictEffnetDiscogs(graphFilename=str(md / STYLE_EMBED_MODEL),
                                                           output="PartitionedCall:1"),
                         es.TensorflowPredict2D(graphFilename=str(md / STYLE_HEAD_MODEL),
                                                input="serving_default_model_Placeholder",
                                                output="PartitionedCall:0"))
            else:
                logger.warning("Style models not found next to %s: style labels skipped", model_path())
            self._models = (artist, style)
        return self._models

    def top_styles(self, probs, k: int = 5) -> list:
        if probs is None or not self.labels:
            return []
        return [[self.labels[i], round(float(probs[i]), 3)] for i in np.argsort(probs)[::-1][:k]]

    def analyse(self, url: str):
        """(embedding, style_probs) for a preview URL, or (None, None) if it can't be fetched or read.
        style_probs is None if the style models aren't installed."""
        import essentia.standard as es

        artist, style = self._load()
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path = preview_cache_path(self.cache_dir, url)
        if not path.exists() and download_preview(url, path) is None:
            return None, None
        try:
            audio = es.MonoLoader(filename=str(path), sampleRate=16000, resampleQuality=4)()
            if len(audio) == 0:
                path.unlink(missing_ok=True)
                return None, None
            emb = np.mean(artist(audio), axis=0).astype(np.float32)
            probs = np.mean(style[1](style[0](audio)), axis=0).astype(np.float32) if style else None
        except Exception as exc:
            logger.warning("Analysis failed for %s: %s", url, exc)
            path.unlink(missing_ok=True)
            return None, None
        if self.delete_after:
            path.unlink(missing_ok=True)
        return emb, probs


def embed_preview_urls(tracks: list[dict], cache_dir: Path) -> list[dict]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    model = _load_model()
    results = []

    for i, t in enumerate(tracks, 1):
        preview_url = t.get("preview_url")
        emb = embed_preview_url(preview_url, cache_dir, model) if preview_url else None
        results.append({**t, "embedding": emb})
        if preview_url:
            print(f"[{i}/{len(tracks)}] {'OK' if emb is not None else 'SKIP'} {t.get('name') or t.get('artist')}")

    return results
