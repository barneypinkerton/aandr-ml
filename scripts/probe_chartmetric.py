"""Probe the Chartmetric API once the key works: call each endpoint the daily pipeline will need,
save every raw response, and write a report of the fields that came back plus answers to the open
questions in PLAN.md ("Chartmetric facts").

    python scripts/probe_chartmetric.py --dry-run     # list the planned calls, no network
    python scripts/probe_chartmetric.py               # ~25 requests with the defaults

Needs CHARTMETRIC_REFRESH_TOKEN in .env. Output goes to data/raw/chartmetric_probe/<timestamp>/
(gitignored): one JSON file per call (tokens redacted) and report.md.

Endpoint details are from apidocs.chartmetric.com (Dec 2026). Calls marked "undocumented" test
things the docs don't promise (daily sorting, date-range params); a 400 there is an answer, not a bug.
"""
import argparse
import json
import os
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.chartmetric.com"
PROBE_DIR = ROOT / "data" / "raw" / "chartmetric_probe"

# Genres from PLAN.md's list to try as the API's genre filter, in order of preference.
GENRE_CANDIDATES = ("indie rock", "indie", "alternative", "rock")
MIN_MONTHLY_LISTENERS = 1000
GROWTH_SORT = "weekly_diff_percent.sp_monthly_listeners"

# The social sources the plan ranks growth on, as (source, field) for /stat/{source}.
STAT_SOURCES = [("spotify", "listeners"), ("spotify", "followers"), ("instagram", "followers"),
                ("tiktok", "followers"), ("youtube_channel", "subscribers")]

RATE_HEADERS = ("X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset")
# Response headers never saved (session cookies). Everything else is kept, so credit/usage headers
# on the usage-based plan show up in the raw files and the report.
DROP_HEADERS = {"set-cookie", "authorization"}
USAGE_HINTS = ("credit", "usage", "cost", "quota", "balance")


# --- HTTP ----------------------------------------------------------------------------------------

class Probe:
    """Makes calls, records each one (request, status, rate-limit headers, body) and never lets a
    single failure stop the probe: the point is to see what every endpoint does."""

    def __init__(self, refresh_token: str, out_dir: Path, session=None, delay: float = 1.0):
        self.refresh_token = refresh_token
        self.out_dir = out_dir
        self.session = session or requests.Session()
        self.delay = delay
        self.token = None
        self.new_refresh_token = None  # set if /api/token hands back a different (rotated) one
        self.calls: list[dict] = []

    def _redact(self, obj):
        secrets = {s for s in (self.refresh_token, self.token, self.new_refresh_token) if s}
        text = json.dumps(obj, default=str)
        for s in secrets:
            text = text.replace(s, "<redacted>")
        return json.loads(text)

    def _record(self, name, method, path, params, resp, body, note=""):
        call = {
            "name": name, "method": method, "path": path, "params": params, "note": note,
            "status": resp.status_code if resp is not None else None,
            "rate_limit": {h: resp.headers.get(h) for h in RATE_HEADERS} if resp is not None else {},
            "headers": {k: v for k, v in resp.headers.items() if k.lower() not in DROP_HEADERS}
                       if resp is not None else {},
            "body": body,
        }
        self.calls.append(call)
        path_out = self.out_dir / f"{len(self.calls):02d}_{name}.json"
        path_out.write_text(json.dumps(self._redact(call), indent=2, default=str))
        print(f"  [{len(self.calls):2d}] {call['status']}  {name}  {note}")
        return call

    def authenticate(self) -> dict:
        resp, body = None, None
        try:
            resp = self.session.post(f"{API}/api/token", json={"refreshtoken": self.refresh_token}, timeout=20)
            body = _json(resp)
            if resp.ok and isinstance(body, dict):
                self.token = body.get("token")
                rotated = body.get("refresh_token")
                if rotated and rotated != self.refresh_token:
                    self.new_refresh_token = rotated
        except requests.RequestException as exc:
            body = {"exception": repr(exc)}
        return self._record("token", "POST", "/api/token", {}, resp, body)

    def get(self, name: str, path: str, params: dict | None = None, note: str = "") -> dict:
        params = params or {}
        resp, body = None, None
        for attempt in range(4):
            try:
                resp = self.session.get(f"{API}{path}", params=params, timeout=30,
                                        headers={"Authorization": f"Bearer {self.token}"})
            except requests.RequestException as exc:
                resp, body = None, {"exception": repr(exc)}
                break
            if resp.status_code != 429 or attempt == 3:
                body = _json(resp)
                break
            reset = resp.headers.get("X-RateLimit-Reset")
            wait = max(1.0, float(reset) - time.time()) if reset and reset.replace(".", "").isdigit() else 2 ** attempt
            time.sleep(min(wait, 60))
        time.sleep(self.delay)
        return self._record(name, "GET", path, params, resp, body, note)


