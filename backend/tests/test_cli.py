import json
import os
import subprocess
import sys

import pytest

from backend.app.jobs import JobInput, JobStore


POSTING = {
    "title": "Quality [Lead]",
    "company": "Example Labs",
    "source_url": "https://example.test/jobs/1",
}


@pytest.fixture
def cli(tmp_path):
    def run(*args):
        return subprocess.run(
            [sys.executable, "-m", "backend.app.cli", *args],
            env={**os.environ, "CAREERPILOT_DB_PATH": str(tmp_path / "jobs.sqlite3")},
            capture_output=True, text=True, timeout=10,
        )
    return run


def test_import_list_and_retry_across_processes(cli, tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite3")
    store.initialize()
    existing = store.save(JobInput(**POSTING))
    second = {**POSTING, "source_url": "https://example.test/jobs/2"}
    batch = tmp_path / "jobs.json"
    batch.write_text(json.dumps([{**POSTING, "title": "Another title"}, second, second]))

    imported = cli("import", batch)
    assert imported.returncode == 0, imported.stderr
    report = json.loads(imported.stdout)
    assert report["total_discovered"] == 3
    assert report["duplicates_removed"] == 2
    assert report["jobs_saved"] == 1
    assert [row["source_url"] for row in report["saved_jobs"]] == [second["source_url"]]

    listed = cli("list")
    assert listed.returncode == 0, listed.stderr
    assert json.loads(listed.stdout) == [*report["saved_jobs"], existing.model_dump(mode="json")]
    rerun = cli("import", batch, "--format", "markdown")
    assert rerun.returncode == 0, rerun.stderr
    assert "Duplicates removed: 3" in rerun.stdout
    assert "Jobs saved: 0" in rerun.stdout

    markdown = cli("list", "--format", "markdown")
    assert markdown.returncode == 0, markdown.stderr
    assert r"[Quality \[Lead\]](<https://example.test/jobs/2>)" in markdown.stdout
    assert json.loads(cli("list").stdout) == json.loads(listed.stdout)


@pytest.mark.parametrize("content", [
    "[",
    json.dumps(POSTING),
    json.dumps([POSTING, {**POSTING, "source_url": "https://user:synthetic-pass@example.test/"}]),
])
def test_import_rejects_entire_invalid_batch(cli, tmp_path, content):
    batch = tmp_path / "invalid.json"
    batch.write_text(content)
    result = cli("import", batch)
    assert result.returncode != 0
    assert not result.stdout
    assert "Invalid import" in result.stderr
    assert "synthetic-pass" not in result.stderr
    assert json.loads(cli("list").stdout) == []
