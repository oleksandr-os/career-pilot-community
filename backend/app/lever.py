"""One-shot submissions to an employer-authorized global Lever Postings API site."""

import json
import os
import re
import sqlite3
from contextlib import closing
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .applications import inspect, ledger_writer, record_event
from .resume_profile import digest


HOST = "api.lever.co"
MAX_RECEIPT = 2 * 1024 * 1024
POSTING_PATH = re.compile(
    r"/([a-zA-Z0-9_-]+)/([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})(?:/apply)?/?"
)


class Applicant(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1)
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    phone: str | None = None
    org: str | None = None
    comments: str | None = None


def _prepare(store, application_id, version, fields):
    app = inspect(store, application_id)
    if app["resume_version"] != version:
        raise ValueError("Specify the exact resume version attached to this application.")
    posting = urlsplit(app["source_url"])
    match = POSTING_PATH.fullmatch(posting.path)
    if posting.scheme != "https" or posting.netloc != "jobs.lever.co" or not match:
        raise ValueError("This adapter requires a canonical HTTPS posting on jobs.lever.co.")
    site, posting_id = match.groups()
    with closing(sqlite3.connect(store.path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT manifest,pdf FROM resume_versions WHERE id=? AND url=?",
                         (version, app["source_url"])).fetchone()
    if not row:
        raise ValueError("Resume unavailable for this posting.")
    manifest, pdf = json.loads(row[0]), row[1]
    if (manifest["version"] != version or manifest["posting"]["source_url"] != app["source_url"]
            or digest(pdf) != manifest["pdf_sha256"]):
        raise ValueError("Stored resume failed its version or integrity check.")
    plan = {
        "platform": "lever", "application_id": application_id, "resume_version": version,
        "site": site, "destination": f"https://{HOST}/v0/postings/{site}/{posting_id}",
        "source_url": app["source_url"], "resume_pdf_sha256": manifest["pdf_sha256"],
        "applicant_sha256": digest(json.dumps(fields, sort_keys=True).encode()),
        "fields_to_send": sorted(fields), "application_status": app["status"],
        "resume_approved_at": app["resume_approved_at"], "last_event": app["events"][-1]["seq"],
    }
    plan["approval"] = digest(json.dumps(plan, sort_keys=True).encode())
    return plan, pdf


def _post(destination, key, fields, pdf):
    # Use httpx's multipart encoder. HTTPSConnection sends once and does not log
    # a request URL (Lever requires the credential in the query string).
    request = httpx.Request("POST", destination, data=fields, files={"resume": ("resume.pdf", pdf, "application/pdf")})
    path = urlsplit(destination).path + "?" + urlencode({"key": key})
    with closing(HTTPSConnection(HOST, timeout=20)) as connection:
        connection.request("POST", path, body=request.read(), headers=dict(request.headers))
        response = connection.getresponse()
        return response.status, response.getheader("Content-Type", ""), response.read(MAX_RECEIPT + 1)


def _outcome(status, media_type, raw):
    """Verify Lever's response to this specific POST; ambiguous outcomes need reconciliation."""
    if status == 429:
        return "fail", "Lever rate-limited the request. Use the original hosted form after reviewing the attempt."
    if len(raw) <= MAX_RECEIPT and media_type.split(";")[0].strip().lower() == "application/json":
        try:
            body = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
        except (ValueError, RecursionError):
            body = None
        if isinstance(body, dict):
            reference = body.get("applicationId")
            if (status == 200 and body.get("ok") is True and not body.get("error")
                    and isinstance(reference, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", reference)):
                return "confirm", reference
            if (status in {400, 401, 403, 404, 422} and body.get("ok") is False
                    and isinstance(body.get("error"), str) and body["error"].strip() and not reference):
                return "fail", f"Lever rejected the request (HTTP {status}). Review the posting and authorized configuration."
    return "uncertain", f"Unverified Lever response (HTTP {status}). Reconcile at the destination before retrying."


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Ambiguous fields in receipt.")
    return fields


def submit(store, application_id: str, version: str, applicant_file: Path, approval: str | None = None):
    fields = Applicant.model_validate_json(applicant_file.read_bytes()).model_dump(exclude_none=True)
    if approval is None:
        plan, _ = _prepare(store, application_id, version, fields)
        return {"status": "dry_run", **plan}

    with ledger_writer(store) as db:
        plan, pdf = _prepare(store, application_id, version, fields)
        if plan["application_status"] != "ready":
            raise ValueError("Resolve outstanding input or attempts and approve this resume before submitting.")
        if approval != plan["approval"]:
            raise ValueError("Approval does not match the current preview. Review a new dry run.")
        key = os.environ.get("CAREERPILOT_LEVER_API_KEY", "").strip()
        if not key or os.environ.get("CAREERPILOT_LEVER_SITE") != plan["site"]:
            raise ValueError("Configure the employer-authorized Lever site and its Postings API key.")
        app = record_event(db, "attempt", application_id, resume_version=version,
                           note=f"Authorized Lever POST to {plan['destination']}; preview {approval}; "
                                f"applicant {plan['applicant_sha256']}; PDF {plan['resume_pdf_sha256']}.")
        attempt = app["attempts"][-1]["attempt_id"]
        try:
            status, media_type, raw = _post(plan["destination"], key, fields, pdf)
            action, detail = _outcome(status, media_type, raw)
        except (OSError, HTTPException):
            action, detail = "uncertain", "No verified Lever response. Check the destination before retrying."
        if action == "confirm":
            try:
                record_event(db, "confirm", application_id, attempt_id=attempt, receipt=raw, reference=detail,
                             verified=True, actor="lever_adapter")
            except ValueError:
                action, detail = "uncertain", "Receipt could not be associated uniquely. Reconcile at the destination."
        if action != "confirm":
            record_event(db, action, application_id, attempt_id=attempt, note=detail,
                         verified=action == "fail", actor="lever_adapter")
        result = {"application_id": application_id, "resume_version": version, "attempt_id": attempt,
                  "source_url": plan["source_url"],
                  "status": {"confirm": "submitted", "fail": "failed", "uncertain": "uncertain"}[action]}
        result["receipt_reference" if action == "confirm" else "reason"] = detail
        return result
