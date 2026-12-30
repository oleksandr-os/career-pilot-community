import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from backend.app import applications
from backend.app.applications import inspect, record
from backend.app.daily import daily_report
from backend.app.jobs import JobInput, JobStore
from backend.app.local_files import WorkflowBusy, exclusive_run
from backend.app.reporting import markdown_daily
from backend.app.resumes import draft, export_or_approve


@pytest.fixture
def tracked(resume_inputs):
    store, profile, url, root = resume_inputs
    version = draft(store, profile, url, None, root)["version"]
    app = record(store, "create", resume_version=version)
    return store, version, app["application_id"], root


def test_cli_verified_confirmation_survives_restart(tracked, tmp_path, monkeypatch):
    store, version, app, root = tracked
    monkeypatch.setenv("CAREERPILOT_DB_PATH", str(store.path))

    def cli(*args, ok=True):
        run = subprocess.run([sys.executable, "-m", "backend.app.cli", *args],
                             text=True, capture_output=True, timeout=20)
        if not ok:
            assert run.returncode != 0, run.stdout
            return run.stderr
        assert run.returncode == 0, run.stderr
        return json.loads(run.stdout)

    assert cli("application", "create", "--resume", version)["application_id"] == app
    cli("application", "attempt", app, "--resume", version, ok=False)
    cli("application", "needs-input", app, "--note", "Confirm availability")
    report = cli("report")
    for stage in ("applications_awaiting_user_input", "applications_awaiting_resume_approval"):
        assert report["stages"][stage]["count"] == 1
    cli("resume", "approve", version, "--output-dir", root)
    cli("application", "attempt", app, "--resume", version, ok=False)
    cli("application", "resolve-input", app)
    started = cli("application", "attempt", app, "--resume", version)
    attempt = started["attempts"][0]["attempt_id"]
    assert started["status"] == "awaiting_confirmation"
    receipt = tmp_path / "receipt.txt"
    receipt.write_text("Example ATS received your Quality Engineer application. Reference ATS-412.")
    confirm = ("application", "confirm", app, "--attempt", attempt, "--receipt", receipt)
    cli(*confirm, "--reference", "ATS-412", ok=False)
    cli(*confirm, "--reference", "ATS-41", "--verified", ok=False)
    cli("application", "uncertain", app, "--attempt", attempt, "--note", "Connection closed")
    cli("application", "attempt", app, "--resume", version, ok=False)
    assert cli("report")["stages"]["successfully_submitted_applications"]["count"] == 0
    assert cli(*confirm, "--reference", "ATS-412", "--verified")["status"] == "submitted"
    cli(*confirm, "--reference", "ATS-412", "--verified")
    cli("application", "attempt", app, "--resume", version, ok=False)
    cli("application", "note", app, "--note", "Recruiter scheduled a technical interview")
    history = cli("application", "history", app)
    assert [e["kind"] for e in history["events"]] == [
        "create", "needs-input", "resolve-input", "attempt", "uncertain", "confirm", "note"]
    assert history["events"][-1]["note"] == "Recruiter scheduled a technical interview"
    evidence = history["events"][-2]
    assert evidence["receipt_reference"] == "ATS-412"
    assert evidence["attempt_id"] == attempt and evidence["resume_version"] == version
    assert evidence["actor"] == "local_user" and evidence["occurred"]
    with closing(sqlite3.connect(store.path)) as db:
        assert db.execute("SELECT receipt FROM application_events WHERE kind='confirm'").fetchone()[0] == receipt.read_bytes()
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("DELETE FROM application_events")
    assert cli("application", "list")[0]["status"] == "submitted"
    report = cli("report")
    assert report["stages"]["successfully_submitted_applications"]["count"] == 1
    assert report["applications"]["submitted"][0]["resume_version"] == version
    assert "ATS-412" not in json.dumps(report)


def test_failures_resume_revisions_and_receipt_reuse(tracked, resume_inputs, tmp_path):
    store, v1, app, root = tracked
    _, profile, url, _ = resume_inputs
    v2 = draft(store, profile, url, None, root, ("evidence:1",))["version"]
    other = "https://example.test/jobs/second"
    store.save(JobInput(title="Engineer", company="Example Team", source_url=other))
    v3 = draft(store, profile, other, None, root)["version"]
    for version in (v1, v2, v3):
        export_or_approve(store, version, root, True)
    with pytest.raises(ValueError, match="another posting"):
        record(store, "use-resume", app, resume_version=v3)
    with pytest.raises(ValueError, match="exact resume"):
        record(store, "attempt", app, resume_version=v2)
    first = record(store, "attempt", app, resume_version=v1)["attempts"][0]["attempt_id"]
    with pytest.raises(ValueError, match="existing attempt"):
        record(store, "use-resume", app, resume_version=v2)
    record(store, "uncertain", app, attempt_id=first, note="Timeout")
    with pytest.raises(ValueError, match="Verify non-submission"):
        record(store, "fail", app, attempt_id=first, note="Timeout")
    record(store, "fail", app, attempt_id=first, note="Employer confirmed no application on file", verified=True)
    record(store, "use-resume", app, resume_version=v2)
    second = record(store, "attempt", app, resume_version=v2)["attempts"][-1]["attempt_id"]
    receipt = tmp_path / "receipt.txt"
    receipt.write_text("Application accepted. Reference JOB-123.")
    args = dict(receipt=receipt, reference="JOB-123", verified=True)
    with pytest.raises(ValueError, match="active attempt"):
        record(store, "confirm", app, attempt_id=first, **args)
    record(store, "confirm", app, attempt_id=second, **args)
    other_app = record(store, "create", resume_version=v3)["application_id"]
    third = record(store, "attempt", other_app, resume_version=v3)["attempts"][0]["attempt_id"]
    for body in (receipt.read_text(), "A second copy of JOB-123."):
        receipt.write_text(body)
        with pytest.raises(ValueError, match="already confirms"):
            record(store, "confirm", other_app, attempt_id=third, **args)
    report = daily_report(store, datetime.now(UTC).date(), ZoneInfo("UTC"))
    failed, = report["applications"]["failed"]
    assert (failed["attempt_id"], failed["resume_version"]) == (first, v1)
    submitted, = report["applications"]["submitted"]
    assert (submitted["attempt_id"], submitted["resume_version"]) == (second, v2)
    assert report["stages"]["failed_application_attempts"]["count"] == 1
    assert inspect(store, other_app)["status"] == "awaiting_confirmation"


