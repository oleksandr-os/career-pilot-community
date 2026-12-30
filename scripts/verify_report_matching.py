"""Verify matching on known daily-report jobs without touching discovery state."""

import argparse
import json
from pathlib import Path
from time import sleep

import httpx

from backend.app.discovery import ENDPOINT
from backend.app.experience_match import description_text, experience_fit, load_experience


def verify(report, directory, client):
    experience = load_experience(directory)
    if experience is None:
        raise ValueError("Configure both matching sources before verification.")
    _, fingerprints = experience
    eligible = [item for item in report["assessments"] if item["relevant"]]
    matches = []
    cited = set()

    def record(item, fit, origin):
        matches.append({"posting": item["source_url"], "title": item["title"], "basis": origin, "fit": fit})
        for row in fit.get("requirements", []):
            if row["ref"]:
                cited.add(row["ref"].split(":")[0])

    for item in eligible:
        fit = item.get("experience_fit", {})
        if fit.get("status") == "screened" and fit["sources"] == fingerprints:
            record(item, fit, "frozen report")

    # Older frozen reports did not preserve descriptions. Resolve only individual
    # IDs already in the report, through the same public source, with no API key.
    if not matches:
        for item in [row for row in eligible if row["source"] == "Jobicy"][:8]:
            if matches:
                sleep(1)
            response = client.get(ENDPOINT, params={"jobId": item["external_id"]})
            if response.status_code in (404, 410):
                record(item, {"status": "unavailable"}, "current posting")
                continue
            response.raise_for_status()
            jobs = response.json()["jobs"]
            if len(jobs) != 1 or jobs[0]["id"] != item["external_id"] or jobs[0]["url"] != item["source_url"]:
                raise ValueError("Jobicy lookup did not match the frozen posting identity.")
            record(item, experience_fit(description_text(jobs[0].get("jobDescription")), experience), "current posting")
            if cited == {"master", "evidence"}:
                break
    return {"date": report["date"], "sources": fingerprints, "cited_sources": sorted(cited), "jobs": matches}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("matching_dir", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with httpx.Client(headers={"User-Agent": "CareerPilot/0.3"}, timeout=20) as client:
        result = verify(json.loads(args.report.read_text()), args.matching_dir, client)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
