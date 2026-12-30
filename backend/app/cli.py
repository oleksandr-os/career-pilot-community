"""Headless CareerPilot workflows. Run with python -m backend.app.cli."""

import argparse
import json
import sqlite3
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from pydantic import TypeAdapter, ValidationError

from .board_catalog import catalog
from .config import PRIVATE_DIR, database_path
from .daily import daily_report, discover
from .setup_local import configured_zone, initialize_search
from .fit_screen import screen
from .experience_match import load_experience, screen_with_documents
from .email_delivery import load_mailbox
from .interview import prepare_brief
from .discovery import Preferences, SourceError
from . import application_cli, lever, resumes, schedule
from .local_files import WorkflowBusy, exclusive_run, write_reports
from .workflow import retry_delivery, run_daily
from .jobs import Job, JobInput, JobStore, import_jobs
from .reporting import markdown_daily, markdown_screen, markdown_import, markdown_interview, markdown_jobs


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Set up private preferences and experience documents")
    commands.add_parser("boards", help="List board access, cadence and manual import guidance as JSON")
    ingest = commands.add_parser("import", help="Import a local JSON array of job postings")
    ingest.add_argument("file", type=Path)
    listing = commands.add_parser("list", help="List all saved jobs, newest first")
    search = commands.add_parser("discover", help="Read Jobicy and configured employer boards, then score postings locally")
    search.add_argument("--preferences", type=Path, default=PRIVATE_DIR / "preferences.json")
    daily = commands.add_parser("report", help="Report on discovery runs for one calendar day")
    daily.add_argument("--date", type=date.fromisoformat, help="Calendar date (default: today in the selected zone)")
    daily.add_argument("--timezone", help="Override configured reporting time zone")
    delivery = daily.add_mutually_exclusive_group()
    delivery.add_argument("--output-dir", type=Path, help="Write both daily reports from the same snapshot")
    for command in (ingest, listing, delivery):
        command.add_argument("--format", choices=["json", "markdown"], default="json")
    run = commands.add_parser("run-daily", help="Discover once for today, freeze the report and deliver it")
    run.add_argument("--expected-date", type=date.fromisoformat, help="Stop if the reporting date has changed since scheduling")
    retry = commands.add_parser("retry-delivery", help="Redeliver a recorded scheduled report without discovery")
    retry.add_argument("--date", required=True, type=date.fromisoformat)
    timer = commands.add_parser("schedule", help="Manage the opt-in macOS daily LaunchAgent")
    actions = timer.add_subparsers(dest="action", required=True)
    enable = actions.add_parser("enable", help="Install and load the daily user agent")
    enable.add_argument("--at", default="07:17", help="Mac local wall time (default: 07:17)")
    actions.add_parser("disable", help="Unload and remove the daily user agent")
    actions.add_parser("status", help="Show whether the user agent is installed and loaded")
    for command in (run, enable):
        command.add_argument("--preferences", type=Path, default=PRIVATE_DIR / "preferences.json")
    for command in (run, retry, enable):
        command.add_argument("--timezone", help="Override configured reporting time zone")
    for command in (run, enable):
        command.add_argument("--output-dir", type=Path, default=PRIVATE_DIR / "reports")
    retry_channel = retry.add_mutually_exclusive_group()
    for command in (run, enable, retry_channel):
        command.add_argument("--email-config", type=Path, help="Opt in to SMTP with an owner-only mailbox JSON file")
    retry_channel.add_argument("--output-dir", type=Path, help="Override the saved delivery root")
    resumes.configure(commands, PRIVATE_DIR)
    application_cli.configure(commands)
    submit = commands.add_parser("submit", help="Preview or authorize one platform submission")
    submit.add_argument("platform", choices=["lever"])
    submit.add_argument("application_id", metavar="APP")
    submit.add_argument("--resume", required=True, metavar="VERSION")
    submit.add_argument("--applicant-file", type=Path, required=True, help="Local JSON applicant fields")
    mode = submit.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Preview locally (default)")
    mode.add_argument("--approve", metavar="PREVIEW_DIGEST", help="Authorize one live submission of the reviewed preview")
    fit = commands.add_parser("fit-screen", help="Compare a posting with verified accomplishments before drafting")
    fit.add_argument("--description-file", type=Path, required=True, help="Local UTF-8 posting text")
    fit_inputs = fit.add_mutually_exclusive_group()
    fit_inputs.add_argument("--profile", type=Path, default=PRIVATE_DIR / "resume-profile.json")
    fit_inputs.add_argument("--matching-dir", type=Path, help="Use the same two private sources as discovery")
    fit.add_argument("--meets", type=int, action="append", default=[], metavar="LINE",
                     help="Confirm a hard constraint in the current posting (repeatable)")
    fit.add_argument("--blocked", type=int, action="append", default=[], metavar="LINE",
                     help="Record a confirmed conflict with a hard constraint (repeatable)")
    fit.add_argument("--format", choices=["markdown", "json"], default="markdown")
    prep = commands.add_parser("interview-prep", help="Prepare a private, source-backed interview brief")
    prep.add_argument("application_id", metavar="APP")
    prep.add_argument("--attempt", help="Use the resume attached to this historical attempt")
    prep.add_argument("--description-file", type=Path, required=True, help="Local UTF-8 posting text")
    prep.add_argument("--profile", type=Path, default=PRIVATE_DIR / "resume-profile.json")
    prep.add_argument("--format", choices=["markdown", "json"], default="markdown")
    args = parser.parse_args()

    store = JobStore(database_path())
    exit_code = 0
    try:
        if args.command == "init":
            output = json.dumps(initialize_search(PRIVATE_DIR), indent=2)
        elif args.command == "boards":
            output = json.dumps(catalog(), indent=2)
        elif args.command == "submit":
            result = lever.submit(store, args.application_id, args.resume, args.applicant_file, args.approve)
            output = json.dumps(result, indent=2)
            exit_code = int(result["status"] not in {"dry_run", "submitted"})
        elif args.command == "fit-screen":
            if args.matching_dir:
                report = screen_with_documents(args.description_file, args.matching_dir, args.meets, args.blocked)
            else:
                report = screen(args.description_file, args.profile, args.meets, args.blocked)
            output = markdown_screen(report) if args.format == "markdown" else json.dumps(report, indent=2, ensure_ascii=False)
        elif args.command == "interview-prep":
            brief = prepare_brief(store, args.application_id, args.description_file, args.profile, args.attempt)
            output = markdown_interview(brief) if args.format == "markdown" else json.dumps(brief, indent=2, ensure_ascii=False)
        elif args.command == "application":
            output = json.dumps(application_cli.execute(args, store), indent=2, ensure_ascii=False)
        elif args.command == "resume":
            output = json.dumps(resumes.execute(args, store), indent=2, ensure_ascii=False)
        elif args.command == "schedule":
            config = None
            if args.action == "enable":
                zone = ZoneInfo(args.timezone) if args.timezone else configured_zone(args.preferences.parent)
                config = schedule.definition(args.at, zone, store.path,
                                             args.preferences, args.output_dir, args.email_config)
                Preferences.model_validate_json(args.preferences.read_bytes())
                if args.email_config is not None:
                    load_mailbox(args.email_config)
            output = json.dumps(schedule.manage(args.action, config))
        elif args.command in {"run-daily", "retry-delivery"}:
            zone = ZoneInfo(args.timezone) if args.timezone else configured_zone(
                args.preferences.parent if args.command == "run-daily" else PRIVATE_DIR)
            if args.command == "run-daily":
                result = run_daily(store, args.preferences, zone, args.output_dir, args.email_config,
                                   expected_date=args.expected_date)
                exit_code = int(result["discovery_status"] != "completed" or result["status"] == "file_delivery_failed")
            else:
                result = retry_delivery(store, args.date, zone, args.output_dir, args.email_config)
            if "email" in result and result["email"]["status"] not in {"accepted", "already_accepted"}:
                exit_code = 1
            output = json.dumps(result)
        elif args.command == "discover":
            prefs = Preferences.model_validate_json(args.preferences.read_bytes())
            with httpx.Client(headers={"User-Agent": "CareerPilot/0.3", "Accept": "application/json"}) as client:
                output = json.dumps(discover(store, prefs, client, load_experience(args.preferences.parent)), indent=2)
        elif args.command == "report":
            zone = ZoneInfo(args.timezone) if args.timezone else configured_zone(PRIVATE_DIR)
            day = args.date or datetime.now(zone).date()
            if args.output_dir:
                with exclusive_run(store.path):
                    result = daily_report(store, day, zone)
                    files = write_reports(args.output_dir, result["date"], json.dumps(result, indent=2) + "\n",
                                          markdown_daily(result) + "\n")
                output = json.dumps({"files": files})
            else:
                result = daily_report(store, day, zone)
                output = markdown_daily(result) if args.format == "markdown" else json.dumps(result, indent=2)
        elif args.command == "import":
            postings = TypeAdapter(list[JobInput]).validate_json(args.file.read_bytes())
            store.initialize()
            report = import_jobs(store, postings)
            output = report.model_dump_json(indent=2) if args.format == "json" else markdown_import(report)
        else:
            store.initialize()
            jobs = store.list_jobs()
            if args.format == "json":
                output = TypeAdapter(list[Job]).dump_json(jobs, indent=2).decode()
            else:
                output = markdown_jobs(jobs)
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        location = ".".join(str(part) for part in error["loc"]) or "document"
        subject = args.command if args.command in ("import", "resume", "interview-prep", "submit", "fit-screen") else "preferences"
        print(f"Invalid {subject} at {location}: {error['msg']}", file=sys.stderr)
        return 1
    except WorkflowBusy as exc:
        print(json.dumps({"status": "busy", "message": str(exc)}), file=sys.stderr)
        return 75
    except (EOFError, OSError, sqlite3.Error, ZoneInfoNotFoundError, SourceError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"Workflow failed: {exc}", file=sys.stderr)
        return 1

    print(output)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
