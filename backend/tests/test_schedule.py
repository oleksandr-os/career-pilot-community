import json
import plistlib
import smtplib
import sqlite3
import ssl
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from backend.app import cli, schedule
from backend.app.daily import discover
from backend.app.discovery import Preferences
from backend.app.email_delivery import load_mailbox
from backend.app.jobs import JobStore
from backend.app.workflow import retry_delivery, run_daily


@pytest.fixture
def environment(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "private" / "test.sqlite3")
    prefs = tmp_path / "prefs.json"
    prefs.write_text(json.dumps({"roles": ["Example Role"], "remote_regions": ["Example Region"],
                                 "hybrid_locations": [], "preferred_employment": ["Full Time"],
                                 "public_feeds": [], "annual_usd_min": 80_000, "annual_usd_max": 90_000}))
    monkeypatch.setenv("CAREERPILOT_DB_PATH", str(store.path))
    return store, prefs, tmp_path / "out"


def command(*args):
    return subprocess.run([sys.executable, "-m", "backend.app.cli", *args], capture_output=True, text=True, timeout=10)


def mock_source(monkeypatch, handler):
    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs))


def test_competing_processes_skip_active_scheduled_run(environment, monkeypatch):
    store, prefs, out = environment
    calls = []

    def handler(request):
        calls.append(request.url)
        for args in (("discover", "--preferences", str(prefs)), ("run-daily", "--preferences", str(prefs)),
                     ("retry-delivery", "--date", "2026-01-10")):
            competing = command(*args)
            assert competing.returncode == 75
            assert json.loads(competing.stderr)["status"] == "busy"
        return httpx.Response(200, json={"jobs": []})

    mock_source(monkeypatch, handler)
    zone = ZoneInfo("UTC")
    first = run_daily(store, prefs, zone, out)
    assert first["status"] == "delivered"
    prefs.unlink()
    second = run_daily(store, prefs, zone, out)
    assert second["status"] == "already_delivered" and second["run_id"] == first["run_id"]
    assert len(calls) == 1
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT count(*) FROM discovery_runs").fetchone() == (1,)


def test_expired_cloud_claim_cannot_start_discovery(environment):
    store, prefs, out = environment
    expired = command("run-daily", "--expected-date", "2000-01-01", "--preferences", str(prefs))
    assert expired.returncode != 0 and "reporting date changed" in expired.stderr
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT count(*) FROM scheduled_reports").fetchone() == (0,)


def test_retry_after_partial_write_replays_exact_bytes_offline(environment, monkeypatch):
    store, prefs, out = environment
    zone = ZoneInfo("UTC")
    mock_source(monkeypatch, lambda _: httpx.Response(200, json={"jobs": []}))
    day = datetime.now(zone).date()
    broken = out / zone.key / f"daily-{day}.md"
    broken.mkdir(parents=True)
    with pytest.raises(OSError, match="Report retained"):
        run_daily(store, prefs, zone, out)
    with sqlite3.connect(store.path) as db:
        snapshot = db.execute("SELECT json_body,markdown_body,delivery_attempts,delivery_error,delivered_at FROM scheduled_reports").fetchone()
    assert snapshot[2] == 1 and snapshot[3] and snapshot[4] is None
    assert broken.with_suffix(".json").read_bytes() == snapshot[0].encode()

    # Later evidence changes the live daily report. Offline delivery must replay the earlier bytes.
    with httpx.Client() as client:
        discover(store, Preferences.model_validate_json(prefs.read_bytes()), client)
    prefs.unlink()
    broken.rmdir()
    attempt = command("retry-delivery", "--date", str(day), "--timezone", zone.key)
    assert attempt.returncode == 0, attempt.stderr
    files = [Path(path).read_bytes() for path in json.loads(attempt.stdout)["files"]]
    assert files == [body.encode() for body in snapshot[:2]]
    assert len(json.loads(files[0])["runs"]) == 1
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT count(*) FROM discovery_runs").fetchone() == (2,)
        assert db.execute("SELECT delivery_attempts, delivery_error, delivered_at IS NOT NULL FROM scheduled_reports").fetchone() == (2, None, 1)


def test_discovery_failure_delivers_report_and_signals_failure(environment, monkeypatch, capsys):
    store, prefs, out = environment
    mock_source(monkeypatch, lambda _: httpx.Response(503))
    monkeypatch.setattr(sys, "argv", ["careerpilot", "run-daily", "--preferences", str(prefs), "--output-dir", str(out)])
    assert cli.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "delivered" and result["discovery_status"] == "failed"
    report = json.loads(Path(result["files"][0]).read_text())
    assert report["total_discovered"] is None
    assert report["runs"][0]["error"] == "Jobicy returned HTTP 503"
    assert cli.main() == 1
    assert json.loads(capsys.readouterr().out)["status"] == "already_delivered"


