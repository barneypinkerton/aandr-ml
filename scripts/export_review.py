"""Turn a Chartmetric run's raw responses into an Excel workbook for review. No API calls.

    python scripts/export_review.py                       # latest run under data/raw/chartmetric/
    python scripts/export_review.py data/raw/chartmetric/2026-12-16/<run_id>
    python scripts/export_review.py --master              # one workbook of every response saved so far

Writes data/review/<date>_<run_id>.xlsx (gitignored, like everything under data/):
- one sheet per growth list (all rows, with a "kept" column for the career-stage filter);
- "Artist IDs" (with Apple Music links);
- "History" (daily values per artist and metric).
Genre IDs are named from the most recent saved /api/genres response.
"""
import json
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from chartmetric import GROWTH_METRICS, KEEP_CAREER_STAGES, RAW_DIR  # noqa: E402

REVIEW_DIR = ROOT / "data" / "review"
METRIC_BY_FIELD = {v: k for k, v in GROWTH_METRICS.items()}


def genre_names() -> dict[int, str]:
    files = sorted((ROOT / "data" / "raw").rglob("*genres*.json"), key=lambda p: p.stat().st_mtime)
    for f in reversed(files):
        body = json.loads(f.read_text()).get("body") or {}
        if isinstance(body.get("obj"), list):
            return {g["id"]: g["name"] for g in body["obj"]}
    return {}


def _sheet(wb, title, header, rows, widths=None):
    ws = wb.create_sheet(title[:31])
    ws.append(header)
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append(r)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for i, h in enumerate(header, 1):
        ws.column_dimensions[get_column_letter(i)].width = (widths or {}).get(h, max(12, min(40, len(h) + 4)))
    return ws


def export(run_dir: Path) -> Path:
    names = genre_names()
    wb = Workbook()
    wb.remove(wb.active)
    ids_rows, hist_rows = [], []
    for f in sorted(run_dir.glob("*.json")):
        call = json.loads(f.read_text())
        body, params, name = call.get("body") or {}, call.get("params") or {}, f.stem.split("_", 1)[1]
        obj = body.get("obj") if isinstance(body, dict) else None
        if name.startswith("growth_"):
            rows = obj.get("obj", []) if isinstance(obj, dict) else []
            field = params.get("sortColumn", "").split(".", 1)[-1]
            tag = params.get("tagId")
            title = f"{METRIC_BY_FIELD.get(field, field)}" + (f" · {names.get(int(tag), tag)}" if tag else "")
            out = []
            for rank, r in enumerate(rows, 1):
                stage = (r.get("career_status") or {}).get("stage")
                ordered = [names.get(list(g.values())[0], "?") for g in (r.get("genre_smart_ordered") or [])]
                out.append([rank, r.get("name"), "yes" if stage in KEEP_CAREER_STAGES else "no", stage,
                            *(r.get(f) for f in GROWTH_METRICS.values()),
                            r.get("sp_followers"), r.get("tiktok_followers"), r.get("ycs_subscribers"),
                            r.get("code2"), ", ".join(ordered[:3]), r.get("genres"), r.get("cm_artist")])
            ws = _sheet(wb, title, ["Rank", "Artist", "Kept", "Career stage", "Spotify monthly listeners",
                                    "Spotify playlists", "Spotify playlist reach", "TikTok track posts",
                                    "Instagram followers", "Spotify followers", "TikTok followers",
                                    "YouTube subscribers", "Country", "Top 3 genres (by relevance)",
                                    "All genres", "Chartmetric ID"],
                        out, widths={"Artist": 28, "Top 3 genres (by relevance)": 40, "All genres": 60})
            for col in "EFGHIJKL":
                for cell in ws[col][1:]:
                    cell.number_format = "#,##0"
        elif name.startswith("ids_") and isinstance(obj, list) and obj:
            a = obj[0]
            apple = a.get("itunes_artist_id")
            ids_rows.append([a.get("artist_name"), a.get("cm_artist"), apple,
                             f"https://music.apple.com/us/artist/{apple}" if apple else None,
                             a.get("spotify_artist_id"), a.get("youtube_channel_id")])
        elif name.startswith("stat_") and isinstance(obj, dict):
            source = call.get("path", "").rsplit("/", 1)[-1]
            fld = params.get("field")
            cm_id = name.rsplit("_", 1)[-1]
            for p in obj.get(fld, []):
                hist_rows.append([int(cm_id) if cm_id.isdigit() else cm_id, f"{source} {fld}",
                                  str(p.get("timestp", ""))[:10], p.get("value"), p.get("diff")])
    if ids_rows:
        ws = _sheet(wb, "Artist IDs", ["Artist", "Chartmetric ID", "Apple Music ID", "Apple Music link",
                                       "Spotify ID", "YouTube channel"], ids_rows,
                    widths={"Artist": 28, "Apple Music link": 48, "Spotify ID": 26})
        for cell in ws["D"][1:]:
            if cell.value:
                cell.hyperlink, cell.style = cell.value, "Hyperlink"
    if hist_rows:
        _sheet(wb, "History", ["Chartmetric ID", "Metric", "Date", "Value", "Change from previous day"],
               hist_rows, widths={"Metric": 22})
    if not wb.sheetnames:
        raise SystemExit(f"Nothing to export in {run_dir}")
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    out = REVIEW_DIR / f"{run_dir.parent.name}_{run_dir.name}.xlsx"
    wb.save(out)
    return out



