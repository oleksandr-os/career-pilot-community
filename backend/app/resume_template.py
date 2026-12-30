"""Build a draft from explicitly selected, directly formatted master paragraphs."""

import json
import subprocess
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.text.hyperlink import Hyperlink

from .resume_profile import Profile, digest


def select_master(profile_path, selection_path):
    profile = Profile.model_validate_json(profile_path.read_bytes())
    source = profile.sources.get("master")
    if not source:
        raise ValueError("A master DOCX is required for template selection.")
    raw = (profile_path.parent / source.file).read_bytes()
    if digest(raw) != source.sha256:
        raise ValueError("Master source changed. Review the paragraph selection.")
    document = Document(BytesIO(raw))
    numbers = json.loads(selection_path.read_text(encoding="utf-8"))
    paragraphs = document.paragraphs
    if (not isinstance(numbers, list) or not numbers
            or any(type(n) is not int or not 1 <= n <= len(paragraphs) for n in numbers)
            or numbers != sorted(set(numbers))):
        raise ValueError("Select valid, unique master paragraph numbers in source order.")
    claims = [{"ref": f"master:{n}", "text": paragraphs[n - 1].text} for n in numbers]
    if any(not claim["text"].strip() for claim in claims):
        raise ValueError("Selected master paragraphs must contain visible text.")
    manifest = {"selection_method": "curated-master-v1", "claims": claims,
                "sources": {"master": {"filename": Path(source.file).name, "sha256": source.sha256}}}
    return document, numbers, manifest


# Copy typography and layout only. A source package can also contain comments,
# revisions, unselected text, thumbnails, and unrelated embedded documents.
PARAGRAPH_FORMAT = {"jc", "spacing", "ind", "tabs", "pBdr", "keepNext", "keepLines",
                    "pageBreakBefore", "widowControl"}
RUN_FORMAT = {"rFonts", "sz", "szCs", "b", "bCs", "i", "iCs", "u", "color", "spacing"}


def _format(source, target, allowed):
    if source is not None:
        allowed_tags = {qn("w:" + name) for name in allowed}
        for child in source:
            if child.tag in allowed_tags:
                target.append(deepcopy(child))


def _copy_paragraph(source, target):
    _format(source._p.pPr, target._p.get_or_add_pPr(), PARAGRAPH_FORMAT)
    for item in source.iter_inner_content():
        is_link = isinstance(item, Hyperlink)
        runs = item.runs if is_link else [item]
        link = None
        if is_link and urlsplit(item.url).scheme.lower() in {"http", "https", "mailto"}:
            link = OxmlElement("w:hyperlink")
            link.set(qn("r:id"), target.part.relate_to(item.url, RT.HYPERLINK, is_external=True))
            target._p.append(link)
        for run in runs:
            if run.font.hidden or run.font.spec_vanish:
                raise ValueError("The selected paragraph contains hidden text.")
            copy = target.add_run(run.text)
            _format(run._r.rPr, copy._r.get_or_add_rPr(), RUN_FORMAT)
            if link is not None:
                link.append(copy._r)
    if target.text != source.text:
        raise ValueError("Unsupported paragraph content in the master layout.")


def render_master(source, numbers):
    if len(source.sections) != 1:
        raise ValueError("Master-layout rendering requires a single document section.")
    output = Document()
    before, after = source.sections[0], output.sections[0]
    for attribute in ("page_width", "page_height", "left_margin", "right_margin", "top_margin",
                      "bottom_margin", "header_distance", "footer_distance"):
        setattr(after, attribute, getattr(before, attribute))
    paragraphs = source.paragraphs
    for n in numbers:
        _copy_paragraph(paragraphs[n - 1], output.add_paragraph())
    footer = after.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    page = OxmlElement("w:fldSimple")
    page.set(qn("w:instr"), "PAGE")
    footer._p.append(page)
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        word = root / "resume.docx"
        pdf = root / "resume.pdf"
        output.save(word)
        try:
            subprocess.run(["soffice", "-env:UserInstallation=" + (root / "lo").as_uri(),
                            "--headless", "--convert-to", "pdf", "--outdir", str(root), str(word)],
                           check=True, capture_output=True, timeout=90)
        except FileNotFoundError as exc:
            raise ValueError("Master-layout PDF rendering requires local LibreOffice (soffice on PATH).") from exc
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
            raise ValueError("Local LibreOffice could not render the selected master layout.") from exc
        pdf_bytes = pdf.read_bytes() if pdf.is_file() else b""
        if not pdf_bytes.startswith(b"%PDF-"):
            raise ValueError("Local LibreOffice did not produce a PDF.")
        return word.read_bytes(), pdf_bytes
