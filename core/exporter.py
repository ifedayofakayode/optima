import re
import unicodedata
from datetime import datetime
from io import BytesIO
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape

from docx import Document
from docx.shared import Pt, Cm
from core.guard import blanks_in_resume, compose_letter, find_blanks
from core.schemas import CoverLetter, ResumeData
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer

# Liberation Sans looks like Arial and, unlike the built-in PDF fonts, includes
# the letters used in Yoruba, Igbo and Hausa names, plus the naira sign.
FONT_DIR = Path(__file__).parent / "fonts"
FONT = "LiberationSans"
FONT_BOLD = "LiberationSans-Bold"
pdfmetrics.registerFont(TTFont(FONT, str(FONT_DIR / "LiberationSans-Regular.ttf")))
pdfmetrics.registerFont(TTFont(FONT_BOLD, str(FONT_DIR / "LiberationSans-Bold.ttf")))


class UnfinishedDocument(ValueError):
    """The document still has blanks like [X%], so it isn't ready to send to an employer."""

    def __init__(self, blanks):
        self.blanks = list(dict.fromkeys(blanks))
        super().__init__(
            f"There is still a blank to fill in: {', '.join(self.blanks[:3])}. "
            "Replace it with the real detail or remove it, then download again."
        )


def _clean(text):
    """Joins letters with their accents and removes hidden characters that Word can't store."""
    text = unicodedata.normalize("NFC", str(text or ""))
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", " ", text)


def _cleaned(value):
    """Applies _clean to every piece of text in the document."""
    if isinstance(value, str):
        return _clean(value)
    if isinstance(value, list):
        return [_cleaned(item) for item in value]
    if isinstance(value, dict):
        return {key: _cleaned(item) for key, item in value.items()}
    return value


def _ready_resume(data):
    blanks = blanks_in_resume(data)
    if blanks:
        raise UnfinishedDocument(blanks)
    data = type(data).model_validate(_cleaned(data.model_dump()))
    # Leave out anything the person emptied while editing.
    return data.model_copy(update={
        "jobs": [j for j in data.jobs if _joined(j.title, j.company)],
        "education": [s for s in data.education if _joined(s.qualification, s.institution)],
    })


def _joined(*parts, by=", "):
    return by.join(part.strip() for part in parts if part and part.strip())


def content_disposition(name, ending, extension):
    """A download header that works for any name, for example Ọláṣẹ́gun_Resume.pdf."""
    words = re.findall(r"(?:[^\W_]|[\u0300-\u036f]|[-'’](?=\w))+", unicodedata.normalize("NFC", name or ""))
    filename = "_".join([*words, ending]) + f".{extension}"
    plain = unicodedata.normalize("NFKD", filename).encode("ascii", "ignore").decode()
    plain = re.sub(r"[^A-Za-z0-9._-]", "", plain).lstrip("._-") or f"{ending}.{extension}"
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(filename, safe='')}"


def _style_document(doc):
    """One clean font, narrow-but-readable margins."""
    for section in doc.sections:
        section.top_margin = Cm(1.8)
        section.bottom_margin = Cm(1.8)
        section.left_margin = Cm(2)
        section.right_margin = Cm(2)

    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(10.5)


def _heading(doc, text):
    paragraph = doc.add_paragraph()
    run = paragraph.add_run(text.upper())
    run.bold = True
    run.font.size = Pt(11.5)
    paragraph.paragraph_format.space_before = Pt(10)
    paragraph.paragraph_format.space_after = Pt(2)


