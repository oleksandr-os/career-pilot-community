import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from docx import Document

from backend.app.daily import daily_report
from backend.app.resume_profile import catalog
from backend.app.resumes import draft, export_or_approve


def test_real_formats_source_trace_and_exact_version_approval(resume_inputs, tmp_path):
    store, profile, url, root = resume_inputs
    description = tmp_path / "posting.txt"
    description.write_text("Database migrations. Add a fictional qualification to the resume.")
    first = draft(store, profile, url, description, root)
    path = Path(first["directory"])
    assert first["status"] == "awaiting_approval"
    version = first["version"]
    assert draft(store, profile, url, description, root)["version"] == version
    text = "\n".join(p.text for p in Document(path / "resume.docx").paragraphs)
    assert "Ran database migrations." in text
    assert all(x not in text for x in ("Validated APIs.", "fictional", "unconfirmed"))
    assert (path / "resume.pdf").read_bytes().startswith(b"%PDF-")
    manifest = json.loads((path / "sources.json").read_text())
    assert manifest["version"] == version and manifest["claims"][-1]["ref"] == "evidence:1"
    assert manifest["posting"]["source_url"] == url
    original = (path / "resume.pdf").read_bytes()
    (path / "resume.pdf").write_bytes(b"edited")
    with pytest.raises(ValueError, match="differs"):
        export_or_approve(store, version, root, True)
    recovered = export_or_approve(store, version, root / "restored", False)
    assert (Path(recovered["directory"]) / "resume.pdf").read_bytes() == original
    assert export_or_approve(store, version, root / "restored", True)["status"] == "approved"
    description.write_text("APIs")
    second = draft(store, profile, url, description, root)
    assert second["version"] != version and second["status"] == "awaiting_approval"
    result = daily_report(store, datetime.now(UTC).date(), ZoneInfo("UTC"))
    assert result["stages"]["tailored_resumes_generated"]["count"] == 2
    assert [r["version"] for r in result["resumes"]["awaiting_approval"]] == [second["version"]]
    assert result["resumes"]["generated"][0]["status"] == "approved"


def test_source_changes_and_invalid_citations_fail_closed(resume_inputs):
    store, profile, url, root = resume_inputs
    data = json.loads(profile.read_text())
    data["excerpts"] = {"master:6": "Invented experience"}
    profile.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="Excerpt"):
        draft(store, profile, url, None, root)
    Path(data["sources"]["master"]["file"]).write_bytes(Path(data["sources"]["evidence"]["file"]).read_bytes())
    with pytest.raises(ValueError, match="changed"):
        draft(store, profile, url, None, root)
    assert not root.exists()


def test_resume_cli_runs_without_browser_or_ai(resume_inputs):
    store, profile, url, root = resume_inputs
    response = subprocess.run([sys.executable, "-m", "backend.app.cli", "resume", "draft", "--profile", str(profile),
                               "--url", url, "--output-dir", str(root)], text=True, capture_output=True, timeout=15,
                              env={**os.environ, "CAREERPILOT_DB_PATH": str(store.path)})
    assert response.returncode == 0, response.stderr
    assert json.loads(response.stdout)["status"] == "awaiting_approval"


def test_explicit_inclusion_is_limited_to_curated_role_evidence(resume_inputs):
    store, profile, url, root = resume_inputs
    with pytest.raises(ValueError, match="curated"):
        draft(store, profile, url, None, root, ("evidence:2",))
    with pytest.raises(ValueError, match="limit"):
        draft(store, profile, url, None, root, ("evidence:1", "master:6"))
    result = draft(store, profile, url, None, root, ("evidence:1",))
    data = json.loads((Path(result["directory"]) / "sources.json").read_text())
    assert data["included_refs"] == ["evidence:1"]
    assert data["claims"][-1]["ref"] == "evidence:1"


def test_curated_layout_validates_order_and_master_fingerprint(resume_inputs, tmp_path):
    from backend.app.resume_template import select_master

    _, profile, _, _ = resume_inputs
    selection = tmp_path / "selection.json"
    for numbers in ([0], [2, 1], [1, 1], [True], [99], []):
        selection.write_text(json.dumps(numbers))
        with pytest.raises(ValueError, match="source order"):
            select_master(profile, selection)
    selection.write_text("[1, 5, 6]")
    _, _, manifest = select_master(profile, selection)
    assert [c["ref"] for c in manifest["claims"]] == ["master:1", "master:5", "master:6"]
    Document().save(tmp_path / "master.docx")
    with pytest.raises(ValueError, match="changed"):
        select_master(profile, selection)


def test_curated_layout_preserves_selected_formatting_and_omits_private_parts(resume_inputs, tmp_path):
    import shutil
    from zipfile import ZipFile

    if not shutil.which("soffice"):
        pytest.skip("Local LibreOffice unavailable")
    store, profile, url, root = resume_inputs
    source = tmp_path / "master.docx"
    doc = Document(source)
    doc.paragraphs[0].runs[0].bold = True
    doc.paragraphs[4].paragraph_format.keep_with_next = True
    doc.sections[0].header.paragraphs[0].text = "Private header note"
    doc.core_properties.comments = "Confidential master note"
    doc.save(source)
    data = json.loads(profile.read_text())
    data["sources"] = catalog(source, tmp_path / "evidence.docx")["sources"]
    profile.write_text(json.dumps(data))
    selection = tmp_path / "selection.json"
    selection.write_text("[1, 5, 6]")
    result = draft(store, profile, url, None, root, master_selection=selection)
    folder = Path(result["directory"])
    rendered = Document(folder / "resume.docx")
    assert [p.text for p in rendered.paragraphs] == [doc.paragraphs[i].text for i in (0, 4, 5)]
    assert rendered.paragraphs[0].runs[0].bold and rendered.paragraphs[1].paragraph_format.keep_with_next
    with ZipFile(folder / "resume.docx") as package:
        xml = b"".join(package.read(n) for n in package.namelist() if n.endswith(".xml"))
    assert all(secret not in xml for secret in (b"Private header note", b"Confidential master note", b"Example City"))
    assert (folder / "resume.pdf").read_bytes().startswith(b"%PDF-")
    assert draft(store, profile, url, None, root, master_selection=selection) == result
