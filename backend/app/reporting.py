"""Render local workflow results. Callers choose the output destination."""

import re
from string import punctuation
from urllib.parse import quote

from .jobs import ImportReport, Job


def _markdown_text(value: str) -> str:
    # Treat posting text as literal inline Markdown, even when it contains markup.
    return re.sub(f"([{re.escape(punctuation)}])", r"\\\1", " ".join(value.split()))


def markdown_jobs(jobs: list[Job], heading: str = "Saved jobs") -> str:
    lines = [f"## {heading}", ""]
    for job in jobs:
        title = _markdown_text(job.title)
        company = _markdown_text(job.company)
        url = quote(str(job.source_url), safe=":/?#[]@!$&'()*+,;=%-._~")
        lines.append(f"- [{title}](<{url}>) — {company}")
    if not jobs:
        lines.append("None.")
    return "\n".join(lines)


def markdown_import(report: ImportReport) -> str:
    return "\n".join([
        "# Job import report",
        "",
        f"- Total jobs discovered: {report.total_discovered}",
        f"- Duplicates removed: {report.duplicates_removed}",
        f"- Jobs saved: {report.jobs_saved}",
        "",
        markdown_jobs(report.saved_jobs, "Newly saved jobs"),
    ])


def markdown_daily(report: dict) -> str:
    lines = [f"# CareerPilot daily report · {report['date']}", "",
             f"Sources: {report['source']} · Status: {report['status']}",
             f"Window: {report['window_start']} to {report['window_end']} ({report['timezone']})", ""]
    for key in ("total_discovered", "duplicates_removed", "relevant_jobs_identified"):
        value = report[key] if report[key] is not None else "not measured"
        lines.append(f"- {key.replace('_', ' ').capitalize()}: {value}")
    lines += ["", "## Recommended follow-up", ""]
    for action in report["follow_up_recommendations"]:
        if action["source_url"]:
            url = quote(action["source_url"], safe=":/?#[]@!$&'()*+,;=%-._~")
            due = f" (due {action['due']})" if "due" in action else ""
            lines.append(f"- [{_markdown_text(action['title'])}](<{url}>) — {_markdown_text(action['action'])}{due}")
        else:
            lines.append(f"- {action['action']}")
    if not report["follow_up_recommendations"]:
        lines.append("No postings met the relevance criteria in this window.")
    lines += ["", "## Scoring evidence", ""]
    if not report["assessments"]:
        lines.append("No assessed jobs in this window.")
    for item in report["assessments"]:
        title, company = _markdown_text(item["title"]), _markdown_text(item["company"])
        url = quote(item["source_url"], safe=":/?#[]@!$&'()*+,;=%-._~")
        outcome = "relevant" if item["relevant"] else "outside criteria"
        score = f"{item['score']}/100" if item["score"] is not None else "pending employer verification"
        if item["score"] is None:
            outcome = "unverified lead"
        lines += [f"### [{title}](<{url}>) — {company}", "",
                  f"Score: {score} · {outcome} · {item.get('source', 'Jobicy')} ID {_markdown_text(str(item['external_id']))}",
                  f"Observed in run `{item['run_id']}`.", ""]
        lines.extend(f"- {_markdown_text(reason)}" for reason in item["reasons"])
        fit = item.get("experience_fit", {})
        if fit.get("status") == "screened":
            lines.append(f"- Experience fit: **{fit['verdict']}**")
            lines.extend(f"  - {_markdown_text(reason)}" for reason in fit["reasons"])
            for row in fit["requirements"]:
                ref = f" · `{row['ref']}`" if row["ref"] else ""
                lines.append(f"  - L{row['line']} · {row['kind']} · {row['status']} · {_markdown_text(row['requirement'])}{ref}")
            for row in fit["hard_constraints"]:
                lines.append(f"  - L{row['line']} · eligibility {row['status']} · {_markdown_text(row['text'])}")
        elif fit.get("status") in {"not_configured", "needs_description"}:
            lines.append("- Experience fit: " + fit["status"].replace("_", " "))
        lines.append("")
    lines += ["", "## Run provenance", ""]
    if not report["runs"]:
        lines.append("No discovery runs started in this window.")
    for run in report["runs"]:
        lines.append(f"- `{run['id']}` · {run['status']} · {run['started']} to {run['finished'] or 'pending'}"
                     f" · {run['source']} · [source request]({run['endpoint']}) · {run['rule_version']}"
                     f" · preferences `{run['preferences_digest']}`")
        if run["total_discovered"] is not None:
            lines.append(f"  - Observations: {run['total_discovered']}. Duplicates: {run['duplicates_removed']}.")
        if run["error"]:
            lines.append(f"  - {_markdown_text(run['error'])}")
    lines += ["", "## Resume and application stages", ""]
    for key, stage in report["stages"].items():
        value = stage.get("count", stage["status"].replace("_", " "))
        lines.append(f"- {key.replace('_', ' ').capitalize()}: {value}")
    if report.get("resumes") is not None:
        for key, heading in (("generated", "Drafts generated"), ("awaiting_approval", "Drafts awaiting approval")):
            lines += ["", f"### {heading}", ""]
            for draft in report["resumes"][key]:
                url = quote(draft["source_url"], safe=":/?#[]@!$&'()*+,;=%-._~")
                lines.append(f"- [{_markdown_text(draft['title'])}](<{url}>) — {_markdown_text(draft['company'])}"
                             f" · `{draft['version']}` · {draft['status'].replace('_', ' ')}")
            if not report["resumes"][key]:
                lines.append("None.")
    if report.get("applications"):
        lines += ["", "## Tracked applications", ""]
        for app in report["applications"]["tracked"]:
            url = quote(app["source_url"], safe=":/?#[]@!$&'()*+,;=%-._~")
            lines += [f"### [{_markdown_text(app['title'])}](<{url}>) — {_markdown_text(app['company'])}", "",
                      f"Application `{app['application_id']}` · {app['status'].replace('_', ' ')}"
                      f" · resume `{app['resume_version']}`"]
            if app["input_needed"]:
                lines.append(f"- Input needed: {_markdown_text(app['input_needed'])}")
            if app["resume_approved_at"] is None:
                lines.append(f"- Awaiting approval of resume `{app['resume_version']}`.")
            if app["follow_up"]:
                reminder = app["follow_up"]
                lines.append(f"- Follow up on {reminder['due']}: {_markdown_text(reminder['note'])}")
            for attempt in app["attempts"]:
                outcome = attempt.get("outcome_at", attempt["started"])
                reason = f" · {_markdown_text(attempt['reason'])}" if attempt.get("reason") else ""
                lines.append(f"- Attempt `{attempt['attempt_id']}` · resume `{attempt['resume_version']}`"
                             f" · {attempt['status'].replace('_', ' ')} · {outcome}{reason}")
            lines.append("")
    return "\n".join(lines)


