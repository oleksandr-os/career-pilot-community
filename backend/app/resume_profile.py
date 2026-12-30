"""Resolve curated resume claims to exact passages in private DOCX sources."""

import hashlib
import re
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile

from docx import Document
from pydantic import BaseModel, ConfigDict, Field


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Source(BaseModel):
    file: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class Role(BaseModel):
    position: str
    bullets: list[str] = Field(min_length=1)
    limit: int = Field(default=3, ge=1, le=12)


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sources: dict[str, Source]
    name: str
    headline: str
    contact: str
    summary: str
    excerpts: dict[str, str] = Field(default_factory=dict)
    skills: list[str]
    roles: list[Role] = Field(min_length=1)
    education: list[str]


def read_source(path: Path) -> tuple[str, dict[int, str]]:
    raw = path.read_bytes()
    try:
        document = Document(BytesIO(raw))
    except (BadZipFile, KeyError, ValueError) as exc:
        raise ValueError("Expected a readable Word DOCX source.") from exc
    records = {i: p.text.strip() for i, p in enumerate(document.paragraphs, 1) if p.text.strip()}
    if not records:
        raise ValueError("Source DOCX contains no readable body paragraphs")
    return digest(raw), records


def catalog(master: Path, evidence: Path) -> dict:
    sources = {}
    paragraphs = {}
    for label, path in (("master", master), ("evidence", evidence)):
        fingerprint, records = read_source(path)
        sources[label] = {"file": str(path.resolve()), "sha256": fingerprint}
        paragraphs.update({f"{label}:{i}": text for i, text in records.items()})
    return {"sources": sources, "paragraphs": paragraphs}


STOP = set("a an and as at by for from in of on or the to with senior engineer engineering role job testing test tests".split())


def terms(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.casefold())) - STOP


def source_passage(ref: str, records: dict[str, str], excerpts: dict[str, str]) -> str:
    if ref not in records:
        raise ValueError(f"Unknown resume paragraph reference: {ref}")
    raw = excerpts.get(ref, records[ref])
    if not raw.strip() or raw not in records[ref]:
        raise ValueError(f"Excerpt is missing from its source paragraph: {ref}")
    return raw.removeprefix("•").strip()


def curated_evidence(profile: Profile, directory: Path) -> list[dict]:
    source = profile.sources.get("evidence")
    if not source:
        raise ValueError("The private profile needs a fingerprinted evidence bank.")
    fingerprint, paragraphs = read_source(directory / source.file)
    if fingerprint != source.sha256:
        raise ValueError("Evidence bank changed. Review its fingerprint and curated references.")
    records = {f"evidence:{number}": text for number, text in paragraphs.items()}
    examples = {}
    for role in profile.roles:
        for ref in role.bullets:
            if ref.startswith("evidence:") and ref not in examples:
                examples[ref] = {"ref": ref, "text": source_passage(ref, records, profile.excerpts)}
    if not examples:
        raise ValueError("Curate at least one evidence-bank accomplishment in the profile's role bullets.")
    return list(examples.values())


def select_content(path: Path, target: str, include: tuple[str, ...] = ()) -> tuple[list[dict], dict]:
    profile = Profile.model_validate_json(path.read_bytes())
    records = {}
    for label, source in profile.sources.items():
        fingerprint, paragraphs = read_source(path.parent / source.file)
        if fingerprint != source.sha256:
            raise ValueError(f"Source {label} changed. Review references and update its fingerprint.")
        records.update({f"{label}:{i}": text for i, text in paragraphs.items()})

    keywords = terms(target)
    blocks = []

    def passage(ref):
        return source_passage(ref, records, profile.excerpts)

    def add(kind, ref):
        raw = passage(ref)
        if kind in ("detail", "position"):
            raw = re.sub(r"\s*\|\s*| {2,}|\t+", " — ", raw)
        blocks.append({"kind": kind, "ref": ref, "text": " ".join(raw.split())})

    def select(refs, limit):
        hits = {ref: keywords & terms(passage(ref)) for ref in refs}
        chosen, covered = [], set()
        while hits and len(chosen) < limit:
            ref = max(hits, key=lambda r: (len(hits[r] - covered), len(hits[r])))
            covered.update(hits.pop(ref))
            chosen.append(ref)
        return chosen

    for kind in ("name", "headline", "contact", "summary"):
        add(kind, getattr(profile, kind))
    if profile.skills:
        blocks.append({"kind": "section", "text": "Technical skills"})
        for ref in select(profile.skills, 3):
            add("detail", ref)
    blocks.append({"kind": "section", "text": "Professional experience"})
    eligible = {ref for role in profile.roles for ref in role.bullets}
    if set(include) - eligible:
        raise ValueError("Included evidence must belong to a curated experience entry.")
    for role in profile.roles:
        add("position", role.position)
        pinned = list(dict.fromkeys(ref for ref in include if ref in role.bullets))
        if len(pinned) > role.limit:
            raise ValueError("Included evidence exceeds the experience entry's bullet limit.")
        candidates = [ref for ref in role.bullets if ref not in pinned]
        for ref in pinned + select(candidates, role.limit - len(pinned)):
            add("bullet", ref)
    if profile.education:
        blocks.append({"kind": "section", "text": "Education"})
        for ref in profile.education:
            add("detail", ref)
    provenance = {"sources": {k: {"filename": Path(v.file).name, "sha256": v.sha256}
                              for k, v in profile.sources.items()},
                  "profile_sha256": digest(profile.model_dump_json().encode()),
                  "selection_method": "paragraph-coverage-v1", "included_refs": list(include),
                  "claims": [b for b in blocks if "ref" in b]}
    return blocks, provenance