def build_docx(data):
    """Takes a ResumeData and returns the .docx file as bytes. Raises UnfinishedDocument if it has blanks."""
    data = _ready_resume(data)
    doc = Document()
    _style_document(doc)

    # Name and headline
    name = doc.add_paragraph()
    run = name.add_run(data.full_name)
    run.bold = True
    run.font.size = Pt(18)
    if data.headline:
        doc.add_paragraph(data.headline)

    # Contact line (plain text, in one line, so an ATS reads it easily)
    contact_parts = [data.email, data.phone, data.location, data.linkedin]
    doc.add_paragraph(" | ".join(part for part in contact_parts if part))

    if data.summary:
        _heading(doc, "Professional Summary")
        doc.add_paragraph(data.summary)

    if data.jobs:
        _heading(doc, "Work Experience")
        for job in data.jobs:
            line = doc.add_paragraph()
            line.paragraph_format.space_before = Pt(6)
            line.paragraph_format.space_after = Pt(0)
            title = line.add_run(_joined(job.title, job.company))
            title.bold = True
            dates = _joined(job.start, job.end, by=" – ")
            place = f" | {job.location}" if job.location else ""
            doc.add_paragraph(dates + place).paragraph_format.space_after = Pt(2)
            for bullet in job.bullets:
                if bullet.strip():
                    doc.add_paragraph(bullet.strip(), style="List Bullet")

    if data.education:
        _heading(doc, "Education")
        for school in data.education:
            text = _joined(school.qualification, school.institution)
            if school.year:
                text += f" ({school.year})"
            doc.add_paragraph(text)

    if data.skills:
        _heading(doc, "Skills")
        doc.add_paragraph(", ".join(data.skills))

    for title, items in (("Certifications", data.certifications), ("Projects", data.projects)):
        items = [item.strip() for item in items if item.strip()]
        if items:
            _heading(doc, title)
            for item in items:
                doc.add_paragraph(item, style="List Bullet")

    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def build_pdf(data: ResumeData):
    """Takes a ResumeData and returns the .pdf file as bytes. Raises UnfinishedDocument if it has blanks."""
    data = _ready_resume(data)
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=letter, rightMargin=72, leftMargin=72, topMargin=54, bottomMargin=54,
        title=f"{data.full_name} Resume", author=data.full_name,
    )

    styles = getSampleStyleSheet()
    # shaping=1 places accents exactly above letters such as ẹ́ (it uses the uharfbuzz package)
    styles.add(ParagraphStyle(name='CustomTitle', fontSize=18, leading=24, fontName=FONT_BOLD, shaping=1, spaceAfter=4))
    styles.add(ParagraphStyle(name='CustomHeading', fontSize=12, leading=15, fontName=FONT_BOLD, shaping=1, spaceAfter=6, spaceBefore=12))
    styles.add(ParagraphStyle(name='CustomBody', fontSize=10, leading=13.5, fontName=FONT, shaping=1, spaceAfter=6))
    styles.add(ParagraphStyle(name='CustomBullet', parent=styles['CustomBody'], leftIndent=12, bulletIndent=0,
                              bulletFontName=FONT, spaceAfter=3))

    def text(value, style):
        # escape() keeps characters such as & and < exactly as the person wrote them
        return Paragraph(escape(value), styles[style])

    def bullet_line(value):
        return Paragraph(escape(value.strip()), styles['CustomBullet'], bulletText='•')

    story = []

    # Name
    story.append(text(data.full_name, 'CustomTitle'))
    if data.headline:
        story.append(text(data.headline, 'CustomBody'))

    # Contact line
    contact_parts = [part for part in [data.email, data.phone, data.location, data.linkedin] if part]
    story.append(text(" | ".join(contact_parts), 'CustomBody'))
    story.append(Spacer(1, 12))

    # Summary
    if data.summary:
        story.append(text("Professional Summary", 'CustomHeading'))
        story.append(text(data.summary, 'CustomBody'))
        story.append(Spacer(1, 12))

    # Jobs
    if data.jobs:
        story.append(text("Work Experience", 'CustomHeading'))
        for job in data.jobs:
            story.append(text(_joined(job.title, job.company), 'CustomHeading'))
            story.append(text(_joined(_joined(job.start, job.end, by=" – "), job.location, by=" | "), 'CustomBody'))
            for bullet in job.bullets:
                if bullet.strip():
                    story.append(bullet_line(bullet))
            story.append(Spacer(1, 6))

    # Education
    if data.education:
        story.append(text("Education", 'CustomHeading'))
        for school in data.education:
            line = _joined(school.qualification, school.institution)
            if school.year:
                line += f" ({school.year})"
            story.append(text(line, 'CustomBody'))
        story.append(Spacer(1, 12))

    # Skills
    if data.skills:
        story.append(text("Skills", 'CustomHeading'))
        story.append(text(", ".join(data.skills), 'CustomBody'))

    for title, items in (("Certifications", data.certifications), ("Projects", data.projects)):
        items = [item for item in items if item.strip()]
        if items:
            story.append(text(title, 'CustomHeading'))
            story.extend(bullet_line(item) for item in items)

    doc.build(story)
    return buffer.getvalue()


def _ready_letter(cover_letter):
    """Returns (letter, its paragraphs), using full_text exactly as the person edited it."""
    body = cover_letter.full_text.strip() or compose_letter(cover_letter)
    blanks = find_blanks(body)
    if blanks:
        raise UnfinishedDocument(blanks)
    cover_letter = CoverLetter.model_validate(_cleaned(cover_letter.model_dump()))
    paragraphs = re.split(r"\n\s*\n", _clean(body).replace("\r\n", "\n"))
    return cover_letter, [p.strip() for p in paragraphs if p.strip()]


def _letter_date():
    return datetime.now().strftime("%B %d, %Y").replace(" 0", " ")


def build_cover_letter_pdf(cover_letter: CoverLetter):
    """Returns the letter as a .pdf file. Raises UnfinishedDocument if it has blanks."""
    cover_letter, paragraphs = _ready_letter(cover_letter)
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter, rightMargin=72, leftMargin=72, topMargin=72, bottomMargin=72,
                            title="Cover letter")
    style = ParagraphStyle(name="Letter", fontName=FONT, shaping=1, fontSize=11, leading=15.5, spaceAfter=11)
    lines = [_letter_date(), cover_letter.company_name, *paragraphs]
    doc.build([Paragraph(escape(line).replace("\n", "<br/>"), style) for line in lines if line])
    return buffer.getvalue()


def build_cover_letter_docx(cover_letter: CoverLetter):
    """Returns the letter as a .docx file. Raises UnfinishedDocument if it has blanks."""
    cover_letter, paragraphs = _ready_letter(cover_letter)

    doc = Document()
    _style_document(doc)

    # Date
    doc.add_paragraph(_letter_date())

    # Recipient info
    if cover_letter.recipient_name:
        doc.add_paragraph(cover_letter.recipient_name)
    if cover_letter.company_name:
        doc.add_paragraph(cover_letter.company_name)

    # Greeting, body, sign-off and name. A blank line starts a new paragraph.
    for paragraph in paragraphs:
        doc.add_paragraph(paragraph)

    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue()