# --- master workbook: every Chartmetric response saved so far ----------------------------------------

KEY_COLS = ["cm_artist", "name", "career_status", "sp_monthly_listeners", "sp_followers",
            "spotify_playlist_count", "spotify_playlist_total_reach", "spotify_ed_playlist_count",
            "shazam_count", "tiktok_track_posts", "tiktok_followers", "ins_followers", "ycs_subscribers",
            "code2", "genres"]


def _cell(v):
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)[:32000]
    return v


def _flatten(d: dict, prefix="") -> dict:
    out = {}
    for k, v in d.items():
        if isinstance(v, dict):
            out.update(_flatten(v, f"{prefix}{k}."))
        else:
            out[f"{prefix}{k}"] = v
    return out


def _all_calls() -> list[dict]:
    """Every saved response: probe runs, one-off probe files and client runs, oldest first."""
    raw = ROOT / "data" / "raw"
    files = sorted((raw / "chartmetric_probe").rglob("*.json")) + sorted((raw / "chartmetric").rglob("*.json"))
    calls = []
    for f in files:
        c = json.loads(f.read_text())
        if "page_size" in f.name:
            c.setdefault("path", "/api/artist/list/filter")
        c["_file"] = str(f.relative_to(ROOT))
        c["_source"] = f.parent.name if f.parent.name != "chartmetric_probe" else f.stem
        calls.append(c)
    return calls


