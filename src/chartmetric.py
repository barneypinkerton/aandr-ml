"""Chartmetric API client with built-in credit safeguards.

Billing is prepaid: every data call costs 1 credit ($0.01), failed calls included; getting an access
token is free. The API never reports credits, so this client counts them itself:

- every call is appended to a call log (data/ops/chartmetric_calls.jsonl), which the ops dashboard reads;
- before each call, the run, day and month budgets are checked against that log, and the call is
  refused (BudgetExceeded) if it would go over -- data already pulled is kept;
- budgets come from .env: CHARTMETRIC_MAX_CREDITS_PER_RUN / _PER_DAY / _PER_MONTH; 0 blocks all calls;
- creating data/ops/STOP halts a run before its next call (Ctrl+C also stops cleanly);
- a running credit meter is printed as calls are made.

Raw responses are saved under data/raw/chartmetric/<date>/<run_id>/ (gitignored, never published).

    python src/chartmetric.py usage     # credits used this run/day/month, from the log (no API calls)
"""
import datetime as dt
import json
import os
import sys
import time
import uuid
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.chartmetric.com"
OPS_DIR = ROOT / "data" / "ops"
CALL_LOG = OPS_DIR / "chartmetric_calls.jsonl"
STOP_FILE = OPS_DIR / "STOP"
RAW_DIR = ROOT / "data" / "raw" / "chartmetric"

DEFAULT_BUDGETS = {"run": 400, "day": 600, "month": 12000}
BUDGET_ENV = {"run": "CHARTMETRIC_MAX_CREDITS_PER_RUN", "day": "CHARTMETRIC_MAX_CREDITS_PER_DAY",
              "month": "CHARTMETRIC_MAX_CREDITS_PER_MONTH"}

# Growth metrics the daily pool ranks on (PLAN.md, decided 2026-12-16): name -> list/filter field.
# Every other field on a list row (followers, Shazam, TikTok likes...) is stored for free.
# All five confirmed sortable by weekly_diff_percent (playlist fields checked 2026-12-16).
GROWTH_METRICS = {
    "spotify_listeners": "sp_monthly_listeners",
    "spotify_playlist_count": "spotify_playlist_count",
    "spotify_playlist_reach": "spotify_playlist_total_reach",
    "tiktok_track_posts": "tiktok_track_posts",
    "instagram_followers": "ins_followers",
}
# Career stages kept (mainstream, superstar and legendary are excluded). Filtered locally from each
# row's career_status.stage: the API's career_stage filter takes one stage per request (3x the cost).
KEEP_CAREER_STAGES = {"undiscovered", "developing", "mid-level"}

# The pool's genres (PLAN.md, "Daily candidate pool"): one growth list per genre, and the genre screen
# below. Names as in Chartmetric's /api/genres; "stoner rock" has no Chartmetric genre.
POOL_GENRES = ["indie rock", "indie", "rock", "alternative", "indie folk"]  # narrowed 2026-12-18 from 21
GENRE_SCREEN_TOP_N = 3


def genre_ids(names, genres) -> dict[str, int]:
    """Map genre names to Chartmetric IDs using a /api/genres response ([{"id", "name"}, ...]).
    Names Chartmetric doesn't have are left out."""
    by_name = {(g.get("name") or "").casefold(): g["id"] for g in genres if g.get("id") is not None}
    return {n: by_name[n.casefold()] for n in names if n.casefold() in by_name}


def top_genre_ids(row: dict, n: int = GENRE_SCREEN_TOP_N) -> list[int]:
    """The first `n` genre IDs of a list row's relevance-ordered `genre_smart_ordered`
    ([{"1": id}, {"2": id}, ...])."""
    ordered = sorted((int(k), v) for item in (row.get("genre_smart_ordered") or []) for k, v in item.items())
    return [v for _, v in ordered[:n]]


