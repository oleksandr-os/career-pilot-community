import json
import sqlite3
import subprocess
import sys
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from backend.app import cli, discovery
from backend.app.daily import daily_report, discover
from backend.app.discovery import Posting, Preferences, SourceError, assess
from backend.app.jobs import JobInput, JobStore


PROFILE = {"roles": ["Platform Engineer"], "remote_regions": ["Anywhere", "Test Region"],
           "hybrid_locations": ["Test City"], "preferred_employment": ["Full Time"],
           "public_feeds": [], "annual_usd_min": 80000, "annual_usd_max": 90000}
JOB = {"id": 17, "jobTitle": "Platform Engineer", "companyName": "Example Labs",
       "jobGeo": "Anywhere", "jobType": ["full-time"], "salaryCurrency": "USD",
       "salaryPeriod": "yearly", "salaryMin": 70000, "salaryMax": 85000,
       "url": "https://jobicy.com/jobs/synthetic-17"}


def call_discovery(store, handler):
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        return discover(store, Preferences(**PROFILE), client)


def test_daily_cli_source_pagination_replay_and_provenance(tmp_path, monkeypatch, capsys):
    store = JobStore(tmp_path / "store.sqlite3")
    store.initialize()
    store.save(JobInput(title="Original", company="Example Labs", source_url=JOB["url"]))
    prefs = tmp_path / "prefs.json"
    prefs.write_text(json.dumps(PROFILE))
    monkeypatch.setenv("CAREERPILOT_DB_PATH", str(store.path))
    monkeypatch.setattr(discovery, "sleep", lambda _: None)
    calls = []
    second = {**JOB, "id": 18, "url": "https://jobicy.com/jobs/synthetic-18", "jobTitle": "Designer"}
    def handler(request):
        assert request.method == "GET" and request.url.host == "jobicy.com"
        assert "authorization" not in request.headers
        assert "Platform" not in str(request.url)
        calls.append(request.url.params.get("cursor"))
        if calls[-1]:
            return httpx.Response(200, json={"jobs": [second, JOB], "nextCursor": None})
        return httpx.Response(200, json={"jobs": [JOB], "nextCursor": "next"})
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(sys, "argv", ["careerpilot", "discover", "--preferences", str(prefs)])
    assert cli.main() == 0
    first = json.loads(capsys.readouterr().out)
    assert first["total_discovered"] == 3 and first["duplicates_removed"] == 2
    assert cli.main() == 0
    retry = json.loads(capsys.readouterr().out)
    assert retry["duplicates_removed"] == 3
    assert calls == [None, "next"] * 2
    prefs.unlink()
    def report(fmt):
        return subprocess.check_output([sys.executable, "-m", "backend.app.cli", "report", "--format", fmt], text=True)
    raw = report("json")
    result = json.loads(raw)
    assert result["status"] == "completed"
    assert [run["id"] for run in result["runs"]] == [first["run_id"], retry["run_id"]]
    assert all(run["finished"] and run["preferences_digest"] and run["rule_version"] for run in result["runs"])
    assert (result["total_discovered"], result["duplicates_removed"], result["relevant_jobs_identified"]) == (6, 5, 1)
    assert len(result["assessments"]) == 2
    match = result["assessments"][0]
    assert match["score"] == 100 and match["run_id"] == retry["run_id"]
    assert len(match["reasons"]) == 4
    assert result["follow_up_recommendations"][0]["source_url"] == JOB["url"]
    assert result["stages"]["successfully_submitted_applications"] == {"status": "not_run"}
    rendered = report("markdown")
    for part in ("Jobicy", "100/100", JOB["url"], retry["run_id"], "Submitted", "Duplicates removed: 5"):
        assert part.lower() in rendered.lower()
    assert report("json") == raw
    out = tmp_path / "reports"
    subprocess.run([sys.executable, "-m", "backend.app.cli", "report", "--output-dir", str(out)], check=True)
    assert next(out.glob("*.md")).read_text() == rendered
    assert json.loads(next(out.glob("*.json")).read_text()) == result


@pytest.mark.parametrize(("changes", "score", "relevant"), [
    ({"location": "Test State, Test Region"}, 75, False),
    ({"location": "LATAM,  Canada,  Test Region"}, 100, True),
    ({"title": "Onsite Platform Engineer"}, 75, False),
    ({"title": "Hybrid Platform Engineer", "location": "Test City"}, 100, True),
    ({"title": "Hybrid Platform Engineer"}, 75, False),
    ({"salary_max": 60000, "salary_min": 55000}, 80, False),
    ({"period": "hourly", "employment": ["Contract"]}, 70, True),
    ({"currency": "EUR"}, 80, True),
    ({"salary_min": None, "salary_max": None}, 80, True),
    ({"title": "Designer"}, 55, False),
])
def test_preference_evidence(changes, score, relevant):
    fields = dict(title=JOB["jobTitle"], company="Example Labs", source_url=JOB["url"], external_id=17,
                  location="Anywhere", employment=["Full-Time"], salary_min=70000, salary_max=85000,
                  currency="USD", period="yearly")
    result = assess(Posting(**(fields | changes)), Preferences(**PROFILE))
    assert result["score"] == score
    assert result["relevant"] is relevant
    assert bool(result["follow_up"]) is relevant


def test_source_failure_rolls_back_and_is_distinct_from_empty(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "new.sqlite3")
    zone = ZoneInfo("UTC")
    today = datetime.now(UTC).date()
    get_report = lambda: daily_report(store, today, zone)
    assert get_report()["status"] == "not_run" and not store.path.exists()
    monkeypatch.setattr(discovery, "sleep", lambda _: None)
    def failed_page(request):
        if "cursor" in request.url.params:
            return httpx.Response(429)
        return httpx.Response(200, json={"jobs": [JOB], "nextCursor": "second"})
    with pytest.raises(SourceError, match="429"):
        call_discovery(store, failed_page)
    failed = get_report()
    assert failed["status"] == "failed" and failed["total_discovered"] is None
    assert failed["assessments"] == []
    call_discovery(store, lambda _: httpx.Response(200, json={"jobs": []}))
    partial = get_report()
    assert partial["status"] == "partial" and partial["total_discovered"] == 0
    assert partial["runs"][0]["error"]


def test_window_uses_local_midnights_across_dst(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite3")
    run = call_discovery(store, lambda _: httpx.Response(200, json={"jobs": [JOB]}))
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE discovery_runs SET started=? WHERE id=?", ("2026-03-09T03:59:59+00:00", run["run_id"]))
    zone = ZoneInfo("America/New_York")
    day = daily_report(store, date(2026, 3, 8), zone)
    assert day["window_start"].endswith("-05:00") and day["window_end"].endswith("-04:00")
    assert day["total_discovered"] == 1
    assert daily_report(store, date(2026, 3, 9), zone)["status"] == "not_run"
