"""Word CVs often keep their text in tables, headers and text boxes."""
from io import BytesIO

from docx import Document
from docx.oxml import parse_xml

from core.pdf_reader import has_readable_text, read_docx


def saved(doc):
    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def test_reads_tables_in_order():
    doc = Document()
    doc.add_paragraph("Ada Obi")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Work Experience"
    table.cell(0, 1).text = "Support Officer, First Example Bank. Handled 60 calls daily and trained four staff. " * 3
    merged = table.cell(1, 0).merge(table.cell(1, 1))
    merged.text = "Skills: Excel"
    merged.add_table(rows=1, cols=1).cell(0, 0).text = "Nested table text"
    doc.add_paragraph("After the table")
    text = read_docx(saved(doc))
    order = [text.index(x) for x in ("Ada Obi", "Work Experience", "Support Officer", "Skills: Excel",
                                     "Nested table text", "After the table")]
    assert order == sorted(order) and text.count("Skills: Excel") == 1
    assert has_readable_text(text)


def test_reads_name_from_page_header():
    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "Ada Obi | ada@example.com"
    doc.add_paragraph("Work Experience")
    assert read_docx(saved(doc)).startswith("Ada Obi | ada@example.com")


def test_reads_text_box_once():
    doc = Document()
    ns = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
          'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" xmlns:v="urn:schemas-microsoft-com:vml"')
    box = "<w:txbxContent><w:p><w:r><w:t>Phone: +234 800</w:t></w:r></w:p></w:txbxContent>"
    doc.paragraphs or doc.add_paragraph("Start")
    doc.element.body.insert(1, parse_xml(
        f"<w:p {ns}><w:r><w:t>Contact</w:t></w:r><w:r><mc:AlternateContent><mc:Choice Requires='wps'>{box}</mc:Choice>"
        f"<mc:Fallback><w:pict><v:textbox>{box}</v:textbox></w:pict></mc:Fallback></mc:AlternateContent></w:r></w:p>"))
    text = read_docx(saved(doc))
    assert text.count("Phone: +234 800") == 1 and "Contact\nPhone" in text