def markdown_interview(brief: dict) -> str:
    posting = brief["posting"]
    url = quote(posting["source_url"], safe=":/?#[]@!$&'()*+,;=%-._~")
    lines = [f"# Interview prep · {_markdown_text(posting['title'])}", "",
             f"{_markdown_text(posting['company'])} · [Original posting](<{url}>)",
             f"- Application `{brief['application_id']}`",
             f"- Resume version `{brief['resume_version']}`"]
    if brief["attempt_id"]:
        lines.append(f"- Attempt `{brief['attempt_id']}`")
    lines += [f"- Job description: {brief['description_context']}", "",
              f"## Practice topics ({len(brief['topics'])} of {brief['topic_count']})", ""]
    for item in brief["topics"]:
        lines.append(f"**Posting, line {item['line']}** — {_markdown_text(item['requirement'])}")
        lines.append("")
        for key, label in (("resume", "Exact resume"), ("evidence", "Evidence bank")):
            claim = item[key]
            if claim:
                lines.append(f"- {label} ({_markdown_text(claim['ref'])}): {_markdown_text(claim['text'])}")
            else:
                lines.append(f"- {label}: no matching passage found.")
        lines += [f"- Practice question: {_markdown_text(item['question'])}", ""]
    story = brief["story_to_rehearse"]
    context = f"Posting line {story['posting_line']}" if story["posting_line"] else "General practice"
    lines += ["## One story to rehearse", "",
              f"{context} · Evidence bank ({_markdown_text(story['source']['ref'])})", "",
              _markdown_text(story["source"]["text"]), ""]
    lines.extend(f"- {prompt}" for prompt in story["prompts"])
    lines.append("")
    lines += ["## Questions to ask the interviewer", ""]
    lines.extend(f"- {question}" for question in brief["questions_for_interviewer"])
    return "\n".join(lines)


def markdown_screen(report: dict) -> str:
    lines = [f"# Job fit · {report['verdict']}", ""]
    lines.extend(f"- {reason}" for reason in report["reasons"])
    lines.extend(["", "## Hard constraints", ""])
    if not report["hard_constraints"]:
        lines.append("None identified in the supplied text.")
    for row in report["hard_constraints"]:
        lines.append(f"- L{row['line']} · {row['status']} · {_markdown_text(row['text'])}")
    for kind, heading in (("required", "Required qualifications"), ("preferred", "Preferred qualifications"),
                          ("soft", "Responsibilities and soft fit")):
        lines.extend(["", f"## {heading}", ""])
        rows = [row for row in report["fit"] if row["kind"] == kind]
        if not rows:
            lines.append("None identified.")
        for row in rows:
            lines.append(f"- L{row['line']} · **{row['status']}** · {row['coverage_percent']}% term coverage · "
                         f"{_markdown_text(row['text'])}")
            lines.append(f"  - {row['reason']}")
            if row["evidence"]:
                evidence = row["evidence"]
                lines.append(f"  - `{evidence['ref']}` — {_markdown_text(evidence['text'])}")
            if row["unmatched_terms"]:
                lines.append(f"  - Unmatched terms: {_markdown_text(', '.join(row['unmatched_terms']))}")
    if report["unclassified"]:
        lines.extend(["", "## Unclassified text", ""])
        lines.extend(f"- L{r['line']} · {_markdown_text(r['text'])}" for r in report["unclassified"])
    return "\n".join(lines)