def passes_genre_screen(row: dict, accepted_ids, n: int = GENRE_SCREEN_TOP_N) -> bool:
    """Free screen applied before buying Apple IDs (decided 2026-12-18): keep an artist only if one of
    their top `n` genres by relevance is a pool genre. On the 2026-12-16 indie-rock pool it dropped 79
    of 328 artists (trap, norteño, cumbia...) and lost 15 rock-sounding ones."""
    accepted = set(accepted_ids)
    return any(g in accepted for g in top_genre_ids(row, n))


class BudgetExceeded(Exception):
    """A call was refused because it would exceed a credit budget (or the STOP file exists)."""


class CreditsExhausted(Exception):
    """Chartmetric says the prepaid balance has run out."""


class ChartmetricError(Exception):
    """A call failed (bad request, or still failing after retries)."""


def load_budgets() -> dict:
    load_dotenv(ROOT / ".env")
    out = {}
    for k, env in BUDGET_ENV.items():
        v = os.environ.get(env, "").strip()
        out[k] = int(v) if v.isdigit() else DEFAULT_BUDGETS[k]
    return out


# --- call log --------------------------------------------------------------------------------------

def read_log(path: Path = CALL_LOG) -> list[dict]:
    if not Path(path).exists():
        return []
    out = []
    for line in Path(path).read_text().splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue  # a half-written line from an interrupted run
    return out


def credits_since(entries: list[dict], since: dt.datetime) -> int:
    s = since.isoformat(timespec="seconds")
    return sum(e.get("credits", 0) for e in entries if e.get("ts", "") >= s)


def _day_start(now: dt.datetime) -> dt.datetime:
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _month_start(now: dt.datetime) -> dt.datetime:
    return _day_start(now).replace(day=1)


def usage_summary(path: Path = CALL_LOG, now: dt.datetime | None = None) -> dict:
    """Credits and call outcomes from the log, for the CLI and the ops dashboard."""
    now = now or dt.datetime.now()
    entries = read_log(path)
    data_calls = [e for e in entries if e.get("credits")]
    last_run = data_calls[-1]["run_id"] if data_calls else None
    return {
        "budgets": load_budgets(),
        "credits": {"last_run": sum(e["credits"] for e in data_calls if e["run_id"] == last_run),
                    "today": credits_since(entries, _day_start(now)),
                    "month": credits_since(entries, _month_start(now)),
                    "all_time": sum(e["credits"] for e in data_calls)},
        "calls": {"ok": sum(1 for e in data_calls if e.get("ok")),
                  "failed": sum(1 for e in data_calls if not e.get("ok"))},
        "last_run": last_run,
    }


# --- client ----------------------------------------------------------------------------------------

