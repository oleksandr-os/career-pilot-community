"""Local, append-only tracking of manual applications and destination receipts."""

import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

from .local_files import exclusive_run
from .resume_profile import digest
from .resumes import open_resume_store


SCHEMA = """
CREATE TABLE IF NOT EXISTS application_events (
    seq INTEGER PRIMARY KEY,
    application_id TEXT NOT NULL,
    occurred TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'local_user',
    kind TEXT NOT NULL,
    resume_version TEXT NOT NULL REFERENCES resume_versions(id),
    attempt_id TEXT,
    note TEXT,
    due TEXT,
    receipt_reference TEXT,
    receipt_sha256 TEXT UNIQUE,
    receipt BLOB,
    CHECK(kind != 'confirm' OR (attempt_id IS NOT NULL AND length(receipt) > 0
          AND receipt IS NOT NULL AND receipt_reference IS NOT NULL AND receipt_sha256 IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS application_history ON application_events(application_id, seq);
CREATE TRIGGER IF NOT EXISTS preserve_application_event_update BEFORE UPDATE ON application_events
BEGIN SELECT RAISE(ABORT, 'Application history is append-only'); END;
CREATE TRIGGER IF NOT EXISTS preserve_application_event_delete BEFORE DELETE ON application_events
BEGIN SELECT RAISE(ABORT, 'Application history is append-only'); END;
"""
PENDING = {"awaiting_confirmation", "uncertain"}


def _events(db, *, application_id=None, before=None):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='application_events'").fetchone():
        return []
    query = """SELECT e.seq,e.application_id,e.occurred,e.actor,e.kind,e.resume_version,e.attempt_id,
                      e.note,e.due,e.receipt_reference,e.receipt_sha256,
                      r.url AS source_url,r.title,r.company,r.approved AS resume_approved_at
               FROM application_events e JOIN resume_versions r ON r.id=e.resume_version"""
    conditions, params = [], []
    if application_id is not None:
        conditions.append("e.application_id=?")
        params.append(application_id)
    if before is not None:
        conditions.append("e.occurred<?")
        params.append(before)
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    return [dict(row) for row in db.execute(query + " ORDER BY e.seq", params)]


def _project(events, before=None):
    first = events[0]
    app = {key: first[key] for key in ("application_id", "source_url", "title", "company")}
    app.update(input_needed=None, follow_up=None, attempts=[])
    for event in events:
        kind = event["kind"]
        if kind == "needs-input":
            app["input_needed"] = event["note"]
        elif kind == "resolve-input":
            app["input_needed"] = None
        elif kind == "follow-up":
            app["follow_up"] = {"due": event["due"], "note": event["note"]}
        elif kind == "clear-follow-up":
            app["follow_up"] = None
        elif kind == "attempt":
            app["attempts"].append({"attempt_id": event["attempt_id"], "resume_version": event["resume_version"],
                                    "started": event["occurred"], "status": "awaiting_confirmation"})
        elif kind in {"fail", "uncertain", "confirm"}:
            attempt = app["attempts"][-1]
            attempt.update(status={"fail": "failed", "uncertain": "uncertain", "confirm": "submitted"}[kind],
                           outcome_at=event["occurred"], reason=event["note"])
    last = events[-1]
    approved = last["resume_approved_at"]
    app["resume_version"] = last["resume_version"]
    app["resume_approved_at"] = approved if approved and (before is None or approved < before) else None
    latest = app["attempts"][-1]["status"] if app["attempts"] else None
    if latest in PENDING or latest == "submitted":
        app["status"] = latest
    elif app["input_needed"]:
        app["status"] = "awaiting_input"
    elif not app["resume_approved_at"]:
        app["status"] = "awaiting_resume_approval"
    else:
        app["status"] = "ready"
    return app


def _by_application(events):
    grouped = {}
    for event in events:
        grouped.setdefault(event["application_id"], []).append(event)
    return grouped


