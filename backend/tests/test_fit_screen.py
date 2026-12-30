import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from docx import Document

from backend.app.fit_screen import requirements, screen
from backend.app.reporting import markdown_screen
from backend.app.resume_profile import digest


def test_pre_draft_cli_cites_only_curated_evidence(resume_inputs, tmp_path):
    _, profile, _, _ = resume_inputs
    posting = tmp_path / "posting.txt"
    posting.write_text("""Required qualifications:
- Database migrations
Preferred: SQL
Responsibilities:
- Review [plans](https://example.test)
Hard constraints:
- US work authorization
""")
    command = [sys.executable, "-m", "backend.app.cli", "fit-screen", "--profile", str(profile),
               "--description-file", str(posting)]
    missing_db = tmp_path / "unused.sqlite3"
    env = {**os.environ, "CAREERPILOT_DB_PATH": str(missing_db)}

    def run(*args):
        return subprocess.check_output([*command, *args], text=True, env=env)

    result = json.loads(run("--format", "json"))
    assert result["verdict"] == "APPLY-AND-SEE"
    assert result["hard_constraints"] == [{"line": 7, "text": "US work authorization", "kind": "hard", "status": "unknown"}]
    match, preferred, soft = result["fit"]
    assert (match["line"], match["coverage_percent"], match["status"]) == (2, 100, "supported")
    assert match["evidence"] == {"ref": "evidence:1", "text": "Ran database migrations."}
    assert (preferred["kind"], preferred["status"], preferred["unmatched_terms"]) == ("preferred", "absent", ["sql"])
    assert soft["kind"] == "soft" and soft["evidence"] is None
    assert result["description_sha256"] == digest(posting.read_bytes())
    assert result["evidence_sha256"] == json.loads(profile.read_text())["sources"]["evidence"]["sha256"]
    rendered = run()
    assert rendered == markdown_screen(result) + "\n" and r"\[plans\]" in rendered
    assert "Interview note" not in rendered and "Example Candidate" not in rendered
    assert json.loads(run("--format", "json", "--meets", "7"))["verdict"] == "APPLY"
    assert json.loads(run("--format", "json", "--blocked", "7"))["verdict"] == "SKIP"
    assert not missing_db.exists()


@pytest.mark.parametrize(("text", "decision", "status"), [
    ("Required: Rust", "SKIP", "absent"),
    ("Required: Database migrations and Kubernetes", "APPLY-AND-SEE", "partial"),
    ("Required: 5 years of database migrations", "APPLY-AND-SEE", "partial"),
    ("Preferred qualifications:\nDatabase migrations", "APPLY-AND-SEE", "supported"),
    ("Required: Validated APIs", "SKIP", "absent"),  # master-only claim is outside the bank
    ("Required: Interview note", "SKIP", "absent"),  # uncurated bank paragraph
])
def test_verdict_uses_required_evidence_only(resume_inputs, tmp_path, text, decision, status):
    profile = resume_inputs[1]
    posting = tmp_path / "job.txt"
    posting.write_text(text)
    result = screen(posting, profile)
    assert result["verdict"] == decision and result["fit"][0]["status"] == status


def test_posting_lines_and_uncategorized_input(resume_inputs, tmp_path):
    assert requirements("## Must-haves\n* Database\n  migrations\n**Nice to have:** C#\n- C++\nBenefits:\nPTO") == [
        {"line": 2, "text": "Database migrations", "kind": "required"},
        {"line": 4, "text": "C#", "kind": "preferred"},
        {"line": 5, "text": "C++", "kind": "required"},
    ]
    profile = resume_inputs[1]
    posting = tmp_path / "posting"
    posting.write_text("Unknown clause\nRequired: Database migrations")
    result = screen(posting, profile)
    assert result["verdict"] == "APPLY-AND-SEE" and result["unclassified"][0]["line"] == 1
    posting.write_text("Required qualifications:\n")
    with pytest.raises(ValueError, match="description"):
        screen(posting, profile)


def test_constraint_overrides_are_scoped_and_sources_verified(resume_inputs, tmp_path):
    profile = resume_inputs[1]
    posting = tmp_path / "posting.txt"
    posting.write_text("Location: remote in US\nRequired: Database migrations")
    for meets, blocked in (([1], [1]), ([2], []), ([], [0])):
        with pytest.raises(ValueError, match="constraint"):
            screen(posting, profile, meets, blocked)
    data = json.loads(profile.read_text())
    data["excerpts"] = {"evidence:1": "database migrations"}
    profile.write_text(json.dumps(data))
    assert screen(posting, profile)["fit"][0]["evidence"]["text"] == "database migrations"
    evidence = Path(data["sources"]["evidence"]["file"])
    doc = Document(evidence)
    doc.add_paragraph("Unreviewed new achievement")
    doc.save(evidence)
    with pytest.raises(ValueError, match="Evidence bank changed"):
        screen(posting, profile)


def test_either_skill_and_quantifiers(resume_inputs, tmp_path):
    profile = resume_inputs[1]
    posting = tmp_path / "posting.txt"
    posting.write_text("Required:\n- Kubernetes or databases\n- 3 database migrations")
    either, quantity = screen(posting, profile)["fit"]
    assert either["status"] == "supported" and either["matched_terms"] == ["database"]
    assert quantity["status"] == "partial" and "quantity" in quantity["reason"]


def test_mixed_priorities_need_clarification_and_eligibility_survives_boilerplate():
    rows = requirements("Required: SQL is required; Rust is preferred.\nBenefits:\nFree lunch\nMust reside in the US")
    assert [(r["line"], r["kind"]) for r in rows] == [(1, "unclassified"), (4, "hard")]
