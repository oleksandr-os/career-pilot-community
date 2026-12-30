import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import ValidationError

from backend.app.boards import fetch_board
from backend.app.daily import discover, initialize
from backend.app.discovery import Board, Preferences
from backend.app.jobs import JobStore
from backend.app.workflow import retry_delivery, run_daily


def board(provider):
    return Board(provider=provider, slug="example", company="Example Studio")


def test_daily_employer_boards_partial_report_and_offline_replay(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "store.db")
    prefs = Preferences(public_feeds=[], roles=["Engineer"], remote_regions=["USA"], hybrid_locations=[],
                        preferred_employment=["Full Time"], annual_usd_min=80000, annual_usd_max=90000,
                        boards=[board(provider) for provider in ("greenhouse", "lever", "ashby")])
    settings = tmp_path / "prefs.json"
    settings.write_text(prefs.model_dump_json())
    requested = []
    def handle(request):
        assert request.method == "GET" and "authorization" not in request.headers
        assert "Engineer" not in str(request.url)
        requested.append(request.url.host)
        data = {
            "jobicy.com": {"jobs": []},
            "boards-api.greenhouse.io": {"jobs": [{"id": 10, "title": "Engineer", "location": {"name": "USA"},
                                                   "absolute_url": "https://boards.greenhouse.io/example/jobs/10"}]},
            "api.ashbyhq.com": {"jobs": [{"isListed": False}, {"isListed": True, "title": "Engineer",
                              "jobUrl": "https://jobs.ashbyhq.com/example/10", "isRemote": True,
                              "location": "USA", "employmentType": "FullTime"}]},
        }
        if request.url.host == "api.lever.co":
            return httpx.Response(429)
        return httpx.Response(200, json=data[request.url.host])

    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handle), **kw))
    result = run_daily(store, settings, ZoneInfo("UTC"), tmp_path / "out")
    assert result["discovery_status"] == "partial"
    report = json.loads(Path(result["files"][0]).read_text())
    assert len(report["runs"]) == len(requested) == 4
    assert report["total_discovered"] == 2 and report["duplicates_removed"] == 0
    assert report["relevant_jobs_identified"] == 1
    assert report["assessments"][0]["source"] == "ashby/example"
    md = Path(result["files"][1]).read_text()
    assert "ashby/example ID 10" in md and "lever returned HTTP 429" in md
    settings.unlink()
    retry_delivery(store, datetime.now(UTC).date(), ZoneInfo("UTC"))
    assert len(requested) == 4 and Path(result["files"][1]).read_text() == md


def test_lever_public_pagination(monkeypatch):
    monkeypatch.setattr("backend.app.boards.sleep", lambda _: None)
    offsets = []
    def handle(request):
        offset = int(request.url.params["skip"])
        offsets.append(offset)
        return httpx.Response(200, json=[{"id": f"posting-{n}", "text": "Engineer",
            "hostedUrl": f"https://jobs.lever.co/example/{n}", "categories": {"location": "Remote - USA"},
            "workplaceType": "remote"} for n in range(offset, min(offset + 100, 101))])
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        result = fetch_board(board("lever"), client)
    assert offsets == [0, 100] and len(result) == 101 and result[-1].location == "USA"


@pytest.mark.parametrize("provider,slug", [("linkedin", "example"), ("lever", "../api"), ("ashby", "x?ref=1")])
def test_only_approved_api_endpoints(provider, slug):
    with pytest.raises(ValidationError):
        Board(provider=provider, slug=slug, company="Example Studio")


