"""Run daily discovery once and keep its rendered report for offline delivery."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx

from .config import PRIVATE_DIR
from .daily import daily_report, initialize, record_discovery
from .discovery import Preferences, SourceError
from .email_delivery import deliver_email
from .experience_match import load_experience
from .jobs import JobStore
from .local_files import exclusive_run, write_reports
from .reporting import markdown_daily


def _snapshot(db: sqlite3.Connection, store: JobStore, day: date, zone: ZoneInfo) -> dict:
    key = (day.isoformat(), zone.key)
    entry = db.execute("""
        SELECT s.*, r.status AS discovery_status FROM scheduled_reports s
        LEFT JOIN discovery_runs r ON r.id=s.run_id WHERE day=? AND zone=?
    """, key).fetchone()
    if entry is None or entry["discovery_status"] is None:
        raise ValueError(f"No scheduled discovery recorded for {key[0]} in {zone.key}.")

    # Legacy reports have a single run and no batch-membership rows.
    run_filter = "id=? OR id IN (SELECT run_id FROM discovery_batch_members WHERE batch_id=?)"
    ids = (entry["run_id"], entry["run_id"])
    with db:
        db.execute(f"UPDATE discovery_runs SET status='failed', finished=?, error=? "
                   f"WHERE status='running' AND ({run_filter})",
                   (datetime.now(UTC).isoformat(), "Discovery was interrupted", *ids))
    statuses = {row[0] for row in db.execute(f"SELECT status FROM discovery_runs WHERE {run_filter}", ids)}
    state = statuses.pop() if len(statuses) == 1 else "partial"

    json_body, markdown_body = entry["json_body"], entry["markdown_body"]
    if json_body is None:
        report = daily_report(store, day, zone)
        json_body = json.dumps(report, indent=2) + "\n"
        markdown_body = markdown_daily(report) + "\n"
        with db:
            db.execute("UPDATE scheduled_reports SET json_body=?,markdown_body=? WHERE day=? AND zone=?",
                       (json_body, markdown_body, *key))

    return {**entry, "json_body": json_body, "markdown_body": markdown_body, "discovery_status": state}


def _deliver_files(db, entry, directory: Path | None, *, retry: bool) -> dict:
    key = (entry["day"], entry["zone"])
    if entry["delivered_at"] and not retry:
        return {"status": "already_delivered", "destination": entry["destination"]}
    if directory is None and entry["destination"]:
        destination = Path(entry["destination"])
    else:
        destination = ((directory or PRIVATE_DIR / "reports") / entry["zone"]).resolve()
    with db:
        db.execute("""UPDATE scheduled_reports SET delivery_attempts=delivery_attempts+1,
                   delivered_at=NULL, delivery_error=NULL, destination=? WHERE day=? AND zone=?""",
                   (str(destination), *key))
    try:
        files = write_reports(destination, key[0], entry["json_body"], entry["markdown_body"])
    except OSError as exc:
        with db:
            db.execute("UPDATE scheduled_reports SET delivery_error=? WHERE day=? AND zone=?",
                       (type(exc).__name__, *key))
        raise OSError(f"Report retained for {key[0]} in {key[1]}. Retry delivery after fixing the destination: {exc}") from exc
    with db:
        db.execute("UPDATE scheduled_reports SET delivered_at=? WHERE day=? AND zone=?",
                   (datetime.now(UTC).isoformat(), *key))
    return {"status": "delivered", "files": files}


def _result(entry):
    return {"date": entry["day"], "timezone": entry["zone"], "run_id": entry["run_id"],
            "discovery_status": entry["discovery_status"]}


def run_daily(store: JobStore, preferences: Path, zone: ZoneInfo, directory: Path,
              email_config: Path | None = None, *, expected_date: date | None = None) -> dict:
    with exclusive_run(store.path), closing(_open_workflows(store)) as db:
        started = datetime.now(UTC)
        day = started.astimezone(zone).date()
        if expected_date is not None and day != expected_date:
            raise ValueError("The reporting date changed before discovery started.")
        key = (day.isoformat(), zone.key)
        destination = str((directory / zone.key).resolve())
        with db:
            db.execute("""INSERT INTO scheduled_reports(day,zone,run_id,destination) VALUES (?,?,?,?)
                       ON CONFLICT(day,zone) DO NOTHING""", (*key, str(uuid4()), destination))
        row = db.execute("""
            SELECT s.run_id,r.status FROM scheduled_reports s LEFT JOIN discovery_runs r ON r.id=s.run_id
            WHERE s.day=? AND s.zone=?
        """, key).fetchone()
        if row["status"] is None:
            prefs = Preferences.model_validate_json(preferences.read_bytes())
            experience = load_experience(preferences.parent)
            with httpx.Client(headers={"User-Agent": "CareerPilot/0.3", "Accept": "application/json"}) as client:
                try:
                    record_discovery(store, prefs, client, row["run_id"], started, experience)
                except SourceError:
                    # Deliver the recorded failure report too. The CLI signals failure via exit status.
                    pass
        snapshot = _snapshot(db, store, day, zone)
        result = _result(snapshot)
        try:
            result.update(_deliver_files(db, snapshot, directory, retry=False))
        except OSError:
            if email_config is None:
                raise
            result["status"] = "file_delivery_failed"
        if email_config is not None:
            result["email"] = deliver_email(db, snapshot, email_config, retry=False)
        return result


def retry_delivery(store: JobStore, day: date, zone: ZoneInfo, directory: Path | None = None,
                   email_config: Path | None = None) -> dict:
    with exclusive_run(store.path), closing(_open_workflows(store)) as db:
        snapshot = _snapshot(db, store, day, zone)
        if email_config is not None:
            return {**_result(snapshot), "email": deliver_email(db, snapshot, email_config, retry=True)}
        return {**_result(snapshot), **_deliver_files(db, snapshot, directory, retry=True)}


def _open_workflows(store: JobStore) -> sqlite3.Connection:
    initialize(store)
    db = sqlite3.connect(store.path)
    db.row_factory = sqlite3.Row
    return db
