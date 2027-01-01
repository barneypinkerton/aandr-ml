"""Offline tests for src/chartmetric.py: credit safeguards, logging, retries and endpoint parsing,
against a fake Chartmetric using the response shapes recorded by the probe. No network, no credits."""
import datetime as dt
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
import chartmetric as cm

REFRESH, ACCESS = "refresh-SECRET-1", "access-SECRET-2"
NOW = dt.datetime(2026, 12, 16, 9, 0, 0)


class Resp:
    def __init__(self, status, body, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.text = json.dumps(body)

    @property
    def ok(self):
        return self.status_code < 400

    def json(self):
        return self._body


def _row(cm_id, stage="developing"):
    return {"cm_artist": cm_id, "name": f"A{cm_id}", "cm_tag": [501169], "genres": "indie rock",
            "career_status": {"stage": stage}, "sp_monthly_listeners": 5000}


class FakeChartmetric:
    """Answers like the real API; `script` is a list of Resp to return (in order) before falling back."""

    def __init__(self, script=None):
        self.script = list(script or [])
        self.gets, self.posts = [], []

    def post(self, url, json=None, timeout=None):
        self.posts.append(json)
        return Resp(200, {"token": ACCESS, "expires_in": 3600, "refresh_token": json["refreshtoken"], "scope": "api"})

    def get(self, url, params=None, timeout=None, headers=None):
        path = url.removeprefix(cm.API)
        self.gets.append((path, params, headers))
        if self.script:
            return self.script.pop(0)
        if path == "/api/artist/list/filter":
            return Resp(200, {"obj": {"obj": [_row(1), _row(2, "mainstream"), _row(3, "undiscovered")], "total": 3}})
        if path.endswith("/get-ids"):
            return Resp(200, {"obj": [{"cm_artist": 1, "itunes_artist_id": 1828570377, "spotify_artist_id": "x"}]})
        if "/stat/" in path:
            return Resp(200, {"obj": {"link": "u", params["field"]: [{"timestp": "2026-12-01", "value": 10, "diff": 1}]}})
        return Resp(200, {"obj": [{"id": 501169, "name": "indie rock"}]})


@pytest.fixture
def make(tmp_path):
    def build(script=None, budgets=None, log_entries=()):
        log = tmp_path / "ops" / "calls.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("".join(json.dumps(e) + "\n" for e in log_entries))
        fake = FakeChartmetric(script)
        client = cm.Chartmetric(REFRESH, session=fake, budgets=budgets or {"run": 50, "day": 100, "month": 1000},
                                log_path=log, raw_dir=tmp_path / "raw", stop_file=tmp_path / "ops" / "STOP",
                                run_id="run1", min_interval=0, verbose=False, now=lambda: NOW,
                                sleep=lambda s: None)
        return client, fake, log
    return build


def _logged(log):
    return [json.loads(line) for line in log.read_text().splitlines()]


# --- logging and credits ---------------------------------------------------------------------------

def test_data_call_costs_one_credit_and_token_is_free(make):
    client, fake, log = make()
    out = client.growth_list("spotify_listeners", tag_id=501169)
    entries = _logged(log)
    assert [e["credits"] for e in entries] == [0, 1]                 # token, then the list call
    assert entries[1]["endpoint"] == "/api/artist/list/filter" and entries[1]["ok"]
    assert client.used == {"run": 1, "day": 1, "month": 1}
    assert fake.gets[0][1]["sortColumn"] == "weekly_diff_percent.sp_monthly_listeners"
    assert fake.gets[0][1]["tagId"] == 501169
    assert [r["cm_artist"] for r in out["rows"]] == [1, 3] and out["dropped_by_stage"] == 1  # mainstream dropped


def test_secrets_never_written(make, tmp_path):
    client, _, log = make()
    client.growth_list("spotify_listeners")
    for f in [log, *(tmp_path / "raw").rglob("*.json")]:
        text = f.read_text()
        assert REFRESH not in text and ACCESS not in text, f


def test_raw_responses_saved_per_run(make, tmp_path):
    client, _, _ = make()
    client.artist_ids(1)
    files = list((tmp_path / "raw" / "2026-12-16" / "run1").glob("*.json"))
    assert len(files) == 1 and json.loads(files[0].read_text())["status"] == 200


# --- budgets and kill switches ---------------------------------------------------------------------

def test_run_budget_refuses_the_call_that_would_exceed_it(make):
    client, fake, _ = make(budgets={"run": 2, "day": 100, "month": 1000})
    client.genres()
    client.genres()
    with pytest.raises(cm.BudgetExceeded, match="run budget"):
        client.genres()
    assert len(fake.gets) == 2                                       # the third request was never sent


def test_day_budget_counts_earlier_runs_today_but_not_yesterday(make):
    earlier = [{"ts": "2026-12-16T07:00:00", "run_id": "r0", "credits": 1}] * 3
    yesterday = [{"ts": "2026-12-15T23:59:00", "run_id": "r-1", "credits": 1}] * 50
    client, fake, _ = make(budgets={"run": 50, "day": 4, "month": 1000}, log_entries=yesterday + earlier)
    assert client.used["day"] == 3 and client.used["month"] == 53
    client.genres()
    with pytest.raises(cm.BudgetExceeded, match="day budget"):
        client.genres()


def test_month_budget(make):
    earlier = [{"ts": "2026-12-02T10:00:00", "run_id": "r0", "credits": 1}] * 10
    client, _, _ = make(budgets={"run": 50, "day": 100, "month": 10}, log_entries=earlier)
    with pytest.raises(cm.BudgetExceeded, match="month budget"):
        client.genres()


def test_zero_budget_blocks_everything_without_any_request(make):
    client, fake, _ = make(budgets={"run": 0, "day": 100, "month": 1000})
    with pytest.raises(cm.BudgetExceeded):
        client.genres()
    assert fake.gets == [] and fake.posts == []


def test_stop_file_halts_before_the_next_call(make, tmp_path):
    client, fake, _ = make()
    client.genres()
    (tmp_path / "ops" / "STOP").write_text("")
    with pytest.raises(cm.BudgetExceeded, match="stopped"):
        client.genres()
    assert len(fake.gets) == 1


def test_budgets_from_env(monkeypatch):
    monkeypatch.setattr(cm, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("CHARTMETRIC_MAX_CREDITS_PER_RUN", "0")
    monkeypatch.delenv("CHARTMETRIC_MAX_CREDITS_PER_DAY", raising=False)
    monkeypatch.delenv("CHARTMETRIC_MAX_CREDITS_PER_MONTH", raising=False)
    assert cm.load_budgets() == {**cm.DEFAULT_BUDGETS, "run": 0}


# --- failures --------------------------------------------------------------------------------------

def test_bad_request_is_charged_logged_and_not_retried(make):
    client, fake, log = make([Resp(400, {"error": "'sortColumn' must be one of [...]"})])
    with pytest.raises(cm.ChartmetricError, match="HTTP 400"):
        client.genres()
    last = _logged(log)[-1]
    assert last["credits"] == 1 and not last["ok"] and "sortColumn" in last["error"]
    assert len(fake.gets) == 1 and client.used["run"] == 1


def test_server_errors_are_retried_and_every_attempt_charged(make):
    client, fake, _ = make([Resp(503, {}), Resp(200, {"obj": []})])
    assert client.genres() == []
    assert len(fake.gets) == 2 and client.used["run"] == 2


def test_gives_up_after_max_retries(make):
    client, fake, _ = make([Resp(500, {})] * 5)
    with pytest.raises(cm.ChartmetricError, match="still failing after 3 attempts"):
        client.genres()
    assert client.used["run"] == 3


def test_rate_limit_waits_then_retries(make):
    client, fake, _ = make([Resp(429, {"error": "slow down"}, {"X-RateLimit-Reset": "0"}), Resp(200, {"obj": []})])
    assert client.genres() == [] and len(fake.gets) == 2


def test_expired_token_is_refreshed(make):
    client, fake, _ = make([Resp(401, {"error": "jwt expired"}), Resp(200, {"obj": []})])
    assert client.genres() == []
    assert len(fake.posts) == 2


def test_out_of_credits_stops_the_run(make):
    client, _, _ = make([Resp(402, {"error": "Insufficient credits"})])
    with pytest.raises(cm.CreditsExhausted):
        client.genres()


# --- endpoints -------------------------------------------------------------------------------------

def test_artist_ids_returns_the_apple_id(make):
    client, _, _ = make()
    assert client.artist_ids(1)["itunes_artist_id"] == 1828570377


def test_artist_history_returns_daily_points(make):
    client, fake, _ = make()
    pts = client.artist_history(1, "spotify", "listeners", since="2026-12-01", interpolated=True)
    assert pts[0]["value"] == 10
    assert fake.gets[0][1] == {"field": "listeners", "since": "2026-12-01", "interpolated": "true"}


# --- usage summary (what the ops dashboard reads) ----------------------------------------------------

def test_usage_summary(make, monkeypatch):
    client, _, log = make([Resp(400, {"error": "bad"})])
    with pytest.raises(cm.ChartmetricError):
        client.genres()
    client.genres()
    monkeypatch.setattr(cm, "load_budgets", lambda: {"run": 1, "day": 2, "month": 3})
    u = cm.usage_summary(log, now=NOW)
    assert u["credits"] == {"last_run": 2, "today": 2, "month": 2, "all_time": 2}
    assert u["calls"] == {"ok": 1, "failed": 1}


# --- genre screen (free, applied before buying Apple IDs) ------------------------------------

def test_genre_ids_maps_names_and_skips_missing():
    genres = [{"id": 501169, "name": "indie rock"}, {"id": 501543, "name": "Indie Folk"}]
    assert cm.genre_ids(["indie rock", "indie folk", "stoner rock"], genres) == {"indie rock": 501169, "indie folk": 501543}


def test_top_genre_ids_follows_relevance_order_not_list_order():
    row = {"genre_smart_ordered": [{"3": 30}, {"1": 10}, {"2": 20}, {"4": 40}]}
    assert cm.top_genre_ids(row) == [10, 20, 30]


def test_genre_screen_keeps_a_pool_genre_in_the_top_three_only():
    accepted = {501169}
    assert cm.passes_genre_screen({"genre_smart_ordered": [{"1": 1}, {"2": 2}, {"3": 501169}]}, accepted)
    assert not cm.passes_genre_screen({"genre_smart_ordered": [{"1": 1}, {"2": 2}, {"3": 3}, {"4": 501169}]}, accepted)
    assert not cm.passes_genre_screen({}, accepted)
