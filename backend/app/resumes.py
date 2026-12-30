"""Versioned, source-backed resume preparation. All state stays in the local store."""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from pydantic import HttpUrl

from .jobs import JobStore
from .local_files import exclusive_run
from .resume_profile import catalog, digest, select_content
from .resume_render import render
from .resume_template import render_master, select_master


def open_resume_store(store: JobStore):
    store.initialize()
    db = sqlite3.connect(store.path)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS resume_versions (
        id TEXT PRIMARY KEY, request_key TEXT NOT NULL UNIQUE, created TEXT NOT NULL, approved TEXT,
        url TEXT NOT NULL, title TEXT NOT NULL, company TEXT NOT NULL,
        manifest TEXT NOT NULL, docx BLOB NOT NULL, pdf BLOB NOT NULL
    )""")
    return db


def _target(db, url):
    job = db.execute("SELECT title,company FROM jobs WHERE source_url=?", (url,)).fetchone()
    if job:
        return dict(job)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='discovery_observations'").fetchone():
        row = db.execute("""
            SELECT snapshot FROM discovery_observations WHERE json_extract(snapshot,'$.source_url')=?
            ORDER BY id DESC LIMIT 1
        """, (url,)).fetchone()
        if row:
            snapshot = json.loads(row[0])
            return {k: snapshot[k] for k in ("title", "company")}
    raise ValueError("Use a posting URL already saved or discovered by CareerPilot.")


def _version(db, version):
    row = db.execute("SELECT * FROM resume_versions WHERE id=?", (version,)).fetchone()
    if row is None:
        raise ValueError("Unknown resume version.")
    return row


def _files(row):
    return {"resume.docx": row["docx"], "resume.pdf": row["pdf"],
            "sources.json": (row["manifest"] + "\n").encode()}


def _check_files(folder, files):
    if any(not (folder / name).is_file() or (folder / name).read_bytes() != data for name, data in files.items()):
        raise ValueError("Export differs from the stored version. Export to a fresh directory to recover it.")


def _export(row, root):
    root.mkdir(parents=True, exist_ok=True)
    folder = root / row["id"]
    files = _files(row)
    if folder.exists():
        _check_files(folder, files)
    else:
        with TemporaryDirectory(dir=root) as tmp:
            staged = Path(tmp) / "version"
            staged.mkdir(mode=0o700)
            for name, data in files.items():
                (staged / name).write_bytes(data)
            staged.rename(folder)
    return {"version": row["id"], "status": "approved" if row["approved"] else "awaiting_approval",
            "source_url": row["url"], "directory": str(folder.resolve())}


def draft(store, profile, url, description, root, include=(), master_selection=None):
    url = str(HttpUrl(url))
    with exclusive_run(store.path), closing(open_resume_store(store)) as db:
        job = _target(db, url)
        text = description.read_text(encoding="utf-8") if description else ""
        if master_selection:
            if include:
                raise ValueError("Use either explicit master paragraphs or ranked bullet inclusions.")
            document, numbers, manifest = select_master(profile, master_selection)
            renderer = "master-layout-v1"
        else:
            blocks, manifest = select_content(profile, job["title"] + " " + text, include)
            renderer = "resume-v1"
        manifest.update({"posting": {**job, "source_url": url}, "description_sha256": digest(text.encode()),
                         "renderer": renderer})
        key = digest(json.dumps(manifest, sort_keys=True).encode())
        exists = db.execute("SELECT id FROM resume_versions WHERE request_key=?", (key,)).fetchone()
        if exists:
            version = exists[0]
        else:
            version = uuid4().hex
            docx, pdf = render_master(document, numbers) if master_selection else render(blocks)
            manifest.update({"version": version, "docx_sha256": digest(docx), "pdf_sha256": digest(pdf)})
            with db:
                db.execute("""INSERT INTO resume_versions
                    (id,request_key,created,url,title,company,manifest,docx,pdf) VALUES (?,?,?,?,?,?,?,?,?)""",
                           (version, key, datetime.now(UTC).isoformat(), url, job["title"], job["company"],
                            json.dumps(manifest, indent=2, ensure_ascii=False), docx, pdf))
        return _export(_version(db, version), root)


def export_or_approve(store, version, root, approve):
    with exclusive_run(store.path), closing(open_resume_store(store)) as db:
        row = _version(db, version)
        if approve:
            _check_files(root / row["id"], _files(row))
            with db:
                db.execute("UPDATE resume_versions SET approved=COALESCE(approved,?) WHERE id=?",
                           (datetime.now(UTC).isoformat(), version))
        return _export(_version(db, version), root)


def resume_activity(db, bounds):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='resume_versions'").fetchone():
        return None
    rows = db.execute("""SELECT id AS version,created,approved,url AS source_url,title,company
                         FROM resume_versions WHERE created<? ORDER BY created,id""", (bounds[1],))
    generated, latest = [], {}
    for row in rows:
        item = dict(row)
        approved = item.pop("approved")
        item["status"] = "approved" if approved and approved < bounds[1] else "awaiting_approval"
        if item["created"] >= bounds[0]:
            generated.append(item)
        latest[item["source_url"]] = item
    if not latest:
        return None
    return {"generated": generated,
            "awaiting_approval": [item for item in latest.values() if item["status"] == "awaiting_approval"]}


def configure(commands, private):
    parser = commands.add_parser("resume", help="Prepare and review versioned private resumes")
    actions = parser.add_subparsers(dest="action", required=True)
    index = actions.add_parser("sources", help="Print DOCX source fingerprints and numbered paragraphs")
    index.add_argument("--master", type=Path, required=True)
    index.add_argument("--evidence", type=Path, required=True)
    make = actions.add_parser("draft", help="Tailor source-backed passages to a known posting")
    make.add_argument("--profile", type=Path, default=private / "resume-profile.json")
    make.add_argument("--url", required=True)
    selection = make.add_mutually_exclusive_group()
    selection.add_argument("--include", action="append", default=[], help="Prioritize a curated experience reference (repeatable)")
    selection.add_argument("--master-selection", type=Path, help="JSON array of master paragraph numbers in source order")
    make.add_argument("--description-file", type=Path, help="Optional local job description for keyword matching")
    export = actions.add_parser("export", help="Retrieve an immutable artifact version")
    approve = actions.add_parser("approve", help="Approve the exact exported version you reviewed")
    for command in (export, approve):
        command.add_argument("version")
    for command in (make, export, approve):
        command.add_argument("--output-dir", type=Path, help="Export root (default: resumes beside the database)")


def execute(args, store):
    if args.action == "sources":
        return catalog(args.master, args.evidence)
    root = args.output_dir or store.path.parent / "resumes"
    if args.action == "draft":
        return draft(store, args.profile, args.url, args.description_file, root, tuple(args.include), args.master_selection)
    return export_or_approve(store, args.version, root, args.action == "approve")