def _json(resp):
    try:
        return resp.json()
    except ValueError:
        return {"non_json_body": resp.text[:2000]}


def _obj(call: dict):
    """Chartmetric wraps payloads in "obj" (list/filter wraps twice: {"obj": {"obj": [...]}})."""
    body = call.get("body")
    while isinstance(body, dict) and "obj" in body:
        body = body["obj"]
    return body


# --- The probe plan ------------------------------------------------------------------------------

def plan(n_artists: int, artist_ids: list[int]) -> list[str]:
    """Human-readable list of the calls, for --dry-run."""
    per_artist = ["get-ids", "metadata", "cmStats", "tracks",
                  *[f"stat {s}/{f}" for s, f in STAT_SOURCES], "stat spotify/listeners (interpolated, since)"]
    who = f"artists {artist_ids}" if artist_ids else f"the top {n_artists} from the growth list"
    return [
        "POST /api/token",
        "GET /api/genres (find genre IDs for: " + ", ".join(GENRE_CANDIDATES) + ")",
        f"GET /api/artist/list/filter  sorted by {GROWTH_SORT}, >= {MIN_MONTHLY_LISTENERS} listeners",
        "GET /api/artist/list/filter  + tagId (genre filter)",
        "GET /api/artist/list/filter  + career_stage=developing",
        "GET /api/artist/list/filter  + career_stage_score[] range (to exclude mainstream and up in one call?)",
        "GET /api/artist/list/filter  sorted by daily_diff_percent (undocumented: is daily ranking possible?)",
        f"Then, for {who}: " + "; ".join(per_artist),
    ]


def run(probe: Probe, n_artists: int = 2, artist_ids: list[int] | None = None) -> None:
    probe.authenticate()
    if not probe.token:
        print("  Token request failed -- nothing else will work. See the saved response.")
        return

    genres = probe.get("genres", "/api/genres")
    genre = pick_genre(_obj(genres))

    base = {"limit": 25, "sortColumn": GROWTH_SORT, "sortOrderDesc": "true",
            "sp_ml[]": [MIN_MONTHLY_LISTENERS, 500_000_000]}
    growth = probe.get("filter_growth", "/api/artist/list/filter", base)
    if genre:
        probe.get("filter_genre", "/api/artist/list/filter", {**base, "tagId": genre["id"]},
                  note=genre["name"])
    probe.get("filter_career_stage", "/api/artist/list/filter", {**base, "career_stage": "developing"})
    probe.get("filter_career_score", "/api/artist/list/filter", {**base, "career_stage_score[]": [0, 60]},
              note="undocumented mapping of score to stage -- compare stages returned")
    probe.get("filter_daily_sort", "/api/artist/list/filter",
              {**base, "sortColumn": "daily_diff_percent.sp_monthly_listeners"}, note="undocumented")

    ids = artist_ids or [a.get("cm_artist") for a in (_obj(growth) or [])
                         if isinstance(a, dict) and a.get("cm_artist")][:n_artists]
    for cm_id in ids:
        probe.get(f"get_ids_{cm_id}", f"/api/artist/chartmetric/{cm_id}/get-ids")
        probe.get(f"metadata_{cm_id}", f"/api/artist/{cm_id}")
        probe.get(f"cmstats_{cm_id}", f"/api/artist/{cm_id}/cmStats")
        probe.get(f"tracks_{cm_id}", f"/api/artist/{cm_id}/tracks", {"limit": 10})
        for source, field in STAT_SOURCES:
            probe.get(f"stat_{source}_{field}_{cm_id}", f"/api/artist/{cm_id}/stat/{source}", {"field": field})
        since = (datetime.now(timezone.utc).date().replace(day=1)).isoformat()
        probe.get(f"stat_spotify_listeners_interp_{cm_id}", f"/api/artist/{cm_id}/stat/spotify",
                  {"field": "listeners", "interpolated": "true", "since": since},
                  note="undocumented params: does daily_diff appear / does since narrow the range?")


