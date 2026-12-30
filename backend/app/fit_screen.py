"""Offline, evidence-cited screening before a candidate drafts a resume."""

import re
from pathlib import Path

from .resume_profile import Profile, curated_evidence, digest


HEADINGS = {
    "required": ("required", "requirements", "required skills", "required qualifications",
                 "required experience", "mandatory requirements", "must have skills",
                 "minimum requirements", "minimum qualifications", "basic qualifications", "qualifications",
                 "must have", "must haves", "what you bring", "what you'll bring", "what we're looking for"),
    "preferred": ("preferred", "preferred skills", "preferred qualifications", "desired qualifications",
                  "nice to have", "nice to haves", "bonus", "bonus points", "preferred requirements"),
    "soft": ("soft fit", "responsibilities", "key responsibilities", "what you'll do", "what you will do"),
    "hard": ("hard constraints", "eligibility", "location", "work arrangement", "compensation", "salary",
             "work authorization", "clearance"),
    "ignore": ("about us", "about the role", "company overview", "benefits", "how to apply"),
}
SECTIONS = {name: kind for kind, names in HEADINGS.items() for name in names}
BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+")
HARD_TERMS = re.compile(r"\b(?:sponsorship|work authori[sz]ation|authori[sz]ed to work|security clearance|"
                        r"citizenship|must reside|must be based|on[- ]site|relocat(?:e|ion)|"
                        r"salary range|base salary|remote (?:only|within|in)|hybrid schedule)\b", re.I)
STOP = set("""a an the to in at for of by and or with using use experience experienced hands on knowledge
              familiarity familiar proficiency proficient skills skill ability demonstrated track record
              required must have has minimum qualifications preferred nice working practical strong
              you your we our bring should be is are will as such""".split())
TOKEN = re.compile(r"c\+\+|c#|\.net\b|[a-z0-9]+")
NEGATION = re.compile(r"\b(?:no|not|never|without|lack(?:s|ed|ing)?)\b", re.I)
PREFERRED_MARK = re.compile(r"\b(?:preferred|nice[- ]to[- ]have|is a plus|not required)\b", re.I)
REQUIRED_MARK = re.compile(r"\b(?:must|required)\b", re.I)
QUALIFIER = re.compile(r"\d|\byears?\b|\bmonths?\b", re.I)


def _labels(value):
    return " ".join(value.casefold().replace("-", " ").replace("’", "'").split())


def _items(description):
    """Join indented continuations to their bullet; keep its original line number."""
    items = []
    for number, raw in enumerate(description.splitlines(), 1):
        bullet = BULLET.match(raw)
        content = raw[bullet.end():] if bullet else raw
        if (items and items[-1][2] and raw[:1].isspace() and not bullet and content.strip()
                and not content.strip().endswith(":")):
            items[-1][1] += " " + content.strip()
        else:
            items.append([number, content.strip(), bool(bullet)])
    return items


def requirements(description):
    rows = []
    section = None
    for number, content, bullet in _items(description):
        text = content.lstrip("# ").replace("**", "").strip()
        if not text:
            continue
        label, colon, rest = text.partition(":")
        kind = SECTIONS.get(_labels(label))
        if kind:
            if not colon or not rest.strip():
                section = kind
                continue
            text = rest.strip()
        elif content.startswith("#") or (text.endswith(":") and not bullet):
            section = None
            continue
        else:
            kind = section
        preferred = PREFERRED_MARK.search(text)
        mandatory = REQUIRED_MARK.search(PREFERRED_MARK.sub("", text))
        if preferred and mandatory:
            kind = "unclassified"  # Split mixed priorities before issuing a positive recommendation.
        elif kind != "hard" and preferred:
            kind = "preferred"
        elif HARD_TERMS.search(text) and kind != "preferred":
            kind = "hard"
        elif mandatory and kind in {None, "ignore", "soft"}:
            kind = "required"
        elif kind == "ignore":
            continue
        rows.append({"line": number, "text": text, "kind": kind or "unclassified"})
    if not rows:
        raise ValueError("Supply a job description with one requirement per bullet.")
    return rows


def _tokens(text):
    # Keep language names distinct (C, C# and C++) and normalize common QA plurals.
    singular = {"apis": "api", "tests": "test", "pipelines": "pipeline", "migrations": "migration",
                "databases": "database", "frameworks": "framework", "suites": "suite"}
    return {singular.get(t, t) for t in TOKEN.findall(text.casefold()) if t not in STOP}