def test_crash_releases_lock_and_offline_retry_reports_interruption(environment):
    store, prefs, out = environment
    # Exit after the real workflow records its discovery intent but before the fetch returns.
    script = """import os, sys
from pathlib import Path
from zoneinfo import ZoneInfo
from backend.app import daily, workflow
from backend.app.jobs import JobStore
daily.fetch_jobicy = lambda client, industry: os._exit(17)
workflow.run_daily(JobStore(Path(sys.argv[1])), Path(sys.argv[2]), ZoneInfo('UTC'), Path(sys.argv[3]))
"""
    proc = subprocess.run([sys.executable, "-c", script, str(store.path), str(prefs), str(out)], timeout=10)
    assert proc.returncode == 17
    day = datetime.now(UTC).date()
    result = retry_delivery(store, day, ZoneInfo("UTC"), out)
    report = json.loads(Path(result["files"][0]).read_text())
    assert result["discovery_status"] == "failed" and len(report["runs"]) == 1
    assert report["runs"][0]["error"] == "Discovery was interrupted"


def test_retry_for_unknown_date_performs_no_fetch(environment):
    store, _, out = environment
    with pytest.raises(ValueError, match="No scheduled discovery"):
        retry_delivery(store, datetime.now(UTC).date(), ZoneInfo("UTC"), out)
    assert not out.exists()


