"""Render the same selected passages as editable Word and standalone PDF."""

from io import BytesIO
from xml.sax.saxutils import escape

from docx import Document
from docx.shared import Inches, Pt, RGBColor
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Paragraph, SimpleDocTemplate
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

# Point size, space before, space after, bold. Consistent hierarchy across formats.
STYLES = {
    "name": (22, 0, 3, True), "headline": (11, 0, 3, True),
    "contact": (10, 0, 7, False), "summary": (11, 0, 4, False),
    "section": (13, 8, 4, True), "position": (11, 5, 3, True),
    "detail": (10.5, 0, 3, False), "bullet": (10.5, 0, 4, False),
}


def render(blocks: list[dict]) -> tuple[bytes, bytes]:
    word = Document()
    section = word.sections[0]
    section.page_width, section.page_height = Inches(8.5), Inches(11)
    section.left_margin = section.right_margin = Inches(.75)
    section.top_margin = section.bottom_margin = Inches(.65)
    word.core_properties.title = "Resume"
    word.core_properties.author = blocks[0]["text"]
    pdf = BytesIO()
    styles = {}
    for name, filename in (("ResumeSans", "Vera.ttf"), ("ResumeBold", "VeraBd.ttf")):
        pdfmetrics.registerFont(TTFont(name, filename))
    for kind, (size, before, after, bold) in STYLES.items():
        styles[kind] = ParagraphStyle(kind, fontName="ResumeBold" if bold else "ResumeSans",
                                      fontSize=size, leading=size * 1.22, spaceBefore=before, spaceAfter=after,
                                      alignment=TA_LEFT, textColor=colors.HexColor("#183c42" if bold else "#202020"),
                                      keepWithNext=kind in ("section", "position"),
                                      leftIndent=12 if kind == "bullet" else 0, bulletIndent=0)
    flow = []
    for block in blocks:
        kind, text = block["kind"], block["text"]
        size, before, after, bold = STYLES[kind]
        p = word.add_paragraph()
        fmt = p.paragraph_format
        fmt.space_before, fmt.space_after = Pt(before), Pt(after)
        fmt.line_spacing = 1.08
        fmt.keep_together = True
        fmt.keep_with_next = kind in ("section", "position")
        if kind == "bullet":
            fmt.left_indent, fmt.first_line_indent = Pt(12), Pt(-12)
        run = p.add_run(("•  " if kind == "bullet" else "") + text)
        run.font.name, run.font.size, run.bold = "Arial", Pt(size), bold
        run.font.color.rgb = RGBColor.from_string("183C42" if bold else "202020")
        flow.append(Paragraph(escape(text), styles[kind], bulletText="•" if kind == "bullet" else None))
    SimpleDocTemplate(pdf, pagesize=letter, leftMargin=54, rightMargin=54, topMargin=46,
                      bottomMargin=46, title="Resume", author=blocks[0]["text"]).build(flow)
    docx = BytesIO()
    word.save(docx)
    return docx.getvalue(), pdf.getvalue()
