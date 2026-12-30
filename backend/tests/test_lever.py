import json
import sqlite3
import sys
from datetime import UTC, datetime
from email.parser import BytesParser
from email.policy import default
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest

from backend.app import cli, lever
from backend.app.applications import inspect, record
from backend.app.daily import daily_report
from backend.app.jobs import JobInput
from backend.app.local_files import WorkflowBusy
from backend.app.resumes import draft, export_or_approve

POSTING = "https://jobs.lever.co/example/12345678-1234-1234-1234-123456789abc"


@pytest.fixture
def application(resume_inputs, tmp_path, monkeypatch):
    store, profile, _, root = resume_inputs
    store.save(JobInput(title="Example Engineer", company="Example Team", source_url=POSTING))
    version = draft(store, profile, POSTING, None, root)["version"]
    app = record(store, "create", resume_version=version)["application_id"]
    file = tmp_path / "applicant.json"
    file.write_text(json.dumps({"name": "Example Candidate", "email": "example@example.test"}))
    monkeypatch.setenv("CAREERPILOT_DB_PATH", str(store.path))
    monkeypatch.delenv("CAREERPILOT_LEVER_API_KEY", raising=False)
    monkeypatch.delenv("CAREERPILOT_LEVER_SITE", raising=False)
    return store, app, version, file, root


def authorized(application, monkeypatch):
    store, app, version, file, root = application
    export_or_approve(store, version, root, True)
    monkeypatch.setenv("CAREERPILOT_LEVER_API_KEY", "synthetic-key")
    monkeypatch.setenv("CAREERPILOT_LEVER_SITE", "example")
    return lever.submit(store, app, version, file)["approval"]


def test_cli_preview_and_confirm_actual_wire_format(application, monkeypatch, capsys):
    store, app, version, file, root = application
    export_or_approve(store, version, root, True)
    with sqlite3.connect(store.path) as db:
        exact_pdf = db.execute("SELECT pdf FROM resume_versions WHERE id=?", (version,)).fetchone()[0]
    args = ["careerpilot", "submit", "lever", app, "--resume", version, "--applicant-file", str(file)]
    monkeypatch.setattr(sys, "argv", args)
    history = inspect(store, app)
    calls = []
    raw = b'{"ok": true, "applicationId": "example-abc-123"}'

    class FakeConnection:
        def __init__(self, host, timeout):
            assert host == "api.lever.co" and timeout > 0
            calls.append(host)
        def request(self, method, path, body, headers):
            assert method == "POST" and urlsplit(path).path == POSTING.replace("https://jobs.lever.co", "/v0/postings")
            assert parse_qs(urlsplit(path).query) == {"key": ["synthetic-key"]}
            envelope = ("Content-Type: " + headers["content-type"] + "\r\n\r\n").encode() + body
            parts = {p.get_param("name", header="content-disposition"): p
                     for p in BytesParser(policy=default).parsebytes(envelope).iter_parts()}
            assert set(parts) == {"name", "email", "resume"}
            assert parts["email"].get_payload(decode=True) == b"example@example.test"
            assert parts["resume"].get_filename() == "resume.pdf"
            assert parts["resume"].get_payload(decode=True) == exact_pdf
            assert inspect(store, app)["status"] == "awaiting_confirmation"
            with pytest.raises(WorkflowBusy):
                record(store, "attempt", app, resume_version=version)
        def getresponse(self):
            return self
        status = 200
        def getheader(self, name, fallback):
            return "application/json; charset=utf-8"
        def read(self, limit):
            return raw
        def close(self):
            pass

    monkeypatch.setattr(lever, "HTTPSConnection", FakeConnection)
    assert cli.main() == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["status"] == "dry_run" and calls == [] and inspect(store, app) == history
    monkeypatch.setattr(sys, "argv", [*args, "--dry-run"])
    assert cli.main() == 0 and json.loads(capsys.readouterr().out) == preview
    monkeypatch.setenv("CAREERPILOT_LEVER_SITE", "example")
    monkeypatch.setenv("CAREERPILOT_LEVER_API_KEY", "synthetic-key")
    monkeypatch.setattr(sys, "argv", [*args, "--approve", preview["approval"]])
    assert cli.main() == 0
    confirmed = json.loads(capsys.readouterr().out)
    assert confirmed["status"] == "submitted" and confirmed["receipt_reference"] == "example-abc-123"
    events = inspect(store, app)["events"]
    assert events[-2]["kind"] == "attempt" and preview["approval"] in events[-2]["note"]
    assert events[-1]["actor"] == "lever_adapter" and events[-1]["attempt_id"] == confirmed["attempt_id"]
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT receipt FROM application_events WHERE kind='confirm'").fetchone()[0] == raw
    assert cli.main() == 1 and len(calls) == 1
    assert daily_report(store, datetime.now(UTC).date(), ZoneInfo("UTC"))["stages"]["successfully_submitted_applications"]["count"] == 1
    assert "synthetic-key" not in json.dumps([preview, events, confirmed])