def test_follow_up_at_local_day_boundary_and_historical_queues(tracked, monkeypatch):
    store, version, app, root = tracked
    zone = ZoneInfo("America/New_York")
    clock = datetime.now(UTC) + timedelta(days=2)
    day = clock.astimezone(zone).date()
    boundary = datetime.combine(day + timedelta(days=1), datetime.min.time(), zone).astimezone(UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz)

    monkeypatch.setattr(applications, "datetime", Clock)
    export_or_approve(store, version, root, True)
    clock = boundary - timedelta(microseconds=1)
    record(store, "needs-input", app, note="Check work location")
    record(store, "follow-up", app, due=day, note="Contact [recruiter]")
    record(store, "follow-up", app, due=day + timedelta(days=1), note="Contact [recruiter]")
    prior = daily_report(store, day, zone)
    assert prior["stages"]["applications_awaiting_user_input"]["count"] == 1
    assert not any("due" in action for action in prior["follow_up_recommendations"])
    clock = boundary
    record(store, "resolve-input", app)
    tomorrow = day + timedelta(days=1)
    due_report = daily_report(store, tomorrow, zone)
    assert due_report["stages"]["applications_awaiting_user_input"]["count"] == 0
    due, = [a for a in due_report["follow_up_recommendations"] if "due" in a]
    assert due["due"] == tomorrow.isoformat() and due["source_url"] == inspect(store, app)["source_url"]
    assert r"Contact \[recruiter\]" in markdown_daily(due_report)
    assert daily_report(store, day, zone) == prior
    record(store, "clear-follow-up", app)
    assert not any("due" in a for a in daily_report(store, tomorrow, zone)["follow_up_recommendations"])


def test_empty_and_locked_store_are_safe(tmp_path):
    store = JobStore(tmp_path / "empty.sqlite3")
    assert inspect(store) == []
    assert daily_report(store, date.today(), ZoneInfo("UTC"))["applications"] is None
    assert not store.path.exists()
    with exclusive_run(store.path), pytest.raises(WorkflowBusy):
        record(store, "create", resume_version="missing")
    with pytest.raises(ValueError, match="Unknown resume"):
        record(store, "create", resume_version="missing")
    assert inspect(store) == []


def test_confirmation_changes_live_report_but_redelivery_replays_frozen_snapshot(tracked, tmp_path, monkeypatch):
    import httpx
    from pathlib import Path

    from backend.app.workflow import retry_delivery, run_daily

    store, version, app, root = tracked
    export_or_approve(store, version, root, True)
    attempt = record(store, "attempt", app, resume_version=version)["attempts"][0]["attempt_id"]
    prefs = tmp_path / "prefs.json"
    prefs.write_text(json.dumps({"roles": ["Engineer"], "remote_regions": ["Anywhere"], "hybrid_locations": [],
                                 "preferred_employment": ["Full Time"], "public_feeds": [], "annual_usd_min": 1, "annual_usd_max": 2}))
    calls = []
    def empty_feed(request):
        calls.append(request.url)
        return httpx.Response(200, json={"jobs": []})
    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(empty_feed), **kw))
    zone = ZoneInfo("UTC")
    frozen = run_daily(store, prefs, zone, tmp_path / "reports")
    originals = [Path(path).read_bytes() for path in frozen["files"]]
    assert json.loads(originals[0])["stages"]["successfully_submitted_applications"]["count"] == 0
    receipt = tmp_path / "received.txt"
    receipt.write_text("Your application was received. Example reference Q-42.")
    record(store, "confirm", app, attempt_id=attempt, receipt=receipt, reference="Q-42", verified=True)
    day = date.fromisoformat(frozen["date"])
    assert daily_report(store, day, zone)["stages"]["successfully_submitted_applications"]["count"] == 1
    retry = retry_delivery(store, day, zone, tmp_path / "restored")
    assert [Path(path).read_bytes() for path in retry["files"]] == originals
    assert len(calls) == 1
    assert [e["kind"] for e in inspect(store, app)["events"]] == ["create", "attempt", "confirm"]