def export_master() -> Path:
    names = genre_names()
    calls = _all_calls()
    wb = Workbook()
    wb.remove(wb.active)
    growth, ids, meta, stats, tracks, hist, log = [], [], [], [], [], [], []
    for c in calls:
        path, params, body = c.get("path", ""), c.get("params") or {}, c.get("body") or {}
        obj = body.get("obj") if isinstance(body, dict) else None
        log.append([c["_source"], path, json.dumps(params), c.get("status"), c["_file"]])
        if path == "/api/artist/list/filter" and isinstance(obj, dict):
            label = params.get("sortColumn", "") + (f" · {names.get(params['tagId'], params['tagId'])}" if params.get("tagId") else "") \
                    + (f" · stage={params['career_stage']}" if params.get("career_stage") else "")
            for rank, r in enumerate(obj.get("obj", []), 1):
                growth.append((c["_source"], label, rank, r))
        elif path.endswith("/get-ids") and isinstance(obj, list):
            for a in obj:
                ids.append([c["_source"], a.get("artist_name"), a.get("cm_artist"), a.get("itunes_artist_id"),
                            f"https://music.apple.com/us/artist/{a['itunes_artist_id']}" if a.get("itunes_artist_id") else None,
                            a.get("spotify_artist_id"), a.get("deezer_artist_id"), a.get("amazon_artist_id"),
                            a.get("youtube_channel_id")])
        elif path.endswith("/cmStats") and isinstance(obj, dict):
            stats.append((path.split("/")[3], _flatten(obj)))
        elif path.endswith("/tracks") and isinstance(obj, list):
            for t in obj:
                tracks.append([path.split("/")[3], ", ".join(t.get("artist_names") or []), t.get("name"),
                               t.get("isrc"), t.get("release_dates") and str(t.get("release_dates"))[:40],
                               _cell(t.get("itunes_track_ids")), _cell(t.get("spotify_track_ids"))])
        elif "/stat/" in path and isinstance(obj, dict):
            fld = params.get("field")
            for p in obj.get(fld, []):
                hist.append([int(path.split("/")[3]), f"{path.rsplit('/', 1)[-1]} {fld}",
                             "interpolated" if params.get("interpolated") else "standard",
                             str(p.get("timestp", ""))[:10], p.get("value"), p.get("diff"), p.get("daily_diff")])
        elif path.startswith("/api/artist/") and path.count("/") == 3 and isinstance(obj, dict):
            meta.append((obj.get("id"), _flatten(obj)))

    readme = [["What", "This workbook collects every Chartmetric API response saved so far (local only, never published)."],
              ["Sources", ", ".join(sorted({c['_source'] for c in calls}))],
              ["Calls", len(calls)],
              ["Sheets", "Growth lists (every row of every list, key columns first, then all fields) · Artist IDs · "
                         "Artist metadata · cmStats · Tracks · History · Genres · Call log"],
              ["Note", "Growth lists hold current values only; Chartmetric sorts by 7-day % growth but doesn't return the %."]]
    ws = _sheet(wb, "Read me", ["Field", "Value"], readme, widths={"Field": 12, "Value": 120})

    if growth:
        extra = sorted({k for *_, r in growth for k in r} - set(KEY_COLS))
        header = ["Source", "List", "Rank", "Kept (career stage)", "Top 3 genres (by relevance)"] + KEY_COLS + extra
        rows = []
        for src, label, rank, r in growth:
            stage = (r.get("career_status") or {}).get("stage")
            ordered = [names.get(list(g.values())[0], "?") for g in (r.get("genre_smart_ordered") or [])]
            rows.append([src, label, rank, "yes" if stage in KEEP_CAREER_STAGES else "no", ", ".join(ordered[:3])]
                        + [_cell(stage if k == "career_status" else r.get(k)) for k in KEY_COLS]
                        + [_cell(r.get(k)) for k in extra])
        ws = _sheet(wb, "Growth lists", header, rows,
                    widths={"List": 44, "name": 26, "Top 3 genres (by relevance)": 38, "genres": 50})
        for col in range(6, 6 + len(KEY_COLS)):
            for cell in ws[get_column_letter(col)][1:]:
                if isinstance(cell.value, (int, float)):
                    cell.number_format = "#,##0"
    if ids:
        ws = _sheet(wb, "Artist IDs", ["Source", "Artist", "Chartmetric ID", "Apple Music ID", "Apple Music link",
                                       "Spotify ID", "Deezer ID", "Amazon ID", "YouTube channel"], ids,
                    widths={"Artist": 26, "Apple Music link": 48, "Spotify ID": 26})
        for cell in ws["E"][1:]:
            if cell.value:
                cell.hyperlink, cell.style = cell.value, "Hyperlink"
    for title, items in (("Artist metadata", meta), ("cmStats", stats)):
        if items:
            keys = sorted({k for _, d in items for k in d})
            _sheet(wb, title, ["Field"] + [f"Artist {i}" for i, _ in items],
                   [[k] + [_cell(d.get(k)) for _, d in items] for k in keys], widths={"Field": 40})
    if tracks:
        _sheet(wb, "Tracks", ["Chartmetric ID", "Artists", "Track", "ISRC", "Release dates",
                              "Apple Music track IDs", "Spotify track IDs"], tracks, widths={"Track": 36})
    if hist:
        _sheet(wb, "History", ["Chartmetric ID", "Metric", "Mode", "Date", "Value", "Change", "Daily change"],
               hist, widths={"Metric": 24})
    if names:
        _sheet(wb, "Genres", ["Genre ID", "Name"], sorted(names.items()), widths={"Name": 30})
    _sheet(wb, "Call log", ["Source", "Endpoint", "Params", "HTTP status", "File"], log,
           widths={"Endpoint": 44, "Params": 70, "File": 80})

    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    out = REVIEW_DIR / "chartmetric_master.xlsx"
    wb.save(out)
    return out


if __name__ == "__main__":
    if sys.argv[1:] == ["--master"]:
        print(f"Wrote {export_master()}")
    elif len(sys.argv) > 1:
        print(f"Wrote {export(Path(sys.argv[1]))}")
    else:
        runs = sorted(p for p in RAW_DIR.glob("*/*") if p.is_dir())
        if not runs:
            raise SystemExit(f"No runs under {RAW_DIR}")
        print(f"Wrote {export(runs[-1])}")
