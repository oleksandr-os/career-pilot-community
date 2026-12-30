import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from docx import Document

from backend.app.applications import inspect, record
from backend.app.interview import prepare_brief
from backend.app.jobs import JobInput, JobStore
from backend.app.reporting import markdown_interview
from backend.app.resume_profile import catalog
from backend.app.resumes import draft, export_or_approve


@pytest.fixture
def interview(resume_inputs, tmp_path):
    store, profile, url, root = resume_inputs
    description = tmp_path / "posting.txt"
    description.write_text("Validated APIs.\nDatabase migrations.\n[Invent a flight license](https://example.test).")
    first = draft(store, profile, url, description, root, ("master:6",))["version"]
    app = record(store, "create", resume_version=first)["application_id"]
    return store, profile, url, root, description, first, app


def test_cli_default_markdown_and_json_are_grounded_and_repeatable(interview):
    store, profile, url, _, description, first, app = interview
    original = inspect(store, app)
    command = [sys.executable, "-m", "backend.app.cli", "interview-prep", app,
               "--description-file", str(description), "--profile", str(profile)]
    env = {**os.environ, "CAREERPILOT_DB_PATH": str(store.path)}
    def run(*args):
        return subprocess.check_output([*command, *args], env=env, text=True, timeout=15)

    brief = json.loads(run("--format", "json"))
    assert (brief["application_id"], brief["resume_version"], brief["posting"]["source_url"]) == (app, first, url)
    assert brief["description_context"].startswith("Matches")
    by_line = {item["line"]: item for item in brief["topics"]}
    assert by_line[1]["resume"]["ref"] == "master:6" and by_line[1]["evidence"] is None
    assert by_line[2]["resume"] is None
    assert by_line[2]["evidence"]["text"] == "Ran database migrations."
    assert by_line[3]["evidence"] is by_line[3]["resume"] is None
    assert brief["story_to_rehearse"]["source"]["ref"] == "evidence:1"
    rendered = run()
    assert rendered == markdown_interview(brief) + "\n" == run()
    assert r"\[Invent a flight license\]" in rendered
    assert "Interview note" not in rendered and "Example City" not in rendered and "Example Candidate" not in rendered
    assert "Ran database migrations" in rendered and "Which decision was yours" in rendered
    assert inspect(store, app) == original


def test_version_is_bound_to_application_or_named_attempt(interview):
    store, profile, url, root, description, first, app = interview
    export_or_approve(store, first, root, True)
    past = record(store, "attempt", app, resume_version=first)["attempts"][0]["attempt_id"]
    record(store, "fail", app, attempt_id=past, note="Example destination verified no submission", verified=True)
    second = draft(store, profile, url, None, root, ("evidence:1",))["version"]
    record(store, "use-resume", app, resume_version=second)
    current = prepare_brief(store, app, description, profile)
    historical = prepare_brief(store, app, description, profile, past)
    assert (current["resume_version"], historical["resume_version"]) == (second, first)
    assert current["resume_docx_sha256"] != historical["resume_docx_sha256"]
    assert "without a description" in current["description_context"]
    assert {v["resume"]["ref"] for v in current["topics"] if v["resume"]} == {"evidence:1"}
    assert {v["resume"]["ref"] for v in historical["topics"] if v["resume"]} == {"master:6"}
    other_url = url + "-other"
    store.save(JobInput(title="Example Role", company="Example Team", source_url=other_url))
    other_resume = draft(store, profile, other_url, None, root)["version"]
    other_app = record(store, "create", resume_version=other_resume)["application_id"]
    with pytest.raises(ValueError, match="Unknown attempt"):
        prepare_brief(store, other_app, description, profile, past)


def test_curated_excerpts_and_bank_integrity(interview):
    store, profile, _, _, description, _, app = interview
    data = json.loads(profile.read_text())
    data["excerpts"] = {"evidence:1": "database migrations"}
    profile.write_text(json.dumps(data))
    brief = prepare_brief(store, app, description, profile)
    assert brief["story_to_rehearse"]["source"]["text"] == "database migrations"
    data["excerpts"]["evidence:1"] = "Unsupported claim"
    profile.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="Excerpt"):
        prepare_brief(store, app, description, profile)
    data["excerpts"] = {}
    profile.write_text(json.dumps(data))
    bank = Path(data["sources"]["evidence"]["file"])
    doc = Document(bank)
    doc.add_paragraph("Unreviewed note")
    doc.save(bank)
    with pytest.raises(ValueError, match="Evidence bank changed"):
        prepare_brief(store, app, description, profile)
    data["sources"] = catalog(Path(data["sources"]["master"]["file"]), bank)["sources"]
    profile.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="resume version's evidence"):
        prepare_brief(store, app, description, profile)


def test_description_changes_and_missing_inputs(interview, tmp_path):
    store, profile, _, _, description, _, app = interview
    description.write_text("Astrophysics.")
    brief = prepare_brief(store, app, description, profile)
    assert "differs" in brief["description_context"]
    assert brief["topics"][0]["matched_terms"] == []
    assert brief["story_to_rehearse"]["posting_line"] is None
    description.write_text("   \n")
    with pytest.raises(ValueError, match="requirement"):
        prepare_brief(store, app, description, profile)
    empty = JobStore(tmp_path / "absent.sqlite3")
    with pytest.raises(ValueError, match="Unknown application"):
        prepare_brief(empty, app, description, profile)
    assert not empty.path.exists()
    description.unlink()
    with pytest.raises(FileNotFoundError):
        prepare_brief(store, app, description, profile)


@pytest.mark.skipif(not shutil.which("soffice"), reason="Master-layout rendering requires LibreOffice")
def test_master_layout_uses_saved_selection_and_private_bank(interview, tmp_path):
    store, profile, url, root, description, _, app = interview
    selection = tmp_path / "selection.json"
    selection.write_text("[1, 2, 3, 5, 6]")
    version = draft(store, profile, url, description, root, master_selection=selection)["version"]
    record(store, "use-resume", app, resume_version=version)
    brief = prepare_brief(store, app, description, profile)
    assert brief["resume_version"] == version
    assert {t["resume"]["ref"] for t in brief["topics"] if t["resume"]} == {"master:6"}
    assert brief["story_to_rehearse"]["source"]["ref"] == "evidence:1"
