import json

import pytest
from docx import Document

from backend.app.jobs import JobInput, JobStore
from backend.app.resume_profile import catalog


@pytest.fixture
def resume_inputs(tmp_path):
    master, evidence = tmp_path / "master.docx", tmp_path / "evidence.docx"
    for path, lines in ((master, ["Example Candidate", "Quality Engineer", "Example City",
                                  "Builds test suites.", "Example Labs — Engineer", "Validated APIs."]),
                        (evidence, ["Ran database migrations.", "Interview note: estimate still unconfirmed."])):
        doc = Document()
        for line in lines:
            doc.add_paragraph(line)
        doc.save(path)
    sources = catalog(master, evidence)["sources"]
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps(dict(sources=sources, name="master:1", headline="master:2", contact="master:3",
                                       summary="master:4", skills=[], education=[],
                                       roles=[{"position": "master:5", "bullets": ["master:6", "evidence:1"], "limit": 1}])))
    store = JobStore(tmp_path / "store.sqlite3")
    store.initialize()
    url = "https://example.test/jobs/synthetic"
    store.save(JobInput(title="Quality Engineer", company="Example Team", source_url=url))
    return store, profile, url, tmp_path / "resumes"
