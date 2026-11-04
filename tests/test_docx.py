import io

import pytest

from ragrock import DocumentExtractor, ExtractionConfig
from ragrock.models import ElementType


@pytest.fixture
def doc(docx_bytes):
    return DocumentExtractor().extract(docx_bytes, file_name="policy.docx")


def by_type(doc, etype):
    return [e for e in doc.elements if e.type is etype]


def test_metadata(doc):
    m = doc.metadata
    assert (m.title, m.author, m.subject, m.language) == ("Policy", "HR Team", "Leave", "en-US")
    assert m.keywords == ["hr", "leave", "policy"]
    assert m.page_count == 1
    assert m.mime_type.endswith("wordprocessingml.document")
    assert m.extra["category"] == "internal"
    assert m.file_name == "policy.docx"


def test_headings(doc):
    (title,) = by_type(doc, ElementType.TITLE)
    assert title.markdown == "# Leave Policy"
    assert [(h.level, h.text) for h in by_type(doc, ElementType.HEADING)] == [
        (2, "Version two"),
        (1, "Scope"),
    ]
    assert title.metadata["style"] == "Title"


def test_inline_formatting(doc):
    para = next(e for e in doc.elements if e.text.startswith("Applies to"))
    assert para.text == "Applies to all staff members."
    assert para.markdown == "Applies to **all** *staff* ***members***."


def test_lists(doc):
    bullet, number = by_type(doc, ElementType.LIST_ITEM)
    assert (bullet.markdown, bullet.metadata["ordered"]) == ("- Bullet one", False)
    assert (number.markdown, number.metadata["ordered"]) == ("1. Step one", True)
    assert "- Bullet one\n1. Step one" in doc.markdown


def test_quote_and_caption(doc):
    (quote,) = by_type(doc, ElementType.QUOTE)
    assert quote.markdown == "> Be kind."
    assert "*Figure 1: chart*" in doc.markdown


def test_tables(doc):
    (table,) = doc.tables
    assert table.header == ["Type", "Days"]
    assert table.rows == [["Annual", "20"], ["Sick", "10"]]
    # a single-row table collapses into a paragraph; an empty one is dropped
    assert "lonely row" in doc.text


def test_body_order(doc):
    md = doc.markdown
    order = [
        "# Leave Policy",
        "# Scope",
        "- Bullet one",
        "> Be kind.",
        "| Type | Days |",
        "lonely row",
    ]
    assert [md.index(s) for s in order] == sorted(md.index(s) for s in order)


def test_no_empty_elements_and_native(doc):
    assert all(e.text.strip() for e in doc.elements)
    assert doc.confidence == 1.0 and doc.stats.pages_native == 1


def _save(d) -> bytes:
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def test_merged_cells_and_pipes():
    import docx

    d = docx.Document()
    t = d.add_table(rows=2, cols=3)
    t.cell(0, 0).merge(t.cell(0, 1)).text = "Merged"
    t.cell(0, 2).text = "a|b"
    t.cell(1, 0).text = "1"
    t.cell(1, 1).text = "2"
    t.cell(1, 2).text = "3"
    out = DocumentExtractor().extract(_save(d), file_type="docx")
    (table,) = out.tables
    assert table.header == ["Merged", "", "a|b"]
    assert "| Merged |  | a\\|b |" in out.markdown


def test_code_style_and_hyperlinks():
    import docx
    from docx.enum.style import WD_STYLE_TYPE
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    d = docx.Document()
    d.styles.add_style("Code Block", WD_STYLE_TYPE.PARAGRAPH)
    d.add_paragraph("    indented()", style="Code Block")

    p = d.add_paragraph("See ")
    r_id = p.part.relate_to("https://example.com", RT.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), r_id)
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "the site"
    run.append(text)
    link.append(run)
    p._p.append(link)
    data = _save(d)

    plain = DocumentExtractor().extract(data, file_type="docx")
    (code,) = [e for e in plain.elements if e.type is ElementType.CODE]
    assert code.text == "    indented()"
    assert "See the site" in plain.markdown

    linked = DocumentExtractor(ExtractionConfig(html_keep_links=True)).extract(
        data, file_type="docx"
    )
    assert "See [the site](https://example.com)" in linked.markdown


def test_inline_images_are_counted(tmp_path):
    import docx
    import pymupdf

    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 4, 4), False)
    img = tmp_path / "x.png"
    pix.save(str(img))
    d = docx.Document()
    d.add_paragraph("with picture")
    d.add_picture(str(img))
    out = DocumentExtractor().extract(_save(d), file_type="docx")
    assert out.metadata.extra["inline_images"] == 1
    assert "1 embedded image(s) were not OCR'd" in out.warnings


def test_numbering_formats_without_numbering_part():
    from ragrock.extractors.docx import DOCXExtractor

    class NoNumbering:
        @property
        def part(self):
            raise KeyError("no numbering")

    assert DOCXExtractor._numbering_formats(NoNumbering()) == {}
