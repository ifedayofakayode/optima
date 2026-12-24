"""The downloaded files must be correct for real people, including Nigerian names."""
from io import BytesIO

import pymupdf
import pytest
from docx import Document

from core.exporter import UnfinishedDocument, build_cover_letter_docx, build_docx, build_pdf, content_disposition
from core.schemas import CoverLetter, Job, ResumeData, School

NAME = "Adébáyọ̀ Ọláṣẹ́gun"


def make_resume(**changes):
    details = dict(
        full_name=NAME, headline="Customer Support Specialist", email="ade@example.com",
        location="Òṣogbo, Nigeria", summary="Support specialist for R&D <beta> teams.",
        jobs=[Job(title="Support Officer", company="Chukwụ & Sons <NG>", start="Jan 2021", end="Present",
                  bullets=["Handled 60 calls daily and saved ₦500,000."])],
        education=[School(qualification="B.Sc Economics", institution="Example University", year="2019")],
        skills=["Excel"], certifications=["PMP, 2023"], projects=["Sales dashboard for a clinic"],
    )
    return ResumeData(**{**details, **changes})


def pdf_text(data):
    with pymupdf.open(stream=build_pdf(data), filetype="pdf") as doc:
        return " ".join("".join(page.get_text() for page in doc).split())


def docx_text(content):
    return "\n".join(p.text for p in Document(BytesIO(content)).paragraphs)


EXPECTED = [
    NAME, "Òṣogbo", "Chukwụ & Sons <NG>", "R&D <beta> teams", "₦500,000",
    "Customer Support Specialist", "PMP, 2023", "Sales dashboard for a clinic",
]


@pytest.mark.parametrize("expected", EXPECTED)
def test_nothing_is_lost_or_broken(expected):
    assert expected in pdf_text(make_resume())
    assert expected in docx_text(build_docx(make_resume()))


@pytest.mark.parametrize("letter", "ọẹṣịụṅńǹḿɓɗƙƴỌẸṢỊỤƁƊƘ₦")
def test_pdf_font_has_every_letter(letter):
    from reportlab.pdfbase import pdfmetrics
    from core.exporter import FONT, FONT_BOLD
    for font in (FONT, FONT_BOLD):
        assert ord(letter) in pdfmetrics.getFont(font).face.charToGlyph


@pytest.mark.parametrize("build", [build_pdf, build_docx])
@pytest.mark.parametrize("change", [
    {"summary": "Cut costs by [X%]."},
    {"skills": ["[tool name]"]},
    {"jobs": [Job(title="Officer", company="A", start="2020", end="2021", bullets=["Trained [number] staff"])]},
])
def test_blanks_never_reach_a_download(build, change):
    with pytest.raises(UnfinishedDocument, match="blank to fill in"):
        build(make_resume(**change))


def test_ordinary_brackets_are_allowed():
    assert "[Remote]" in pdf_text(make_resume(location="Lagos [Remote]"))


def test_hidden_characters_do_not_crash_word():
    assert "one" in docx_text(build_docx(make_resume(summary="one\x0btwo")))


@pytest.mark.parametrize("name", [NAME, 'A "quoted"\r\nname', "李雷", ""])
def test_download_header_works_for_any_name(name):
    header = content_disposition(name, "Resume", "pdf")
    header.encode("latin-1")  # web servers require this
    assert "\r" not in header and "\n" not in header
    assert header.startswith('attachment; filename="') and header.count('"') == 2


def test_download_name_keeps_the_real_spelling():
    from urllib.parse import unquote
    header = content_disposition(NAME, "Resume", "pdf")
    assert 'filename="Adebayo_Olasegun_Resume.pdf"' in header
    assert unquote(header.split("UTF-8''")[1]) == "Adébáyọ̀_Ọláṣẹ́gun_Resume.pdf"


def test_cover_letter_download_uses_the_edited_text():
    letter = CoverLetter(hook="OLD HOOK", body_paragraph_1="OLD", sign_off="Sincerely,",
                         full_text=f"Dear Ada,\n\nMy edited letter.\n\nSincerely,\n{NAME}")
    text = docx_text(build_cover_letter_docx(letter))
    assert "My edited letter." in text and text.rstrip().endswith(NAME)
    assert "OLD" not in text and "[Your Name]" not in text


def test_cover_letter_with_a_blank_is_refused():
    with pytest.raises(UnfinishedDocument):
        build_cover_letter_docx(CoverLetter(full_text="Dear Ada,\n\nSincerely,\n[Your Name]"))