def test_upgrade_preserves_legacy_identity(tmp_path):
    store = JobStore(tmp_path / "store.db")
    with sqlite3.connect(store.path) as db:
        db.execute("""CREATE TABLE discovered_listings (id INTEGER PRIMARY KEY,
                    external_id INTEGER NOT NULL UNIQUE, url TEXT NOT NULL UNIQUE)""")
        db.execute("INSERT INTO discovered_listings VALUES (6,17,'https://jobicy.com/jobs/example')")
    prefs = Preferences(public_feeds=[], roles=["Example"], remote_regions=["USA"], hybrid_locations=[],
                        preferred_employment=["Full time"], annual_usd_min=100, annual_usd_max=200)
    data = {"jobs": [{"id": 17, "jobTitle": "Example", "companyName": "Example Studio",
                      "url": "https://jobicy.com/jobs/new-example"}]}
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=data))) as client:
        assert discover(store, prefs, client)["duplicates_removed"] == 1
    initialize(store)
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT listing_id FROM discovery_observations").fetchall() == [(6,)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_default_weekly_boards_verify_before_scoring_and_skip_repeat_sweep(tmp_path):
    from backend.app.daily import daily_report

    prefs = Preferences(roles=["Engineer"], remote_regions=["USA"], hybrid_locations=[],
                        preferred_employment=["Full time"], annual_usd_min=100, annual_usd_max=200)
    card = """<div class="job-tile-wrapper"><p class="comptitle">Example</p>
              <a href="/job/example/"><p class="jobtitle">Example Engineer</p></a></div>"""
    requests = []
    def handle(req):
        requests.append(req.url.host)
        if req.url.host == "freehire.me":
            return httpx.Response(200, json={"data": [
                {"source_type": "ats", "title": "Example Engineer", "company": "Employer", "public_slug": "example"},
                {"source_type": "aggregator", "public_slug": "linkedin-only"},
                {"source_type": "ats", "closed_at": "2026-01-02"}]})
        if req.url.host == "testdevjobs.com":
            return httpx.Response(200, text=card)
        assert req.url.host == "jobicy.com"
        return httpx.Response(200, json={"jobs": []})

    store = JobStore(tmp_path / "store.db")
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        assert discover(store, prefs, client)["total_discovered"] == 2
        assert discover(store, prefs, client)["total_discovered"] == 0
    assert requests == ["jobicy.com", "freehire.me", "testdevjobs.com", "jobicy.com"]
    report = daily_report(store, datetime.now(UTC).date(), ZoneInfo("UTC"))
    assert report["relevant_jobs_identified"] == 0
    assert all(job["score"] is None for job in report["assessments"])


def test_public_feed_formats_and_haystack_search_only():
    from backend.app.feeds import fetch_feed

    def handle(req):
        if req.url.host == "haystackapp.io":
            assert json.loads(req.content)["params"] == {"name": "search_jobs", "arguments": {
                "query": "Example Engineer", "posted_within_days": 7, "limit": 20}}
            return httpx.Response(200, json={"result": {"structuredContent": {"jobs": [{
                "id": "synthetic", "company": "Example", "title": "Example Engineer", "url":
                "https://haystackapp.io/jobs/synthetic", "auto_apply_url": "https://example.test/never-visit"}]}}})
        if req.url.host == "remoteok.com":
            return httpx.Response(200, json=[{"legal": "attribution"}, {"id": "a", "position": "Engineer",
                                            "company": "Example", "url": "https://remoteok.com/jobs/a"}])
        if req.url.host == "remotive.com":
            return httpx.Response(200, json={"jobs": [{"id": 5, "title": "Engineer", "company_name": "Example",
                                                      "url": "https://remotive.com/jobs/a"}]})
        assert req.url.host == "weworkremotely.com"
        return httpx.Response(200, text="""<rss><channel><item><title>Example: Engineer</title>
            <link>https://weworkremotely.com/remote-jobs/example</link></item></channel></rss>""")
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        for feed in ["Haystack", "Remote OK", "Remotive", "We Work Remotely"]:
            assert len(fetch_feed(feed, client, ["Example Engineer"])) == 1


@pytest.mark.parametrize("provider, payload, url", [
    ("gem", [{"id": "a1", "title": "Engineer", "location": {"name": "US"},
              "absolute_url": "https://jobs.gem.com/example/a1"}], "https://jobs.gem.com/example/a1"),
    ("workable", {"jobs": [{"shortcode": "W1", "title": "Engineer", "country": "US",
                            "telecommuting": True}]}, "https://apply.workable.com/example/j/W1/"),
    ("smartrecruiters", {"totalFound": 1, "content": [{"name": "Engineer", "id": "102",
                         "location": {"country": "US", "remote": True}}]}, "https://jobs.smartrecruiters.com/example/102"),
])
def test_other_employer_boards(provider, payload, url):
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))) as client:
        rows = fetch_board(board(provider), client)
    assert len(rows) == 1 and str(rows[0].source_url) == url


def test_rate_limited_host_stops_sibling_boards(tmp_path):
    prefs = Preferences(public_feeds=[], roles=["Engineer"], remote_regions=["USA"], hybrid_locations=[],
                        preferred_employment=["Full time"], annual_usd_min=100, annual_usd_max=200,
                        boards=[board("lever"), Board(provider="lever", slug="other", company="Other")])
    hits = []
    def handle(req):
        hits.append(req.url.path)
        if req.url.host == "jobicy.com":
            return httpx.Response(200, json={"jobs": []})
        return httpx.Response(429)
    from backend.app.discovery import SourceError
    with httpx.Client(transport=httpx.MockTransport(handle)) as client, pytest.raises(SourceError, match="Skipped"):
        discover(JobStore(tmp_path / "store.db"), prefs, client)
    assert hits == ["/api/jobs", "/v0/postings/example"]
