"""Generate a reproducible example using synthetic jobs and local experience."""

from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

import httpx

from backend.app.daily import daily_report, initialize, record_discovery
from backend.app.discovery import Preferences
from backend.app.experience_match import load_experience
from backend.app.jobs import JobStore
from backend.app.reporting import markdown_daily


def demo():
    prefs = Preferences(roles=["Data Analyst"], remote_regions=["Canada"], hybrid_locations=["Toronto"],
                        preferred_employment=["Full Time"], public_feeds=[], jobicy_industry=None)
    role = {"id": 101, "jobTitle": "Data Analyst", "companyName": "Example Studio",
            "jobGeo": "Canada", "jobType": ["Full-Time"], "url": "https://jobicy.com/jobs/synthetic-101",
            "jobDescription": "Required: SQL\nRequired: dashboard validation\nPreferred: forecasting"}
    other = {**role, "id": 102, "jobGeo": "Germany", "url": "https://jobicy.com/jobs/synthetic-102"}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"jobs": [role, other, role]}))
    zone = ZoneInfo("America/Toronto")
    started = datetime(2026, 5, 12, 14, tzinfo=UTC)
    with TemporaryDirectory() as folder, httpx.Client(transport=transport) as client:
        directory = Path(folder)
        (directory / "master-resume.txt").write_text("Used SQL to reconcile order records.")
        (directory / "experience-bank.txt").write_text("Automated dashboard validation for a monthly review.")
        store = JobStore(directory / "demo.sqlite3")
        initialize(store)
        record_discovery(store, prefs, client, "synthetic-demo", started, load_experience(directory))
        return daily_report(store, started.astimezone(zone).date(), zone)


if __name__ == "__main__":
    print(markdown_daily(demo()))
