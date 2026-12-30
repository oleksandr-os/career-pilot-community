"""Load private, user-reviewed experience once per discovery batch."""

import re
from html import unescape
from pathlib import Path

from .fit_screen import prepare_passages, requirements, screen_requirements
from .resume_profile import Profile, digest, read_source, source_passage


def load_experience(directory: Path):
    """Use a curated profile when present, otherwise use the documented file pair."""
    profile_path = directory / "resume-profile.json"
    records = []
    fingerprints = {}
    if profile_path.exists():
        profile = Profile.model_validate_json(profile_path.read_bytes())
        fingerprints["profile"] = digest(profile.model_dump_json().encode())
        refs = dict.fromkeys([profile.summary, *profile.skills, *(ref for role in profile.roles for ref in role.bullets)])
        for label in ("master", "evidence"):
            source = profile.sources.get(label)
            if source is None:
                raise ValueError(f"Missing {label} source in the matching profile.")
            fingerprint, paragraphs = read_source(directory / source.file)
            if fingerprint != source.sha256:
                raise ValueError(f"Changed {label} document. Review the profile and fingerprint before discovery.")
            fingerprints[label] = fingerprint
            indexed = {f"{label}:{number}": value for number, value in paragraphs.items()}
            records.extend({"ref": ref, "text": source_passage(ref, indexed, profile.excerpts)}
                           for ref in refs if ref.startswith(f"{label}:"))
    else:
        for label, stem in (("master", "master-resume"), ("evidence", "experience-bank")):
            files = [directory / f"{stem}.{ext}" for ext in ("txt", "docx")
                     if (directory / f"{stem}.{ext}").is_file()]
            if len(files) > 1:
                raise ValueError(f"Choose one matching file for {stem}: TXT or DOCX.")
            if not files:
                continue
            path = files[0]
            if path.suffix == ".docx":
                fingerprints[label], paragraphs = read_source(path)
            else:
                raw = path.read_bytes()
                fingerprints[label] = digest(raw)
                paragraphs = dict(enumerate(raw.decode("utf-8-sig").splitlines(), 1))
            records.extend({"ref": f"{label}:{n}", "text": value.strip()} for n, value in paragraphs.items()
                           if value.strip())
        if not fingerprints:
            return None
    if any(not any(row["ref"].startswith(f"{label}:") for row in records) for label in ("master", "evidence")):
        raise ValueError("Matching needs at least one reviewed passage from both the master resume and experience bank.")
    return prepare_passages(records), fingerprints


def description_text(raw):
    if not isinstance(raw, str):
        return ""
    # Feeds supply text or simple HTML. Preserve headings and item boundaries.
    text = unescape(raw)
    text = re.sub(r"<(script|style)\b[^>]*>.*?</\1\s*>", "", text, flags=re.I | re.S)
    text = re.sub(r"</?(?:p|div|br|li|ul|ol|h[1-6])\b[^>]*>", "\n", text, flags=re.I)
    return re.sub(r"</?[a-zA-Z][^>]*>", "", text).strip()


def experience_fit(description, experience):
    if experience is None:
        return {"status": "not_configured"}
    passages, fingerprints = experience
    if not description:
        return {"status": "needs_description"}
    try:
        rows = requirements(description)
    except ValueError:
        return {"status": "needs_description"}
    result = screen_requirements(rows, passages)
    # Keep private source text out of discovery snapshots and delivered reports.
    items = [{"requirement": row["text"], "line": row["line"], "kind": row["kind"], "status": row["status"],
              "ref": row["evidence"]["ref"] if row["evidence"] else None} for row in result["fit"]]
    return {"status": "screened", "verdict": result["verdict"], "requirements": items,
            "reasons": result["reasons"], "hard_constraints": result["hard_constraints"],
            "description_sha256": digest(description.encode()), "sources": fingerprints}


def screen_with_documents(description_file, directory, meets=(), blocked=()):
    experience = load_experience(directory)
    if experience is None:
        raise ValueError("Add the private master resume and experience bank before screening.")
    raw = description_file.read_bytes()
    passages, fingerprints = experience
    return {**screen_requirements(requirements(raw.decode("utf-8-sig")), passages, meets, blocked),
            "description_sha256": digest(raw), "sources": fingerprints}