def test_rechecks_inputs_permission_and_resume_before_attempt(application, monkeypatch):
    store, app, version, file, root = application
    monkeypatch.setattr(lever, "_post", lambda *a: pytest.fail("unexpected submission"))
    preview = lever.submit(store, app, version, file)["approval"]
    with pytest.raises(ValueError, match="approve this resume"):
        lever.submit(store, app, version, file, preview)
    export_or_approve(store, version, root, True)
    with pytest.raises(ValueError, match="current preview"):
        lever.submit(store, app, version, file, preview)
    preview = lever.submit(store, app, version, file)["approval"]
    with pytest.raises(ValueError, match="employer-authorized"):
        lever.submit(store, app, version, file, preview)
    monkeypatch.setenv("CAREERPILOT_LEVER_API_KEY", "synthetic-key")
    monkeypatch.setenv("CAREERPILOT_LEVER_SITE", "different")
    with pytest.raises(ValueError, match="employer-authorized"):
        lever.submit(store, app, version, file, preview)
    monkeypatch.setenv("CAREERPILOT_LEVER_SITE", "example")
    with pytest.raises(ValueError, match="exact resume"):
        lever.submit(store, app, "wrong-version", file, preview)
    file.write_text('{"name":"Updated Candidate","email":"new@example.test"}')
    with pytest.raises(ValueError, match="current preview"):
        lever.submit(store, app, version, file, preview)
    assert [e["kind"] for e in inspect(store, app)["events"]] == ["create"]
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE resume_versions SET pdf=? WHERE id=?", (b"modified", version))
    with pytest.raises(ValueError, match="integrity"):
        lever.submit(store, app, version, file, preview)


@pytest.mark.parametrize("url", [
    "https://jobs.lever.co.example.test/example/12345678-1234-1234-1234-123456789abc",
    POSTING.replace("https:", "http:"), POSTING + "/unexpected",
])
def test_other_destinations_rejected(resume_inputs, tmp_path, url):
    store, profile, _, root = resume_inputs
    store.save(JobInput(title="Example Role", company="Example Team", source_url=url))
    version = draft(store, profile, url, None, root)["version"]
    app = record(store, "create", resume_version=version)["application_id"]
    file = tmp_path / "applicant.json"
    file.write_text('{"name":"Example","email":"fake@example.test"}')
    with pytest.raises(ValueError, match="canonical HTTPS"):
        lever.submit(store, app, version, file)


@pytest.mark.parametrize(("response", "expected"), [
    ((200, "application/json", b'{"ok":true}'), "uncertain"),
    ((200, "application/json", b'{"ok":1,"applicationId":"id"}'), "uncertain"),
    ((200, "application/json", b'{"ok":false,"ok":true,"applicationId":"id"}'), "uncertain"),
    ((200, "text/html", b'{"ok":true,"applicationId":"id"}'), "uncertain"),
    ((200, "application/json", b'invalid'), "uncertain"),
    ((307, "", b""), "uncertain"),
    ((503, "application/json", b'{"ok":false,"error":"unavailable"}'), "uncertain"),
    (None, "uncertain"),
    ((422, "application/json", b'{"ok":false,"error":"validation error"}'), "failed"),
    ((429, "", b""), "failed"),
])
def test_outcomes_block_blind_retries(application, monkeypatch, response, expected):
    store, app, version, file, _ = application
    approval = authorized(application, monkeypatch)
    calls = []
    def send(*args):
        calls.append(1)
        if response is None:
            raise TimeoutError("simulated timeout with synthetic-key")
        return response
    monkeypatch.setattr(lever, "_post", send)
    result = lever.submit(store, app, version, file, approval)
    assert result["status"] == expected and "synthetic-key" not in result["reason"]
    with pytest.raises(ValueError):
        lever.submit(store, app, version, file, approval)
    assert calls == [1] and inspect(store, app)["attempts"][0]["status"] == expected
    assert daily_report(store, datetime.now(UTC).date(), ZoneInfo("UTC"))["stages"]["successfully_submitted_applications"]["count"] == 0


def test_process_interruption_preserves_started_attempt(application, monkeypatch):
    store, app, version, file, _ = application
    approval = authorized(application, monkeypatch)
    def interrupted(*args):
        raise SystemExit(17)
    monkeypatch.setattr(lever, "_post", interrupted)
    with pytest.raises(SystemExit):
        lever.submit(store, app, version, file, approval)
    assert inspect(store, app)["status"] == "awaiting_confirmation"
    with pytest.raises(ValueError, match="outstanding"):
        lever.submit(store, app, version, file, approval)


def test_approval_and_receipt_cannot_cross_applications(application, resume_inputs, monkeypatch):
    store, app, version, file, root = application
    first_approval = authorized(application, monkeypatch)
    receipt = b'{"ok":true,"applicationId":"example-123"}'
    monkeypatch.setattr(lever, "_post", lambda *args: (200, "application/json", receipt))
    assert lever.submit(store, app, version, file, first_approval)["status"] == "submitted"
    other = POSTING[:-1] + "d"
    store.save(JobInput(title="Other Example Engineer", company="Example Team", source_url=other))
    other_version = draft(store, resume_inputs[1], other, None, root)["version"]
    other_id = record(store, "create", resume_version=other_version)["application_id"]
    export_or_approve(store, other_version, root, True)
    with pytest.raises(ValueError, match="current preview"):
        lever.submit(store, other_id, other_version, file, first_approval)
    assert not inspect(store, other_id)["attempts"]
    review = lever.submit(store, other_id, other_version, file)["approval"]
    assert lever.submit(store, other_id, other_version, file, review)["status"] == "uncertain"
    assert inspect(store, other_id)["status"] == "uncertain"