def inspect(store, application_id=None):
    events = []
    if store.path.exists():
        with closing(sqlite3.connect(store.path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            events = _events(db, application_id=application_id)
    if application_id is None:
        return [_project(group) for group in _by_application(events).values()]
    if not events:
        raise ValueError("Unknown application.")
    return {**_project(events), "events": events}


def _receipt(path, reference, reviewed):
    if not reviewed:
        raise ValueError("Verify that the destination confirmed receipt of this application and resume.")
    if not reference or not reference.strip() or path is None:
        raise ValueError("Provide the destination reference and its saved UTF-8 text receipt.")
    reference = reference.strip()
    if isinstance(path, bytes):
        raw = path
    else:
        with Path(path).open("rb") as file:
            raw = file.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("Use a text receipt of at most 2 MiB.")
    if not re.search(r"(?<!\w)" + re.escape(reference) + r"(?!\w)", raw.decode("utf-8")):
        raise ValueError("The destination reference is missing from the saved receipt.")
    return raw, digest(raw), reference


@contextmanager
def ledger_writer(store):
    """Serialize local writers, including the interval between sending and recording a receipt."""
    with exclusive_run(store.path), closing(open_resume_store(store)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA)
        yield db


def record(store, action, application_id=None, **fields):
    with ledger_writer(store) as db:
        return record_event(db, action, application_id, **fields)


def record_event(db, action, application_id=None, *, resume_version=None, attempt_id=None, note=None,
                 due: date | None = None, receipt=None, reference=None, verified=False, actor="local_user"):
    """Commit one event before returning. Caller holds the ledger writer lock."""
    if action in {"note", "needs-input", "follow-up", "fail", "uncertain"}:
        if not note or not note.strip():
            raise ValueError("Provide a nonempty reason or next action.")
        note = note.strip()
    if action == "follow-up" and not due:
        raise ValueError("Provide a follow-up date.")
    with db:
        db.execute("BEGIN IMMEDIATE")
        raw = receipt_hash = receipt_ref = None
        if action in {"create", "use-resume"}:
            resume = db.execute("SELECT url FROM resume_versions WHERE id=?", (resume_version,)).fetchone()
            if not resume:
                raise ValueError("Unknown resume version.")
        if action == "create":
            existing = db.execute("""SELECT e.application_id FROM application_events e
                JOIN resume_versions r ON r.id=e.resume_version WHERE e.kind='create' AND r.url=?""",
                                  (resume["url"],)).fetchone()
            if existing:
                events = _events(db, application_id=existing[0])
                if events[-1]["resume_version"] == resume_version:
                    return _project(events)
                raise ValueError(f"Posting already tracked as {existing[0]}. Use use-resume to change the draft.")
            application_id = uuid4().hex
        else:
            events = _events(db, application_id=application_id)
            if not events or not application_id:
                raise ValueError("Unknown application.")
            app = _project(events)
            status = app["status"]
            if action == "use-resume":
                if resume["url"] != app["source_url"]:
                    raise ValueError("Resume version belongs to another posting.")
            else:
                if action == "attempt" and resume_version != app["resume_version"]:
                    raise ValueError("Identify the exact resume version attached to this application.")
                resume_version = app["resume_version"]
            if action in {"use-resume", "needs-input", "resolve-input", "attempt"}:
                if status in PENDING or status == "submitted":
                    raise ValueError("An existing attempt prevents this change. Check its history.")
                if action == "resolve-input" and not app["input_needed"]:
                    raise ValueError("No input request is open.")
                if action == "attempt":
                    if status != "ready":
                        raise ValueError("Resolve requested input and approve the attached resume before an attempt.")
                    attempt_id = uuid4().hex
            elif action in {"confirm", "fail", "uncertain"}:
                if not app["attempts"] or attempt_id != app["attempts"][-1]["attempt_id"]:
                    raise ValueError("The outcome must identify the active attempt.")
                if action == "confirm":
                    raw, receipt_hash, receipt_ref = _receipt(receipt, reference, verified)
                    if status == "submitted" and any(e["receipt_sha256"] == receipt_hash
                                                      and e["receipt_reference"] == receipt_ref for e in events):
                        return app
                if status not in PENDING:
                    raise ValueError("This attempt already has a final outcome.")
                if action == "fail" and not verified:
                    raise ValueError("Verify non-submission before closing the attempt as failed.")
                if receipt_hash and db.execute("""SELECT 1 FROM application_events e
                        JOIN resume_versions r ON r.id=e.resume_version
                        WHERE e.receipt_sha256=? OR (e.receipt_reference=? AND r.company=? COLLATE NOCASE)""",
                                               (receipt_hash, receipt_ref, app["company"])).fetchone():
                    raise ValueError("This receipt already confirms another attempt.")
            elif action not in {"note", "follow-up", "clear-follow-up"}:
                raise ValueError("Unknown application action.")
        db.execute("""INSERT INTO application_events
            (application_id,occurred,kind,resume_version,attempt_id,note,due,receipt_reference,receipt_sha256,receipt,actor)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                   (application_id, datetime.now(UTC).isoformat(), action, resume_version, attempt_id, note,
                    due.isoformat() if due else None, receipt_ref, receipt_hash, raw, actor))
        return _project(_events(db, application_id=application_id))


def application_activity(db, bounds, day):
    events = _events(db, before=bounds[1])
    if not events:
        return None
    apps = [_project(group, bounds[1]) for group in _by_application(events).values()]
    failed, submitted, actions = [], [], []
    for app in apps:
        identity = {key: app[key] for key in ("application_id", "source_url", "title")}
        for attempt in app["attempts"]:
            if attempt.get("outcome_at", "") >= bounds[0]:
                if attempt["status"] == "failed":
                    failed.append({**identity, **attempt})
                elif attempt["status"] == "submitted":
                    submitted.append({**identity, **attempt})
        follow_up = app["follow_up"]
        if follow_up and follow_up["due"] <= day.isoformat():
            actions.append({**identity, "action": follow_up["note"], "due": follow_up["due"]})
        if app["status"] in PENDING:
            actions.append({**identity, "action": "Check the destination for confirmation before retrying."})
        elif app["input_needed"]:
            actions.append({**identity, "action": app["input_needed"]})
        elif not app["resume_approved_at"]:
            actions.append({**identity, "action": f"Review resume version {app['resume_version']}."})
        elif app["status"] == "ready" and app["attempts"]:
            actions.append({**identity, "action": "Review the failed attempt before starting another."})
    return {"tracked": apps, "submitted": submitted, "failed": failed, "recommendations": actions}
