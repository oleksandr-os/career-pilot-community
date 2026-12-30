"""Prepare an offline interview brief from attributed passages and application history."""

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from .applications import inspect
from .resume_profile import Profile, curated_evidence, digest, terms


# Common job-ad language carries little evidence of experience.
FILLER = set("""we you your our will have are is be this that work working experience
                required requirements responsibilities qualifications preferred skills
                years ability strong knowledge looking must should can including
                team using use about who and the""".split())

PRACTICE_QUESTIONS = (
    ({"agent", "agents", "llm", "evals", "mastra", "evaluation", "evaluations"},
     "How would you distinguish an acceptable model variation from a regression? Walk through a test case and its scoring rule."),
    ({"database", "databases", "sql", "migration", "migrations", "reconciliation"},
     "How would you establish the expected data and investigate a discrepancy? Explain which checks would catch a partial failure."),
    ({"api", "apis", "rest", "graphql", "oauth"},
     "Which API behavior would you check at the contract level, and which needs an end-to-end test? Explain a failure case."),
    ({"leadership", "lead", "mentor", "strategy", "stakeholders"},
     "How would you make a release recommendation with incomplete coverage? Explain the risk and who needs to hear it."),
    ({"automation", "playwright", "cypress", "pipeline", "pipelines", "jenkins"},
     "Which check would you automate first? How would you investigate an intermittent failure and measure improvement?"),
)


def _keywords(text):
    return {word for word in terms(text) - FILLER if len(word) > 1 and not word.isdigit()}


def _evidence(profile, directory, manifest):
    source = profile.sources.get("evidence")
    if not source:
        raise ValueError("The private profile needs a fingerprinted evidence bank.")
    for label, original in manifest["sources"].items():
        current = profile.sources.get(label)
        if not current or current.sha256 != original["sha256"]:
            raise ValueError(f"Use a profile matching the resume version's {label} source.")
    return curated_evidence(profile, directory)


def _resume_passages(manifest, profile):
    # Ranked manifests have semantic kinds. Master-layout manifests preserve
    # whole source paragraphs, including contact lines and page furniture.
    eligible = {profile.summary, *profile.skills}
    eligible.update(ref for role in profile.roles for ref in role.bullets)
    excluded = {profile.name, profile.contact, profile.headline, *profile.education}
    result = []
    for claim in manifest["claims"]:
        ref, text = claim["ref"], claim["text"]
        if ref in excluded:
            continue
        if ref in eligible or claim.get("kind") == "bullet" or text.lstrip().startswith("•"):
            result.append({"ref": ref, "text": text.strip()})
    return result


def _best_match(keywords, passages):
    best, best_terms = None, set()
    for passage, tokens in passages:
        shared = keywords & tokens
        if len(shared) > len(best_terms):
            best, best_terms = passage, shared
    if best:
        return {**best, "matched_terms": sorted(best_terms)}
    return None


def _topics(description, resume, evidence):
    candidates = []
    seen = set()
    resume = [(p, _keywords(p["text"])) for p in resume]
    evidence = [(p, _keywords(p["text"])) for p in evidence]
    for number, line in enumerate(description.splitlines(), 1):
        for sentence in re.split(r"(?<=[.!?])\s+|;\s+", line):
            excerpt = sentence.strip().lstrip("•*- ").strip()
            keywords = _keywords(excerpt)
            if not keywords or excerpt.casefold() in seen:
                continue
            seen.add(excerpt.casefold())
            cv = _best_match(keywords, resume)
            bank = _best_match(keywords, evidence)
            overlap = sorted({term for match in (cv, bank) if match for term in match["matched_terms"]})
            if overlap:
                question = next((prompt for vocabulary, prompt in PRACTICE_QUESTIONS if keywords & vocabulary),
                                f"Which example would you use to discuss {', '.join(overlap[:3])}? "
                                "What did you own, and how did you check the outcome?")
            else:
                question = ("How would you approach this requirement? Identify a first step and a question "
                            "for the interviewer. Verify any experience you plan to mention.")
            candidates.append({"line": number, "requirement": excerpt, "resume": cv, "evidence": bank,
                               "question": question, "matched_terms": overlap})
    if not candidates:
        raise ValueError("The job description needs at least one substantive requirement.")
    ranked = sorted(candidates, key=lambda item: -len(item["matched_terms"]))
    selected = ranked[:6]
    # Keep one unresolved requirement visible even for a long, closely matched posting.
    unmatched = next((item for item in ranked if not item["matched_terms"]), None)
    if unmatched and all(item["matched_terms"] for item in selected):
        selected[-1] = unmatched
    return selected, len(candidates)


def prepare_brief(store, application_id: str, description_file: Path, profile_path: Path, attempt_id=None):
    application = inspect(store, application_id)
    version = application["resume_version"]
    if attempt_id is not None:
        attempt = next((item for item in application["attempts"] if item["attempt_id"] == attempt_id), None)
        if attempt is None:
            raise ValueError("Unknown attempt for this application.")
        version = attempt["resume_version"]
    # Versions are immutable. An application change after inspect() cannot
    # switch the version used by this read.
    with closing(sqlite3.connect(store.path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT manifest FROM resume_versions WHERE id=? AND url=?",
                         (version, application["source_url"])).fetchone()
    if not row:
        raise ValueError("The linked resume version is unavailable for this posting.")
    manifest = json.loads(row[0])
    if manifest["version"] != version or manifest["posting"]["source_url"] != application["source_url"]:
        raise ValueError("Stored resume manifest does not match the application.")
    description = description_file.read_text(encoding="utf-8")
    profile = Profile.model_validate_json(profile_path.read_bytes())
    evidence = _evidence(profile, profile_path.parent, manifest)
    resume = _resume_passages(manifest, profile)
    topics, total = _topics(description, resume, evidence)
    story = next((topic for topic in topics if topic["evidence"]), None)
    fingerprint = digest(description.encode())
    source_digest = manifest["description_sha256"]
    if source_digest == fingerprint:
        relationship = "Matches the description used for this resume."
    elif source_digest == digest(b""):
        relationship = "This resume was drafted without a description. This text is supplied for preparation."
    else:
        relationship = "This description differs from the text used for this resume. Check it against the posting."
    return {
        "application_id": application_id, "attempt_id": attempt_id, "resume_version": version,
        "posting": manifest["posting"], "resume_docx_sha256": manifest["docx_sha256"],
        "description_sha256": fingerprint, "description_context": relationship,
        "evidence_sha256": profile.sources["evidence"].sha256,
        "profile_sha256": digest(profile.model_dump_json().encode()),
        "topic_count": total, "topics": topics,
        "story_to_rehearse": {
            "source": ({key: story["evidence"][key] for key in ("ref", "text")} if story else evidence[0]),
            "posting_line": story["line"] if story else None,
            "prompts": ["What was at risk and what were you responsible for?",
                        "Which decision was yours, and which alternative did you consider?",
                        "What changed afterward? Use a number only if you can substantiate it."],
        },
        "questions_for_interviewer": [
            "Which of these responsibilities is the highest priority for the first 90 days?",
            "How will the team measure success on that work?",
        ],
    }
