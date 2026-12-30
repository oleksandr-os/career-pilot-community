"""Persist discovery evidence and build read-only reports for local calendar days."""

import hashlib
import json
import sqlite3
from contextlib import closing
from functools import partial
from time import monotonic, sleep
from urllib.parse import urlsplit
from datetime import UTC, date, datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx

from .boards import endpoint, fetch_board
from .applications import application_activity
from .discovery import RULE_VERSION, jobicy_url, Preferences, SourceError, assess, fetch_jobicy, words
from .feeds import ENDPOINTS, fetch_feed
from .experience_match import experience_fit
from .jobs import JobStore
from .local_files import exclusive_run
from .resumes import resume_activity

REPORT_STAGES = (
    "tailored_resumes_generated", "successfully_submitted_applications",
    "applications_awaiting_user_input", "applications_awaiting_resume_approval",
    "failed_application_attempts", "resume_versions_by_application",
)


def initialize(store: JobStore):
    store.initialize()
    with closing(sqlite3.connect(store.path)) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS discovery_runs (
                id TEXT PRIMARY KEY, started TEXT NOT NULL, finished TEXT, status TEXT NOT NULL,
                source TEXT NOT NULL, endpoint TEXT NOT NULL, rule_version TEXT NOT NULL,
                preferences_digest TEXT NOT NULL, error TEXT
            );
            CREATE TABLE IF NOT EXISTS discovery_batch_members (
                batch_id TEXT NOT NULL, run_id TEXT PRIMARY KEY REFERENCES discovery_runs(id)
            );
            CREATE INDEX IF NOT EXISTS members_by_batch ON discovery_batch_members(batch_id);
            CREATE INDEX IF NOT EXISTS discovery_started ON discovery_runs(started);
            CREATE TABLE IF NOT EXISTS discovered_listings (
                id INTEGER PRIMARY KEY, external_id INTEGER UNIQUE, board_key TEXT UNIQUE, url TEXT NOT NULL UNIQUE
            );
            CREATE TABLE IF NOT EXISTS discovery_observations (
                id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES discovery_runs(id),
                listing_id INTEGER NOT NULL REFERENCES discovered_listings(id),
                duplicate INTEGER NOT NULL, snapshot TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS observations_by_run ON discovery_observations(run_id);
            CREATE TABLE IF NOT EXISTS scheduled_reports (
                day TEXT NOT NULL, zone TEXT NOT NULL, run_id TEXT NOT NULL UNIQUE,
                json_body TEXT, markdown_body TEXT, delivery_attempts INTEGER NOT NULL DEFAULT 0,
                delivered_at TEXT, delivery_error TEXT, destination TEXT,
                PRIMARY KEY(day,zone)
            );
            CREATE TABLE IF NOT EXISTS email_deliveries (
                run_id TEXT PRIMARY KEY REFERENCES scheduled_reports(run_id),
                status TEXT NOT NULL, attempts INTEGER NOT NULL, updated_at TEXT NOT NULL
            );
        """)
        # Preserve old Jobicy keys and observation references when upgrading a checkpoint.
        columns = {row[1]: row[2] for row in db.execute("PRAGMA table_info(discovered_listings)")}
        if "board_key" not in columns:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE listings_upgrade (id INTEGER PRIMARY KEY,
                        external_id INTEGER UNIQUE, board_key TEXT UNIQUE, url TEXT NOT NULL UNIQUE)""")
            db.execute("INSERT INTO listings_upgrade(id, external_id, url) SELECT id, external_id, url FROM discovered_listings")
            db.execute("DROP TABLE discovered_listings")
            db.execute("ALTER TABLE listings_upgrade RENAME TO discovered_listings")


def discover(store: JobStore, prefs: Preferences, client: httpx.Client, experience=None) -> dict:
    with exclusive_run(store.path):
        initialize(store)
        return record_discovery(store, prefs, client, str(uuid4()), datetime.now(UTC), experience)


