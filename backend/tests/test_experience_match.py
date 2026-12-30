import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from backend.app import cli
from backend.app.experience_match import load_experience, experience_fit
from backend.app.workflow import retry_delivery, run_daily
from backend.app.jobs import JobStore


def test_daily_fit_changes_with_either_private_input_and_freezes_the_result(tmp_path, monkeypatch):
    prefs = tmp_path / "preferences.json"
    prefs.write_text(json.dumps({"roles": ["Analyst"], "remote_regions": ["Canada"], "hybrid_locations": [],
                                "annual_usd_min": 80000, "annual_usd_max": 100000,
                                "preferred_employment": ["Full Time"], "public_feeds": []}))
    master = tmp_path / "master-resume.txt"
    bank = tmp_path / "experience-bank.txt"
    master.write_text("Used SQL for the private Northstar project.")
    bank.write_text("Built dashboards for a private weekly review.")
    seen = []

    def feed(request):
        seen.append(str(request.url))
        assert not request.content and "private" not in str(request.url)
        jobs = [{"id": i, "jobTitle": "Analyst", "companyName": "Example", "jobGeo": region,
                 "url": f"https://jobicy.com/jobs/synthetic-{i}", "jobDescription": desc}
                for i, desc, region in [
                    (1, "Required: Rust", "Canada"),
                    (2, "<h2>Required qualifications</h2><ul><li>SQL</li><li>Dashboards</li></ul>", "Canada"),
                    (3, "", "Canada"), (4, "Required: SQL", "USA")]]
        return httpx.Response(200, json={"jobs": jobs})

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(feed), **kw))
    store = JobStore(tmp_path / "jobs.sqlite3")
    zone = ZoneInfo("UTC")
    result = run_daily(store, prefs, zone, tmp_path / "reports")
    saved, md = map(Path, result["files"])
    frozen = saved.read_bytes()
    report = json.loads(frozen)
    assert report["relevant_jobs_identified"] == 3
    best, unknown, gap, ineligible = report["assessments"]
    assert best["experience_fit"]["verdict"] == "APPLY"
    assert [r["ref"] for r in best["experience_fit"]["requirements"]] == ["master:1", "evidence:1"]
    assert unknown["experience_fit"]["status"] == "needs_description"
    assert gap["experience_fit"]["verdict"] == "SKIP"
    assert not ineligible["relevant"] and "experience_fit" not in ineligible
    assert "evidence:1" in md.read_text() and b"Northstar" not in frozen and "Northstar" not in md.read_text()

    posting = tmp_path / "job.txt"
    posting.write_text("Required: SQL\nRequired: Dashboards")
    monkeypatch.setattr(sys, "argv", ["careerpilot", "fit-screen", "--description-file", str(posting),
                                      "--matching-dir", str(tmp_path)])
    assert cli.main() == 0
    for path in (master, bank):
        original = path.read_text()
        path.write_text("Verified invoices.")
        changed = experience_fit(posting.read_text(), load_experience(tmp_path))
        assert changed["verdict"] == "SKIP"
        path.write_text(original)
    master.unlink()
    assert run_daily(store, prefs, zone, tmp_path / "reports")["status"] == "already_delivered"
    retry_delivery(store, datetime.now(zone).date(), zone)
    assert saved.read_bytes() == frozen and len(seen) == 1
    with pytest.raises(ValueError, match="both"):
        load_experience(tmp_path)


def test_curated_matching_checks_both_fingerprints_and_excludes_unreviewed_bank_rows(resume_inputs):
    _, profile, _, _ = resume_inputs
    profile.rename(profile.parent / "resume-profile.json")
    experience = load_experience(profile.parent)
    result = experience_fit("Required: Validated APIs\nRequired: Database migrations", experience)
    assert [item["ref"] for item in result["requirements"]] == ["master:6", "evidence:1"]
    assert experience_fit("Required: Interview note", experience)["verdict"] == "SKIP"
    from docx import Document
    master = profile.parent / "master.docx"
    doc = Document(master)
    doc.add_paragraph("Changed.")
    doc.save(master)
    with pytest.raises(ValueError, match="Changed master"):
        load_experience(profile.parent)


def test_hosted_verification_only_resolves_recorded_jobs_and_reuses_frozen_fits(tmp_path):
    from scripts.verify_report_matching import verify

    (tmp_path / "master-resume.txt").write_text("Used SQL.")
    (tmp_path / "experience-bank.txt").write_text("Designed dashboards.")
    url = "https://jobicy.com/jobs/synthetic-13"
    job = {"source_url": url, "source": "Jobicy", "external_id": 13, "title": "Analyst", "relevant": True}
    report = {"date": "2026-01-03", "assessments": [job]}
    calls = []

    def lookup(request):
        calls.append(request.url)
        assert dict(request.url.params) == {"jobId": "13"}
        return httpx.Response(200, json={"jobs": [{"id": 13, "url": url,
                              "jobDescription": "Required: SQL\nRequired: dashboards"}]})

    with httpx.Client(transport=httpx.MockTransport(lookup)) as client:
        result = verify(report, tmp_path, client)
        assert result["cited_sources"] == ["evidence", "master"]
        assert result["jobs"][0]["basis"] == "current posting"
        job["experience_fit"] = result["jobs"][0]["fit"]
        assert verify(report, tmp_path, client)["jobs"][0]["basis"] == "frozen report"
    assert len(calls) == 1