def pick_genre(genres) -> dict | None:
    if not isinstance(genres, list):
        return None
    by_name = {str(g.get("name", "")).casefold(): g for g in genres if isinstance(g, dict) and "id" in g}
    return next((by_name[n] for n in GENRE_CANDIDATES if n in by_name), None)


# --- Report --------------------------------------------------------------------------------------

def field_paths(obj, prefix: str = "", out: dict | None = None, sample_items: int = 5) -> dict:
    """path -> {"types": set, "example": first non-null value}. List items share one "[]" path,
    merged over the first few items so optional fields still show up."""
    out = {} if out is None else out
    if isinstance(obj, dict):
        for k, v in obj.items():
            field_paths(v, f"{prefix}.{k}" if prefix else str(k), out, sample_items)
        if not obj:
            _note(out, prefix or "(root)", obj)
    elif isinstance(obj, list):
        _note(out, prefix or "(root)", obj)
        for item in obj[:sample_items]:
            field_paths(item, f"{prefix}[]", out, sample_items)
    else:
        _note(out, prefix or "(root)", obj)
    return out


def _note(out, path, value):
    entry = out.setdefault(path, {"types": set(), "example": None})
    entry["types"].add(type(value).__name__)
    if entry["example"] is None and value not in (None, [], {}) and not isinstance(value, (dict, list)):
        text = str(value)
        entry["example"] = text if len(text) <= 60 else text[:57] + "..."


def _points(call):
    """Time-series points from a /stat response (obj.<metric> = [points])."""
    obj = _obj(call)
    if not isinstance(obj, dict):
        return []
    return next((v for k, v in obj.items() if isinstance(v, list) and v and isinstance(v[0], dict)), [])


def _parse_ts(v):
    try:
        if isinstance(v, (int, float)) or str(v).isdigit():
            n = float(v)
            return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, timezone.utc)
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except (ValueError, OverflowError, OSError):
        return None