def record_discovery(store: JobStore, prefs: Preferences, client: httpx.Client,
                     run_id: str, started: datetime, experience=None) -> dict:
    """Run under the per-database workflow lock after schema initialization."""
    digest = hashlib.sha256(prefs.model_dump_json().encode()).hexdigest()
    with closing(sqlite3.connect(store.path, timeout=15)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        sources = [(run_id, "Jobicy", str(jobicy_url(prefs.jobicy_industry)), partial(fetch_jobicy, client, prefs.jobicy_industry))]
        for name in [*prefs.public_feeds, *(["Haystack"] if prefs.haystack_queries else [])]:
            if name in {"Freehire", "TestDevJobs"}:
                cutoff = (started - timedelta(days=7)).isoformat()
                recent = db.execute("""SELECT 1 FROM discovery_runs
                                    WHERE source=? AND started>? AND status='completed' LIMIT 1""",
                                    (name, cutoff)).fetchone()
                if recent:
                    continue
            sources.append((str(uuid4()), name, ENDPOINTS[name], partial(fetch_feed, name, client, prefs.haystack_queries)))
        sources.extend((str(uuid4()), f"{board.provider}/{board.slug}", endpoint(board), partial(fetch_board, board, client))
                       for board in prefs.boards)
        with db:
            for source_id, source, url, _ in sources:
                db.execute("""
                    INSERT INTO discovery_runs (id, started, status, source, endpoint, rule_version, preferences_digest)
                    VALUES (?, ?, 'running', ?, ?, ?, ?)
                """, (source_id, started.isoformat(), source, url, RULE_VERSION, digest))
                db.execute("INSERT INTO discovery_batch_members VALUES (?, ?)", (run_id, source_id))
        results = []
        errors = []
        blocked_hosts = set()
        last_request = {}
        for source_id, source, url, fetch in sources:
            host = urlsplit(url).hostname
            try:
                if host in blocked_hosts:
                    raise SourceError("Skipped after access or rate limit on this host")
                if host in last_request:
                    sleep(max(0, 1 - (monotonic() - last_request[host])))
                postings = fetch()
                if source != "Jobicy":
                    postings = [p for p in postings if any(words(r) and words(r) <= words(p.title) for r in prefs.roles)]
                results.append(_record_postings(db, source_id, source, postings, prefs, experience))
            except (SourceError, httpx.HTTPError, sqlite3.Error) as exc:
                if isinstance(exc, SourceError) and exc.status_code in {403, 406, 429}:
                    blocked_hosts.add(host)
                error = str(exc) if isinstance(exc, SourceError) else type(exc).__name__
                with db:
                    db.execute("UPDATE discovery_runs SET finished=?,status='failed',error=? WHERE id=?",
                               (datetime.now(UTC).isoformat(), error, source_id))
                errors.append(f"{source_id}: {error}")
            finally:
                last_request[host] = monotonic()
        if errors:
            raise SourceError("Discovery failed for " + "; ".join(errors))
    return {"run_id": run_id, "source": ", ".join(source for _, source, _, _ in sources),
            "total_discovered": sum(total for total, _ in results),
            "duplicates_removed": sum(duplicates for _, duplicates in results), "status": "completed"}


def _record_postings(db, run_id, source, postings, prefs, experience):
    duplicates = 0
    with db:
        db.execute("BEGIN IMMEDIATE")
        for posting in postings:
            url = str(posting.source_url)
            jobicy_id = posting.external_id if source == "Jobicy" else None
            board_key = None if source == "Jobicy" else f"{source}:{posting.external_id}"
            row = db.execute("SELECT id FROM discovered_listings WHERE external_id=? OR board_key=? OR url=? ORDER BY id LIMIT 1",
                             (jobicy_id, board_key, url)).fetchone()
            if row:
                listing_id, duplicate = row[0], True
            else:
                listing_id = db.execute("INSERT INTO discovered_listings(external_id,board_key,url) VALUES (?,?,?)",
                                        (jobicy_id, board_key, url)).lastrowid
                duplicate = db.execute("SELECT 1 FROM jobs WHERE source_url=?", (url,)).fetchone() is not None
            duplicates += int(duplicate)
            if source in {"Haystack", "Freehire", "TestDevJobs"}:
                assessment = {"score": None, "relevant": False, "reasons": ["Employer identity requires review."],
                              "follow_up": "Confirm the employer and obtain the first-party posting before scoring."}
            else:
                assessment = assess(posting, prefs)
            if assessment["relevant"]:
                fit = experience_fit(posting.description, experience)
                assessment["experience_fit"] = fit
                if fit["status"] == "needs_description":
                    assessment["follow_up"] += " Obtain the full description for evidence screening."
                elif fit["status"] == "screened":
                    assessment["follow_up"] = f"{fit['verdict']}. " + assessment["follow_up"]
            snapshot = {"source": source, **posting.model_dump(mode="json"), **assessment}
            db.execute("""
                INSERT INTO discovery_observations(run_id,listing_id,duplicate,snapshot) VALUES (?,?,?,?)
            """, (run_id, listing_id, duplicate, json.dumps(snapshot)))
        db.execute("UPDATE discovery_runs SET finished=?,status='completed' WHERE id=?",
                   (datetime.now(UTC).isoformat(), run_id))
    return len(postings), duplicates


def daily_report(store: JobStore, day: date, zone: ZoneInfo) -> dict:
    start = datetime.combine(day, time.min, tzinfo=zone)
    end = start + timedelta(days=1)
    bounds = (start.astimezone(UTC).isoformat(), end.astimezone(UTC).isoformat())
    activity = None
    applications = None
    runs = []
    matches = {}
    total = duplicates = 0
    if store.path.exists():
        uri = store.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            activity = resume_activity(db, bounds)
            applications = application_activity(db, bounds, day)
            has_runs = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='discovery_runs'").fetchone()
            if has_runs:
                runs = [dict(row) for row in db.execute("""
                    SELECT r.*, CASE WHEN r.status='completed' THEN COUNT(o.id) END AS total_discovered,
                           CASE WHEN r.status='completed' THEN COALESCE(SUM(o.duplicate),0) END AS duplicates_removed
                    FROM discovery_runs r LEFT JOIN discovery_observations o ON o.run_id=r.id
                    WHERE r.started>=? AND r.started<? GROUP BY r.id ORDER BY r.started,r.id
                """, bounds)]
                observations = db.execute("""
                    SELECT o.* FROM discovery_observations o JOIN discovery_runs r ON r.id=o.run_id
                    WHERE r.started>=? AND r.started<? AND r.status='completed' ORDER BY r.started,r.id,o.id
                """, bounds)
                for row in observations:
                    total += 1
                    duplicates += row["duplicate"]
                    matches[row["listing_id"]] = {**json.loads(row["snapshot"]), "run_id": row["run_id"]}
    completed = sum(run["status"] == "completed" for run in runs)
    if not runs:
        status = "not_run"
    elif completed == len(runs):
        status = "completed"
    elif completed:
        status = "partial"
    elif any(run["status"] == "running" for run in runs):
        status = "incomplete"
    else:
        status = "failed"
    priorities = {"APPLY": 0, "APPLY-AND-SEE": 1, "SKIP": 3}
    ranked = sorted(matches.values(), key=lambda item: (
        -item["relevant"], priorities.get(item.get("experience_fit", {}).get("verdict"), 2),
        -(item["score"] or 0), item["source_url"]))
    actions = [{"source_url": item["source_url"], "title": item["title"], "action": item["follow_up"]}
               for item in ranked if item["follow_up"]]
    if status in {"failed", "partial", "incomplete"}:
        actions.append({"source_url": None, "action": "Review run provenance for failed or incomplete discovery attempts."})
    elif status == "not_run":
        actions.append({"source_url": None, "action": "Run discovery to assess postings."})
    stages = {stage: {"status": "not_run"} for stage in REPORT_STAGES}
    if activity is not None:
        stages["tailored_resumes_generated"] = {"status": "measured", "count": len(activity["generated"])}
    if applications is not None:
        tracked = applications["tracked"]
        counts = {
            "successfully_submitted_applications": len(applications["submitted"]),
            "failed_application_attempts": len(applications["failed"]),
            "applications_awaiting_user_input": sum(bool(app["input_needed"]) for app in tracked),
            "applications_awaiting_resume_approval": sum(app["resume_approved_at"] is None for app in tracked),
            "resume_versions_by_application": len(tracked),
        }
        stages.update({stage: {"status": "measured", "count": count} for stage, count in counts.items()})
        actions.extend(applications["recommendations"])
    return {
        "applications": applications,
        "resumes": activity,
        "date": day.isoformat(), "timezone": zone.key, "window_start": start.isoformat(),
        "window_end": end.isoformat(), "source": ", ".join(sorted({r["source"] for r in runs})) or "Jobicy", "status": status, "runs": runs,
        "total_discovered": total if completed else None,
        "duplicates_removed": duplicates if completed else None,
        "relevant_jobs_identified": sum(item["relevant"] for item in ranked) if completed else None,
        "assessments": ranked,
        "follow_up_recommendations": actions,
        "stages": stages,
    }
