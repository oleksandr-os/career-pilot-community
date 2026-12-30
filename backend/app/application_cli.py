"""Argument parsing for the local application ledger."""

from datetime import date
from pathlib import Path

from .applications import inspect, record


def configure(commands):
    command = commands.add_parser("application", help="Track manual applications and follow-ups")
    actions = command.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="List tracked postings, resume versions and outstanding work")
    create = actions.add_parser("create", help="Start tracking the posting associated with a resume")
    create.add_argument("--resume", dest="resume_version", required=True)
    descriptions = {
        "history": "Show the ordered audit history",
        "note": "Log a recruiter response or other progress in the application history",
        "use-resume": "Attach a different draft for the same posting",
        "needs-input": "Record an outstanding question",
        "resolve-input": "Close the outstanding question",
        "attempt": "Record the start of a manual attempt with an approved resume",
        "uncertain": "Record an ambiguous outcome that needs reconciliation",
        "fail": "Record verified non-submission and the reason",
        "confirm": "Record an operator-verified destination receipt",
        "follow-up": "Set or replace a dated reminder",
        "clear-follow-up": "Close the current reminder",
    }
    for name, help_text in descriptions.items():
        action = actions.add_parser(name, help=help_text)
        action.add_argument("application_id", metavar="APP")
        if name in {"use-resume", "attempt"}:
            action.add_argument("--resume", dest="resume_version", required=True)
        if name in {"note", "needs-input", "follow-up", "uncertain", "fail"}:
            action.add_argument("--note", required=True)
        if name in {"uncertain", "confirm", "fail"}:
            action.add_argument("--attempt", dest="attempt_id", required=True)
        if name == "follow-up":
            action.add_argument("--on", dest="due", type=date.fromisoformat, required=True)
        if name == "fail":
            action.add_argument("--verified-not-submitted", dest="verified", action="store_true", required=True)
        if name == "confirm":
            action.add_argument("--receipt", type=Path, required=True, help="Saved UTF-8 destination receipt")
            action.add_argument("--reference", required=True, help="Exact application reference in the receipt")
            action.add_argument("--verified", action="store_true", required=True,
                                help="I checked the receipt, posting and resume for this attempt")


def execute(args, store):
    fields = vars(args).copy()
    fields.pop("command")
    action = fields.pop("action")
    if action in {"list", "history"}:
        return inspect(store, fields.get("application_id"))
    return record(store, action, **fields)