def answers(calls: list[dict], refresh_token: str) -> list[str]:
    by_name = {c["name"]: c for c in calls}
    out = []

    tok = by_name.get("token", {})
    body = tok.get("body") if isinstance(tok.get("body"), dict) else {}
    returned = body.get("refresh_token")
    if returned is None:
        out.append("**Refresh token rotation:** token response had no `refresh_token` field -- check the raw file.")
    elif returned in (refresh_token, "<redacted>") and not _rotated(calls, refresh_token):
        out.append("**Refresh token rotation:** no -- the response echoes the same refresh token.")
    else:
        out.append("**Refresh token rotation:** YES -- a different refresh token came back. It was saved to "
                   "`NEW_REFRESH_TOKEN` in this folder; put it in `.env` now.")
    out.append(f"**Access token lifetime:** `expires_in` = {body.get('expires_in')} seconds.")

    limits = next((c["rate_limit"] for c in calls
                   if str(c["rate_limit"].get("X-RateLimit-Limit") or "").isdigit()), None)  # /api/token sends "false"
    out.append(f"**Rate limit on this plan:** {limits}" if limits else
               "**Rate limit on this plan:** no `X-RateLimit-*` headers seen -- ask Chartmetric.")
    usage = {k: v for c in calls for k, v in (c.get("headers") or {}).items()
             if any(h in k.lower() for h in USAGE_HINTS)}
    out.append(f"**Credit/usage headers:** {usage}" if usage else
               "**Credit/usage headers:** none seen -- check credit use in the Chartmetric dashboard "
               "before and after this probe.")
    n429 = sum(1 for c in calls if c["status"] == 429)
    if n429:
        out.append(f"  - {n429} call(s) still got 429 after waiting.")

    g = by_name.get("filter_genre")
    if g:
        items = [a for a in (_obj(g) or []) if isinstance(a, dict)]
        tag = g["params"].get("tagId")
        tagged = sum(1 for a in items if tag in (a.get("cm_tag") or []))
        out.append(f"**Genre filter (`tagId={tag}`, {g['note']}):** HTTP {g['status']}, {len(items)} artists; "
                   f"{tagged}/{len(items)} list that ID in `cm_tag`.")
    else:
        out.append("**Genre filter:** not tested -- none of " + ", ".join(GENRE_CANDIDATES) +
                   " was in /api/genres. Look at the genres response and pick IDs by hand.")
    sample = next((a for a in (_obj(by_name.get("filter_growth", {})) or []) if isinstance(a, dict)), None)
    if sample:
        out.append(f"**Genre order:** example `genres` = `{sample.get('genres')}`, "
                   f"`genre_smart_ordered` = `{sample.get('genre_smart_ordered')}`, `cm_tag` = `{sample.get('cm_tag')}`. "
                   "Check against the metadata files whether 'first 3 listed genres' is well defined.")

    for name, label in [("filter_career_stage", "career_stage=developing"),
                        ("filter_career_score", "career_stage_score[]=0..60")]:
        c = by_name.get(name)
        if c:
            stages = sorted({str((a.get("career_status") or {}).get("stage")) for a in (_obj(c) or [])
                             if isinstance(a, dict)})
            out.append(f"**Career filter `{label}`:** HTTP {c['status']}, stages returned: {stages}.")

    d = by_name.get("filter_daily_sort")
    if d:
        out.append(f"**Daily growth ranking in list/filter:** HTTP {d['status']} for "
                   "`daily_diff_percent` sort (docs only list weekly/monthly/bimonthly).")

    stats = [c for c in calls if c["name"].startswith("stat_") and "_interp_" not in c["name"]]
    for c in stats[:len(STAT_SOURCES)]:
        pts = _points(c)
        times = sorted(t for t in (_parse_ts(p.get("timestp")) for p in pts) if t)
        gaps = [(b - a).total_seconds() / 86400 for a, b in zip(times, times[1:])]
        keys = sorted({k for p in pts for k in p})
        span = f"{times[0].date()} to {times[-1].date()}" if times else "?"
        gap = f"median gap {statistics.median(gaps):.1f} days" if gaps else "no gaps measurable"
        out.append(f"**{c['path'].rsplit('/', 1)[-1]} {c['params'].get('field')}:** HTTP {c['status']}, "
                   f"{len(pts)} points, {span}, {gap}; point fields: {keys}")
    interp = next((c for c in calls if "_interp_" in c["name"]), None)
    if interp:
        pts = _points(interp)
        has_daily = any(p.get("daily_diff") is not None for p in pts)
        first = _parse_ts(pts[0].get("timestp")) if pts else None
        out.append(f"**Daily change from /stat:** with `interpolated=true`, `daily_diff` "
                   f"{'present' if has_daily else 'absent'}; {len(pts)} points, first at "
                   f"{first.date() if first else '?'} (`since` was {interp['params'].get('since')}).")

    ids = [c for c in calls if c["name"].startswith("get_ids_")]
    with_itunes = sum(1 for c in ids if any(isinstance(r, dict) and (r.get("itunes_artist_id") or r.get("itunes_artist_ids"))
                                           for r in (_obj(c) or [])))
    out.append(f"**Chartmetric -> Apple artist ID:** {with_itunes}/{len(ids)} probed artists have `itunes_artist_id`.")
    tracks = [c for c in calls if c["name"].startswith("tracks_")]
    with_song_ids = sum(1 for c in tracks for t in (_obj(c) or []) if isinstance(t, dict) and t.get("itunes_track_ids"))
    total = sum(len(_obj(c) or []) for c in tracks if isinstance(_obj(c), list))
    out.append(f"**Apple song IDs via /artist/{{id}}/tracks:** {with_song_ids}/{total} tracks carry `itunes_track_ids`.")
    return out


