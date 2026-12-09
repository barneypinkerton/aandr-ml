import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from apple_music_export import DEFAULT_EXPORT, parse_export

DATA_DIR = Path(__file__).parent.parent / "data"


def refine(export_path: str, profile_path: Path = DATA_DIR / "taste_profile.npz") -> Path:
    tracks = parse_export(export_path)
    wanted = {f"{t['artist']} - {t['name']}" for t in tracks}
    print(f"Trimmed export has {len(tracks)} tracks")

    data = np.load(profile_path, allow_pickle=True)
    filenames = list(data["filenames"])
    embeddings = data["embeddings"]

    keep_idx = [i for i, name in enumerate(filenames) if name in wanted]
    dropped = [name for name in filenames if name not in wanted]
    missing = wanted - set(filenames)

    print(f"Kept {len(keep_idx)}/{len(filenames)} previously-embedded tracks")
    if dropped:
        print(f"Dropped {len(dropped)} tracks no longer in playlist")
    if missing:
        print(f"WARNING: {len(missing)} tracks in the new export were not found in cached embeddings "
              f"(likely new additions or renamed tracks) - these are silently excluded:")
        for m in list(missing)[:10]:
            print(f"    {m}")

    if not keep_idx:
        raise RuntimeError("No overlap between trimmed export and cached embeddings.")

    new_filenames = [filenames[i] for i in keep_idx]
    new_embeddings = embeddings[keep_idx]
    new_centroid = new_embeddings.mean(axis=0, keepdims=True)

    np.savez(profile_path, filenames=new_filenames, embeddings=new_embeddings, centroid=new_centroid)
    print(f"Saved refined taste profile ({len(new_filenames)} tracks) -> {profile_path}")
    return profile_path


if __name__ == "__main__":
    refine(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_EXPORT)
