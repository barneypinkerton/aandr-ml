import csv
import sys
from pathlib import Path

DATA_DIR = Path(__file__).parent.parent / "data"


def merge_month(input_dir: str, month: str, out_path: Path | None = None) -> Path:
    csv_files = sorted(Path(input_dir).glob("*.csv"))
    if not csv_files:
        raise ValueError(f"No CSVs found in {input_dir}")

    print(f"Merging {len(csv_files)} files for {month}:")
    for f in csv_files:
        print(f"  {f.name}")

    seen: dict[str, dict] = {}
    fieldnames: list[str] | None = None
    total_rows = 0
    duplicates = 0

    for f in csv_files:
        with open(f, "r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            if fieldnames is None:
                fieldnames = reader.fieldnames
            elif reader.fieldnames != fieldnames:
                raise ValueError(
                    f"{f.name} has different columns than the first file:\n"
                    f"  expected: {fieldnames}\n  got: {reader.fieldnames}"
                )

            for row in reader:
                artist = (row.get("Artist") or "").strip()
                if not artist:
                    continue
                total_rows += 1
                key = artist.lower()
                if key in seen:
                    duplicates += 1
                else:
                    seen[key] = row

    unique_rows = list(seen.values())
    print(f"\n{total_rows} total rows across all files, {duplicates} duplicates removed, "
          f"{len(unique_rows)} unique artists")

    out_path = out_path or DATA_DIR / f"chartmetric_master_{month}.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(unique_rows)

    print(f"Saved merged master CSV -> {out_path}")
    return out_path


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python3 merge_chartmetric_month.py <input_dir> <month e.g. 2026-08>")
        sys.exit(1)
    merge_month(sys.argv[1], sys.argv[2])