def _rotated(calls: list[dict], refresh_token: str) -> bool:
    tok = next((c for c in calls if c["name"] == "token"), {})
    body = tok.get("body") if isinstance(tok.get("body"), dict) else {}
    return bool(body.get("refresh_token")) and body.get("refresh_token") != refresh_token


def write_report(probe: Probe, refresh_token: str) -> Path:
    lines = [f"# Chartmetric probe -- {datetime.now().strftime('%Y-%m-%d %H:%M')}", "",
             "## Answers for PLAN.md", "", *[f"- {a}" for a in answers(probe.calls, refresh_token)], "",
             "## Calls", "", "| # | name | status | params | note |", "|---|---|---|---|---|"]
    for i, c in enumerate(probe.calls, 1):
        lines.append(f"| {i} | {c['name']} | {c['status']} | `{json.dumps(c['params'])}` | {c['note']} |")
    lines += ["", "## Fields returned", ""]
    seen = set()
    for i, c in enumerate(probe.calls, 1):
        kind = c["name"].rsplit("_", 1)[0] if c["name"].rsplit("_", 1)[-1].isdigit() else c["name"]
        if kind in seen or c["status"] != 200:
            continue  # one field listing per endpoint kind is enough
        seen.add(kind)
        lines += [f"### {kind} (`{c['method']} {c['path']}`)", "", "| path | types | example |", "|---|---|---|"]
        for path, info in field_paths(probe._redact(c["body"])).items():
            ex = (info["example"] or "").replace("|", "\\|")
            lines.append(f"| `{path}` | {', '.join(sorted(info['types']))} | {ex} |")
        lines.append("")
    report = probe.out_dir / "report.md"
    report.write_text("\n".join(lines))
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="Print the planned calls; no network")
    parser.add_argument("--n-artists", type=int, default=2, help="Artists to probe in depth (default 2)")
    parser.add_argument("--artist-ids", type=int, nargs="*", default=[], help="Chartmetric IDs to probe instead")
    args = parser.parse_args(argv)

    if args.dry_run:
        print("Planned calls:")
        for line in plan(args.n_artists, args.artist_ids):
            print(f"  - {line}")
        return 0

    load_dotenv(ROOT / ".env")
    refresh_token = os.environ.get("CHARTMETRIC_REFRESH_TOKEN")
    if not refresh_token:
        print("CHARTMETRIC_REFRESH_TOKEN isn't set -- add it to .env (see .env.example).", file=sys.stderr)
        return 1

    out_dir = PROBE_DIR / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    probe = Probe(refresh_token, out_dir)
    print(f"Probing Chartmetric -> {out_dir}")
    run(probe, n_artists=args.n_artists, artist_ids=args.artist_ids)

    new = probe.new_refresh_token
    if new:
        secret = out_dir / "NEW_REFRESH_TOKEN"
        secret.write_text(new + "\n")
        secret.chmod(0o600)
        print(f"\n  !! Chartmetric returned a NEW refresh token. Saved to {secret} -- put it in .env now.")

    report = write_report(probe, refresh_token)
    print(f"\nReport: {report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