class Chartmetric:
    def __init__(self, refresh_token: str | None = None, session=None, budgets: dict | None = None,
                 log_path: Path = CALL_LOG, raw_dir: Path | None = RAW_DIR, stop_file: Path = STOP_FILE,
                 run_id: str | None = None, min_interval: float = 0.1, max_retries: int = 2,
                 verbose: bool = True, now=dt.datetime.now, sleep=time.sleep):
        load_dotenv(ROOT / ".env")
        self.refresh_token = refresh_token or os.environ.get("CHARTMETRIC_REFRESH_TOKEN")
        if not self.refresh_token:
            raise ChartmetricError("CHARTMETRIC_REFRESH_TOKEN isn't set -- add it to .env")
        self.session = session or requests.Session()
        self.budgets = budgets or load_budgets()
        self.log_path, self.raw_dir, self.stop_file = Path(log_path), raw_dir, Path(stop_file)
        self.run_id = run_id or f"{now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
        self.min_interval, self.max_retries, self.verbose = min_interval, max_retries, verbose
        self._now, self._sleep = now, sleep
        self._token, self._token_expires = None, 0.0
        self._last_call = 0.0
        self._seq = 0
        entries = read_log(self.log_path)
        start = self._now()
        self.used = {"run": 0, "day": credits_since(entries, _day_start(start)),
                     "month": credits_since(entries, _month_start(start))}
        self._day = _day_start(start)

    # -- bookkeeping --
    def _log(self, entry: dict) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a") as f:
            f.write(json.dumps(entry) + "\n")

    def _save_raw(self, name: str, body) -> None:
        if self.raw_dir is None:
            return
        d = Path(self.raw_dir) / self._now().strftime("%Y-%m-%d") / self.run_id
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{self._seq:04d}_{name}.json").write_text(json.dumps(body, indent=1, default=str))

    def _check_budget(self) -> None:
        if self.stop_file.exists():
            raise BudgetExceeded(f"stopped: {self.stop_file} exists (delete it to allow calls)")
        if _day_start(self._now()) != self._day:  # crossed midnight mid-run
            entries = read_log(self.log_path)
            self._day = _day_start(self._now())
            self.used["day"] = credits_since(entries, self._day)
            self.used["month"] = credits_since(entries, _month_start(self._now()))
        for k in ("run", "day", "month"):
            if self.used[k] + 1 > self.budgets[k]:
                raise BudgetExceeded(f"{k} budget reached: {self.used[k]}/{self.budgets[k]} credits "
                                     f"(set {BUDGET_ENV[k]} in .env to change it)")

    def meter(self) -> str:
        return " · ".join(f"{k} {self.used[k]}/{self.budgets[k]}" for k in ("run", "day", "month"))

    # -- auth (free) --
    def _ensure_token(self) -> str:
        if self._token and time.time() < self._token_expires - 60:
            return self._token
        t0 = time.time()
        try:
            resp = self.session.post(f"{API}/api/token", json={"refreshtoken": self.refresh_token}, timeout=20)
        except requests.RequestException as exc:
            raise ChartmetricError(f"token request failed: {exc!r}") from exc
        body = _json(resp)
        self._log({"ts": self._now().isoformat(timespec="seconds"), "run_id": self.run_id,
                   "endpoint": "/api/token", "name": "token", "status": resp.status_code,
                   "ok": resp.ok, "ms": round((time.time() - t0) * 1000), "credits": 0})
        if not resp.ok or not isinstance(body, dict) or not body.get("token"):
            raise ChartmetricError(f"token request failed: HTTP {resp.status_code}")
        self._token = body["token"]
        self._token_expires = time.time() + float(body.get("expires_in", 3600))
        return self._token

    # -- data calls (1 credit each) --
    def get(self, name: str, path: str, params: dict | None = None, endpoint: str | None = None):
        """GET a data endpoint. Every attempt is budget-checked, logged and counted as 1 credit."""
        params = params or {}
        backoff = 2.0
        for attempt in range(self.max_retries + 1):
            self._check_budget()
            token = self._ensure_token()
            wait = self.min_interval - (time.time() - self._last_call)
            if wait > 0:
                self._sleep(wait)
            self._seq += 1
            t0 = time.time()
            resp, body, error = None, None, None
            try:
                resp = self.session.get(f"{API}{path}", params=params, timeout=30,
                                        headers={"Authorization": f"Bearer {token}"})
                body = _json(resp)
            except requests.RequestException as exc:
                error = repr(exc)
            self._last_call = time.time()
            status = resp.status_code if resp is not None else None
            ok = resp is not None and resp.ok
            # Charged whether or not it worked (a timed-out request may still have reached them).
            for k in self.used:
                self.used[k] += 1
            entry = {"ts": self._now().isoformat(timespec="seconds"), "run_id": self.run_id,
                     "endpoint": endpoint or path, "name": name, "params": params, "status": status,
                     "ok": ok, "ms": round((time.time() - t0) * 1000), "credits": 1, "attempt": attempt + 1}
            if not ok:
                entry["error"] = error or _short(body)
            self._log(entry)
            self._save_raw(name, {"path": path, "params": params, "status": status, "body": body})
            if self.verbose:
                print(f"  chartmetric [{self.meter()}] {status} {name}")

            if ok:
                return body
            if status == 402 or _mentions_credits(body):
                raise CreditsExhausted(f"Chartmetric says the credit balance has run out (HTTP {status}): "
                                       f"{_short(body)}")
            if status == 401:
                self._token = None  # expired or revoked: fetch a new one and retry
                continue
            if status == 429:
                reset = resp.headers.get("X-RateLimit-Reset", "")
                pause = float(reset) - time.time() if reset.replace(".", "").isdigit() else backoff
                self._sleep(min(max(pause, 1.0), 60.0))
                continue
            if status is None or status >= 500:
                self._sleep(backoff)
                backoff *= 2
                continue
            raise ChartmetricError(f"{name}: HTTP {status}: {_short(body)}")  # other 4xx: don't retry
        raise ChartmetricError(f"{name}: still failing after {self.max_retries + 1} attempts")

    # -- endpoints --
    def genres(self) -> list[dict]:
        return _obj(self.get("genres", "/api/genres")) or []

    def growth_list(self, metric: str, tag_id: int | None = None, limit: int = 100,
                    min_listeners: int = 1000, keep_stages=KEEP_CAREER_STAGES) -> dict:
        """Artists ranked by 7-day % growth in `metric` (a GROWTH_METRICS key), optionally within one
        genre. Returns {"rows": [...], "total": int, "dropped_by_stage": int}. Rows carry current
        values only (not the % change), plus cm_artist, name, cm_tag, genres and career_status."""
        field = GROWTH_METRICS[metric]
        params = {"limit": limit, "sortColumn": f"weekly_diff_percent.{field}", "sortOrderDesc": "true",
                  "sp_ml[]": [min_listeners, 500_000_000]}
        if tag_id is not None:
            params["tagId"] = tag_id
        body = self.get(f"growth_{metric}" + (f"_tag{tag_id}" if tag_id is not None else ""),
                        "/api/artist/list/filter", params, endpoint="/api/artist/list/filter")
        obj = _obj(body)
        rows = obj.get("obj", []) if isinstance(obj, dict) else (obj or [])
        kept = [r for r in rows if keep_stages is None
                or ((r.get("career_status") or {}).get("stage") in keep_stages)]
        return {"rows": kept, "total": obj.get("total") if isinstance(obj, dict) else None,
                "dropped_by_stage": len(rows) - len(kept)}

    def artist_ids(self, cm_id: int) -> dict:
        """Platform IDs for one artist: itunes_artist_id (= Apple Music artist ID), spotify_artist_id, ..."""
        obj = _obj(self.get(f"ids_{cm_id}", f"/api/artist/chartmetric/{cm_id}/get-ids",
                            endpoint="/api/artist/chartmetric/:id/get-ids"))
        return (obj[0] if isinstance(obj, list) and obj else obj) or {}

    def artist_metadata(self, cm_id: int) -> dict:
        return _obj(self.get(f"meta_{cm_id}", f"/api/artist/{cm_id}", endpoint="/api/artist/:id")) or {}

    def artist_history(self, cm_id: int, source: str, field: str, since: str | None = None,
                       interpolated: bool = False) -> list[dict]:
        """Daily points [{timestp, value, diff, ...}] for e.g. ("spotify", "listeners")."""
        params = {"field": field}
        if since:
            params["since"] = since
        if interpolated:
            params["interpolated"] = "true"
        obj = _obj(self.get(f"stat_{source}_{field}_{cm_id}", f"/api/artist/{cm_id}/stat/{source}", params,
                            endpoint="/api/artist/:id/stat/:source"))
        return (obj or {}).get(field, []) if isinstance(obj, dict) else []


def _json(resp):
    try:
        return resp.json()
    except ValueError:
        return {"text": (getattr(resp, "text", "") or "")[:500]}


def _obj(body):
    return body.get("obj") if isinstance(body, dict) else None


def _short(body) -> str:
    return json.dumps(body, default=str)[:300]


def _mentions_credits(body) -> bool:
    text = _short(body).lower()
    return any(w in text for w in ("insufficient credit", "out of credit", "no credits", "credit balance"))


if __name__ == "__main__":
    if sys.argv[1:] == ["usage"]:
        print(json.dumps(usage_summary(), indent=2))
    else:
        print(__doc__)
