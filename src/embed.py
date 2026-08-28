import logging
from pathlib import Path

import numpy as np
import requests

logger = logging.getLogger(__name__)

MODEL_PATH = Path("/Users/barneypinkerton/Projects/DiscogsData/embeddings/discogs_artist_embeddings-effnet-bs64-1.pb")


def _load_model():
    import essentia.standard as es

    return es.TensorflowPredictEffnetDiscogs(graphFilename=str(MODEL_PATH), output="PartitionedCall:1")


def download_preview(url: str, dest: Path) -> Path | None:
    try:
        resp = requests.get(url, timeout=15)
        resp.raise_for_status()
        dest.write_bytes(resp.content)
        return dest
    except Exception as exc:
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


def embed_preview_urls(tracks: list[dict], cache_dir: Path) -> list[dict]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    model = _load_model()
    results = []

    for i, t in enumerate(tracks, 1):
        preview_url = t.get("preview_url")
        if not preview_url:
            results.append({**t, "embedding": None})
            continue

        safe_name = "".join(c if c.isalnum() else "_" for c in f"{t.get('artist','')}_{t.get('name','')}")[:100]
        audio_path = cache_dir / f"{safe_name}.m4a"
        if not audio_path.exists():
            downloaded = download_preview(preview_url, audio_path)
            if downloaded is None:
                results.append({**t, "embedding": None})
                continue

        emb = embed_audio_file(audio_path, model)
        results.append({**t, "embedding": emb})
        print(f"[{i}/{len(tracks)}] {'OK' if emb is not None else 'SKIP'} {t.get('name') or t.get('artist')}")

    return results


def embed_artists_multi(artists: list[dict], cache_dir: Path) -> list[dict]:
    """Embed each artist's list of candidate tracks and mean-pool into one artist-level vector."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    model = _load_model()
    results = []

    for i, a in enumerate(artists, 1):
        tracks = a.get("tracks", [])
        track_embeddings = []
        embedded_names = []

        for j, t in enumerate(tracks):
            preview_url = t.get("preview_url")
            if not preview_url:
                continue

            safe_name = "".join(c if c.isalnum() else "_" for c in f"{a['artist']}_{t.get('name','')}")[:100]
            audio_path = cache_dir / f"{safe_name}.m4a"
            if not audio_path.exists():
                if download_preview(preview_url, audio_path) is None:
                    continue

            emb = embed_audio_file(audio_path, model)
            if emb is not None:
                track_embeddings.append(emb)
                embedded_names.append(t.get("name"))

        artist_embedding = np.mean(track_embeddings, axis=0).astype(np.float32) if track_embeddings else None
        results.append({**a, "embedding": artist_embedding, "embedded_tracks": embedded_names})
        print(f"[{i}/{len(artists)}] {a['artist']}: {len(track_embeddings)}/{len(tracks)} tracks embedded")

    return results