def test_launchagent_opt_in_lifecycle(environment, tmp_path, monkeypatch):
    store, prefs, out = environment
    monkeypatch.setattr(schedule.sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    loaded = set()
    def launchctl(args, **kwargs):
        assert args[0] == "/bin/launchctl"
        if args[1] == "bootstrap":
            loaded.add(schedule.LABEL)
        if args[1] == "bootout":
            loaded.remove(schedule.LABEL)
        return subprocess.CompletedProcess(args, int(not loaded and args[1] == "print"))
    monkeypatch.setattr(schedule.subprocess, "run", launchctl)
    assert schedule.manage("status")["installed"] is False
    config = schedule.definition("07:17", ZoneInfo("UTC"), store.path, prefs, out)
    assert config["StartCalendarInterval"] == {"Hour": 7, "Minute": 17}
    assert config["ProgramArguments"][0] == sys.executable
    assert "run-daily" in config["ProgramArguments"] and config["EnvironmentVariables"]["CAREERPILOT_DB_PATH"] == str(store.path)
    result = schedule.manage("enable", config)
    assert plistlib.loads(Path(result["plist"]).read_bytes()) == config
    with pytest.raises(FileExistsError):
        schedule.manage("enable", config)
    assert schedule.manage("status")["loaded"]
    assert schedule.manage("disable")["status"] == "disabled"
    assert not Path(result["plist"]).exists() and not loaded
    with pytest.raises(ValueError, match="24-hour"):
        schedule.definition("25:61", ZoneInfo("UTC"), store.path, prefs, out)


@pytest.fixture
def mailbox(tmp_path):
    mailbox = {"host": "smtp.example.test", "username": "example-user", "password": "example-secret",
               "sender": "sender@example.test", "recipient": "recipient@example.test"}
    path = tmp_path / "mail.json"
    path.write_text(json.dumps(mailbox))
    path.chmod(0o600)
    return path


def test_email_retry_sends_frozen_snapshot_once(environment, mailbox, monkeypatch, capsys):
    store, prefs, out = environment
    zone = ZoneInfo("UTC")
    mock_source(monkeypatch, lambda _: httpx.Response(200, json={"jobs": []}))
    deliveries = []
    attempt = {"reject": True}

    class MailServer:
        def __init__(self, host, port, *, timeout, context):
            assert (host, port) == ("smtp.example.test", 465)
            assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED

        def login(self, username, password):
            assert (username, password) == ("example-user", "example-secret")
            if attempt["reject"]:
                raise smtplib.SMTPAuthenticationError(535, b"example-secret sender@example.test")

        def send_message(self, message, *, from_addr, to_addrs):
            assert from_addr == message["From"] and to_addrs == [str(message["To"])]
            deliveries.append(message)

        def close(self):
            pass

    monkeypatch.setattr(smtplib, "SMTP_SSL", MailServer)

    def invoke(args):
        monkeypatch.setattr(sys, "argv", ["careerpilot", *args])
        code = cli.main()
        output = capsys.readouterr()
        assert "example-secret" not in output.out + output.err
        assert "sender@example.test" not in output.out + output.err
        return code, json.loads(output.out)

    args = ["run-daily", "--preferences", str(prefs), "--output-dir", str(out)]
    code, files = invoke(args)
    assert code == 0 and "email" not in files
    args.extend(["--email-config", str(mailbox)])
    prefs.unlink()
    monkeypatch.setattr(httpx, "Client", lambda **kw: pytest.fail("discovery reran"))
    code, failed = invoke(args)
    assert code == 1 and failed["status"] == "already_delivered" and failed["email"]["status"] == "failed"
    attempt["reject"] = False
    assert invoke(args)[0] == 1 and deliveries == []

    json_path, md_path = map(Path, files["files"])
    expected_json, expected_md = json_path.read_bytes(), md_path.read_text()
    md_path.unlink()
    retry_args = ["retry-delivery", "--date", files["date"], "--timezone", files["timezone"], "--email-config", str(mailbox)]
    code, result = invoke(retry_args)
    assert code == 0 and result["email"]["status"] == "accepted" and not md_path.exists()
    message, = deliveries
    assert message.get_body().get_content() == expected_md
    attachment, = message.iter_attachments()
    assert attachment.get_content_type() == "application/json" and attachment.get_content() == expected_json
    assert str(message["Message-ID"]) == f"<{files['run_id']}@careerpilot.invalid>"
    assert invoke(retry_args)[1]["email"]["status"] == "already_accepted"
    assert invoke(args)[0] == 0 and len(deliveries) == 1
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT attempts,status FROM email_deliveries").fetchone() == (2, "accepted")
        assert db.execute("SELECT count(*) FROM discovery_runs").fetchone() == (1,)
        assert db.execute("SELECT delivery_attempts FROM scheduled_reports").fetchone() == (1,)
    config = schedule.definition("07:17", zone, store.path, prefs, out, mailbox)
    assert config["ProgramArguments"][-2:] == ["--email-config", str(mailbox.resolve())]
    assert "example-secret" not in str(config) and "sender@example.test" not in str(config)


def test_ambiguous_smtp_and_independent_file_failure(environment, mailbox, monkeypatch):
    store, prefs, out = environment
    mock_source(monkeypatch, lambda _: httpx.Response(200, json={"jobs": []}))
    out.touch()
    attempts = []

    class Disconnect:
        def login(self, *args):
            pass

        def send_message(self, message, **kwargs):
            attempts.append(message["Message-ID"])
            raise smtplib.SMTPServerDisconnected("provider response with recipient@example.test")

        def close(self):
            pass

    monkeypatch.setattr(smtplib, "SMTP_SSL", lambda *args, **kwargs: Disconnect())
    result = run_daily(store, prefs, ZoneInfo("UTC"), out, mailbox)
    assert result["email"]["status"] == "uncertain" and result["status"] == "file_delivery_failed"
    out.unlink()
    second = run_daily(store, prefs, ZoneInfo("UTC"), out, mailbox)
    assert second["email"]["status"] == "uncertain" and second["status"] == "delivered" and len(attempts) == 1
    # Simulate a process that exited after transmitting but before recording the outcome.
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE email_deliveries SET status='sending'")
    assert run_daily(store, prefs, ZoneInfo("UTC"), out, mailbox)["email"]["status"] == "uncertain"
    day = datetime.fromisoformat(result["date"]).date()
    retried = retry_delivery(store, day, ZoneInfo("UTC"), email_config=mailbox)
    assert retried["email"]["status"] == "uncertain" and attempts == [attempts[0]] * 2


def test_private_mailbox_validation(mailbox):
    mailbox.chmod(0o644)
    with pytest.raises(ValueError, match="owner-only"):
        load_mailbox(mailbox)
    mailbox.chmod(0o600)
    config = json.loads(mailbox.read_text())
    for address in ("a@example.test,b@example.test", "a@example.test\nBcc: second@example.test", "no-domain"):
        mailbox.write_text(json.dumps({**config, "recipient": address}))
        with pytest.raises(ValueError, match="one plain email address") as invalid:
            load_mailbox(mailbox)
        assert address not in str(invalid.value)
    mailbox.write_text('example-secret')
    with pytest.raises(ValueError, match="required fields") as invalid:
        load_mailbox(mailbox)
    assert "example-secret" not in str(invalid.value)