def _match(row, passages):
    wanted = _tokens(row["text"])
    # For simple alternatives ("Cypress or Playwright") evidence of either suffices.
    # Keep compound clauses intact so a shared qualifier cannot silently disappear.
    options = [_tokens(part) for part in re.split(r"\s+or\s+", row["text"], flags=re.I)]
    alternatives = len(options) > 1 and all(len(option) == 1 for option in options)
    best, shared = None, set()
    best_rank = (0, False)
    candidates = options if alternatives else [wanted]
    for option in candidates:
        for passage, tokens in passages:
            overlap = option & tokens
            rank = (len(overlap), not NEGATION.search(passage["text"]))
            if overlap and rank > best_rank:
                best_rank = rank
                best, shared, wanted = passage, overlap, option
    status = "absent"
    reason = "No matching terms in the curated evidence."
    if not wanted:
        status, reason = "unassessed", "No substantive English terms identified. Review this item manually."
    if best:
        status = "partial"
        if QUALIFIER.search(row["text"]) or NEGATION.search(row["text"]) or NEGATION.search(best["text"]):
            reason = "Verify the quantity, duration or negation against the cited passage."
        elif shared == wanted:
            status = "supported"
            reason = ("One listed alternative occurs in a curated passage." if alternatives else
                      "All substantive terms occur in one curated passage.")
        else:
            reason = "Only some substantive terms occur in the cited passage."
    return {**row, "status": status, "reason": reason, "evidence": best,
            "coverage_percent": round(100 * len(shared) / len(wanted)) if wanted else 0,
            "matched_terms": sorted(shared), "unmatched_terms": sorted(wanted - shared)}


def screen(description_file: Path, profile_path: Path, meets=(), blocked=()):
    raw = description_file.read_bytes()
    profile = Profile.model_validate_json(profile_path.read_bytes())
    passages = prepare_passages(curated_evidence(profile, profile_path.parent))
    return {**screen_requirements(requirements(raw.decode("utf-8-sig")), passages, meets, blocked),
            "description_sha256": digest(raw), "profile_sha256": digest(profile.model_dump_json().encode()),
            "evidence_sha256": profile.sources["evidence"].sha256}


def prepare_passages(records):
    return [(record, _tokens(record["text"])) for record in records]


def screen_requirements(rows, passages, meets=(), blocked=()):
    passed, failed = set(meets), set(blocked)
    allowed = {r["line"] for r in rows if r["kind"] == "hard"}
    if passed & failed or (passed | failed) - allowed:
        raise ValueError("Constraint decisions must name distinct hard-constraint lines in the current description.")
    constraints, fits, unclassified = [], [], []
    for row in rows:
        if row["kind"] == "hard":
            status = "failed" if row["line"] in failed else "met" if row["line"] in passed else "unknown"
            constraints.append({**row, "status": status})
        elif row["kind"] == "unclassified":
            unclassified.append(row)
        else:
            fits.append(_match(row, passages))

    reasons = []
    missing = [r["line"] for r in fits if r["kind"] == "required" and r["status"] == "absent"]
    partial = [r["line"] for r in fits if r["kind"] == "required" and r["status"] in {"partial", "unassessed"}]
    unknown = [r["line"] for r in constraints if r["status"] == "unknown"]
    for explanation, lines in (("Confirmed constraint conflict", sorted(failed)),
                               ("Required item lacks cited evidence", missing),
                               ("Required item needs evidence review", partial),
                               ("Confirm eligibility", unknown)):
        if lines:
            reasons.append(f"{explanation} (JD lines {', '.join(map(str, lines))}).")
    if not any(r["kind"] == "required" for r in fits):
        reasons.append("No required skills identified. Review the posting and label its requirements.")
    if unclassified:
        reasons.append("Review unclassified text for additional requirements.")
    if failed or missing:
        verdict = "SKIP"
    elif reasons:
        verdict = "APPLY-AND-SEE"
    else:
        verdict = "APPLY"
        reasons.append("Every identified required item has cited term coverage and no identified constraint is open.")
    return {"verdict": verdict, "reasons": reasons, "hard_constraints": constraints, "fit": fits,
            "unclassified": unclassified}
