"""Offline tests for scripts/probe_chartmetric.py against a fake Chartmetric (documented shapes)."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import probe_chartmetric as pc

REFRESH = "refresh-SECRET-123"
ACCESS = "access-SECRET-456"
RATE = {"X-RateLimit-Limit": "2", "X-RateLimit-Remaining": "1", "X-RateLimit-Reset": "0"}


class Resp:
    def __init__(self, status, body, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or dict(RATE)
        self.text = json.dumps(body)

    @property
    def ok(self):
        return self.status_code < 400

    def json(self):
        return self._body


def _artist(cm_id, stage="developing", tags=(1,)):
    return {"cm_artist": cm_id, "name": f"A{cm_id}", "cm_tag": list(tags), "genres": "Indie Rock, Rock",
            "genre_smart_ordered": [{"0": 1}], "career_status": {"stage": stage, "stage_score": 40}}


def _points(n=5, daily=False):
    return [{"timestp": f"2026-11-{i + 1:02d}T00:00:00.000Z", "value": 1000 + i, "diff": 1,
             "weekly_diff": 7, **({"daily_diff": 1} if daily else {})} for i in range(n)]


class FakeChartmetric:
    def __init__(self, rotate=False, fail_token=False, first_429=False):
        self.rotate, self.fail_token, self.pending_429 = rotate, fail_token, first_429
        self.requests = []

    def post(self, url, json=None, timeout=None):
        self.requests.append(("POST", url, json))
        if self.fail_token:
            return Resp(401, {"error": "bad token"})
        return Resp(200, {"token": ACCESS, "expires_in": 3600, "scope": "api",
                          "refresh_token": "rotated-NEW" if self.rotate else json["refreshtoken"]})

    def get(self, url, params=None, timeout=None, headers=None):
        assert headers["Authorization"] == f"Bearer {ACCESS}"
        path = url.removeprefix(pc.API)
        self.requests.append(("GET", path, params))
        if self.pending_429:
            self.pending_429 = False
            return Resp(429, {"error": "slow down"})
        if path == "/api/genres":
            return Resp(200, {"obj": [{"id": 1, "name": "Indie Rock"}, {"id": 2, "name": "Pop"}]})
        if path == "/api/artist/list/filter":
            if params["sortColumn"].startswith("daily"):
                return Resp(400, {"error": "invalid sortColumn"})
            stage = params.get("career_stage", "developing")
            return Resp(200, {"obj": {"obj": [_artist(10, stage), _artist(11, stage, tags=(1, 5))],
                                      "offset": 0, "total": 2}})
        if path.endswith("/get-ids"):
            return Resp(200, {"obj": [{"cm_artist": 10, "itunes_artist_id": 555, "spotify_artist_id": "x"}]})
        if path.endswith("/tracks"):
            return Resp(200, {"obj": [{"name": "Song", "itunes_track_ids": [1, 2]}, {"name": "B", "itunes_track_ids": []}]})
        if "/stat/" in path:
            field = params["field"]
            return Resp(200, {"obj": {"link": "u", field: _points(daily=params.get("interpolated") == "true")}})
        return Resp(200, {"obj": {"id": 10, "name": "A10"}})


@pytest.fixture
def run_probe(tmp_path, monkeypatch):
    monkeypatch.setattr(pc.time, "sleep", lambda s: None)

    def go(**fake_kw):
        fake = FakeChartmetric(**fake_kw)
        probe = pc.Probe(REFRESH, tmp_path, session=fake, delay=0)
        pc.run(probe, n_artists=1)
        return probe, fake, pc.write_report(probe, REFRESH).read_text()
    return go


def test_full_probe_answers_the_plan_questions(run_probe):
    probe, fake, report = run_probe()
    assert "no -- the response echoes the same refresh token" in report
    assert "`expires_in` = 3600" in report
    assert "'X-RateLimit-Limit': '2'" in report
    assert "2/2 list that ID in `cm_tag`" in report                    # genre filter checked
    assert "stages returned: ['developing']" in report
    assert "HTTP 400 for `daily_diff_percent` sort" in report           # undocumented call recorded, not fatal
    assert "median gap 1.0 days" in report and "'diff'" in report
    assert "`daily_diff` present" in report
    assert "1/1 probed artists have `itunes_artist_id`" in report
    assert "1/2 tracks carry `itunes_track_ids`" in report
    assert "| `obj[].itunes_artist_id` | int | 555 |" in report          # field listing
    # Only the top artist from the growth list is probed in depth.
    assert all("/11" not in r[1] for r in fake.requests if r[0] == "GET")


def test_secrets_never_reach_disk(run_probe, tmp_path):
    run_probe()
    for f in tmp_path.iterdir():
        text = f.read_text()
        assert REFRESH not in text and ACCESS not in text, f.name


def test_rotation_is_flagged(run_probe):
    _, _, report = run_probe(rotate=True)
    assert "**Refresh token rotation:** YES" in report


def test_rotated_refresh_token_never_reaches_disk(run_probe, tmp_path):
    probe, _, _ = run_probe(rotate=True)
    assert probe.new_refresh_token == "rotated-NEW"
    for f in tmp_path.iterdir():
        assert "rotated-NEW" not in f.read_text(), f.name


def test_all_headers_saved_and_credit_headers_reported(run_probe, tmp_path, monkeypatch):
    orig_get = FakeChartmetric.get

    def get_with_usage(self, *a, **kw):
        resp = orig_get(self, *a, **kw)
        resp.headers = {**resp.headers, "X-Credits-Remaining": "480", "Set-Cookie": "session=abc"}
        return resp

    monkeypatch.setattr(FakeChartmetric, "get", get_with_usage)
    probe, _, report = run_probe()
    assert "'X-Credits-Remaining': '480'" in report
    saved = json.loads(sorted(tmp_path.glob("02_*.json"))[0].read_text())
    assert saved["headers"]["X-Credits-Remaining"] == "480" and "Set-Cookie" not in saved["headers"]


def test_no_credit_headers_says_check_the_dashboard(run_probe):
    _, _, report = run_probe()
    assert "**Credit/usage headers:** none seen" in report


def test_failed_token_stops_early(run_probe):
    probe, fake, report = run_probe(fail_token=True)
    assert [c["name"] for c in probe.calls] == ["token"]
    assert probe.calls[0]["status"] == 401


def test_429_is_retried(run_probe):
    probe, fake, _ = run_probe(first_429=True)
    genres_calls = [r for r in fake.requests if r[1] == "/api/genres"]
    assert len(genres_calls) == 2 and probe.calls[1]["status"] == 200


def test_field_paths_merges_optional_fields_across_items():
    paths = pc.field_paths({"obj": [{"a": 1}, {"a": 2, "b": None}, {"b": "x"}]})
    assert paths["obj[].a"]["example"] == "1"
    assert paths["obj[].b"]["types"] == {"NoneType", "str"} and paths["obj[].b"]["example"] == "x"


def test_dry_run_makes_no_calls(capsys, monkeypatch):
    monkeypatch.setattr(pc.requests, "Session", lambda: pytest.fail("network used in dry run"))
    assert pc.main(["--dry-run"]) == 0
    assert "POST /api/token" in capsys.readouterr().out


def test_missing_token_is_a_clear_error(monkeypatch, capsys):
    monkeypatch.setattr(pc, "load_dotenv", lambda *a, **k: None)
    monkeypatch.delenv("CHARTMETRIC_REFRESH_TOKEN", raising=False)
    assert pc.main([]) == 1
    assert "CHARTMETRIC_REFRESH_TOKEN isn't set" in capsys.readouterr().err
