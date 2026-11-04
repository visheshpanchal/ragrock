import pytest

from ragrock import DocumentExtractor, ExtractionConfig
from ragrock.models import ElementType


def extract(data: bytes, **cfg):
    return DocumentExtractor(ExtractionConfig(**cfg)).extract(data, file_type="html")


@pytest.fixture
def doc(html_bytes):
    return extract(html_bytes)


def test_metadata(doc):
    m = doc.metadata
    assert (m.title, m.author, m.subject, m.language) == (
        "Test Page",
        "Alice",
        "A page for tests",
        "en",
    )
    assert m.keywords == ["a", "b", "c"]
    assert m.extra == {"canonical_url": "https://example.com/page", "published": "2025-01-01"}
    assert m.mime_type == "text/html"


def test_boilerplate_removed(doc):
    for junk in (
        "alert",
        "Home | About",
        "Copyright",
        "hidden text",
        "invisible",
        "a comment",
        ".x{}",
    ):
        assert junk not in doc.text, junk


def test_heading_and_inline(doc):
    assert doc.elements[0].type is ElementType.HEADING
    assert doc.elements[0].markdown == "# Main Title"
    para = doc.elements[1]
    assert para.markdown == "Some **bold** and *italic* text with `code`, a link and x^2."
    assert para.text == "Some bold and italic text with code, a link and x2."


def test_br_creates_line_break(doc):
    assert "line one\nline two" in doc.text


def test_nested_lists(doc):
    items = [
        (e.level, e.markdown, e.metadata["ordered"])
        for e in doc.elements
        if e.type is ElementType.LIST_ITEM
    ]
    assert items == [
        (0, "- Item A", False),
        (1, "  3. Nested three", True),
        (1, "  4. Nested four", True),
        (0, "- Item B", False),
    ]


def test_table(doc):
    (tbl,) = doc.tables
    assert tbl.caption == "Prices"
    assert tbl.header == ["Fruit", "Cost"]
    assert tbl.rows == [["Apple", "1|2"], ["Total", ""]]  # colspan padded, empty row dropped
    assert "*Prices*\n\n| Fruit | Cost |" in doc.markdown
    assert "| Apple | 1\\|2 |" in doc.markdown


def test_code_quote_image_dl_figure(doc):
    md = doc.markdown
    assert '```python\nprint("hi")\n```' in md
    assert "> Quoted words" in md
    assert "[Image: A diagram]" in md
    assert "b.png" not in md  # image without alt is skipped
    assert "**Term**" in md and "Definition" in md
    assert "*Fig caption*" in md
    assert "Loose **div** text" in md
    img = next(e for e in doc.elements if e.type is ElementType.IMAGE)
    assert img.metadata["src"] == "a.png"


def test_keep_links(html_bytes):
    doc = extract(html_bytes, html_keep_links=True)
    assert "[link](https://example.com)" in doc.markdown


def test_custom_remove_tags(html_bytes):
    doc = extract(html_bytes, html_remove_tags=["table"])
    assert doc.tables == []
    assert "Prices" not in doc.text


def test_falls_back_to_body_and_first_row_header():
    html = b"""<html><body>
        <article>ignored? no, article is preferred</article>
    </body></html>"""
    assert extract(html).text == "ignored? no, article is preferred"

    html = (
        b"<body><table><tr><td>H1</td><td>H2</td></tr><tr><td>a</td><td>b</td></tr></table></body>"
    )
    doc = extract(html)
    assert doc.tables[0].header == ["H1", "H2"] and doc.tables[0].rows == [["a", "b"]]


def test_nested_table_rows_belong_to_inner_table():
    html = b"""<body><table>
        <tr><th>Outer</th></tr>
        <tr><td><table><tr><th>Inner</th></tr><tr><td>x</td></tr></table></td></tr>
    </table></body>"""
    doc = extract(html)
    headers = [t.header for t in doc.tables]
    assert ["Outer"] in headers
    assert all("Inner" not in (t.header or []) or t.rows == [["x"]] for t in doc.tables)


def test_empty_table_and_odd_attributes():
    html = (
        b"<body><table><tr><td></td></tr></table>"
        b'<ol start="x"><li>one</li></ol>'
        b'<table><tr><td colspan="y">c</td><td>d</td></tr></table></body>'
    )
    doc = extract(html)
    assert "1. one" in doc.markdown
    assert len(doc.tables) == 1 and doc.tables[0].header == ["c", "d"]


def test_blockquote_with_blocks_is_walked():
    html = b"<body><blockquote><h3>Q head</h3><p>Q body</p></blockquote></body>"
    doc = extract(html)
    assert [e.type for e in doc.elements] == [ElementType.HEADING, ElementType.PARAGRAPH]


def test_og_metadata_fallbacks():
    html = (
        b'<html><head><meta property="og:title" content="OG Title">'
        b'<meta property="og:locale" content="fr_FR"></head><body><p>x</p></body></html>'
    )
    m = extract(html).metadata
    assert (m.title, m.language) == ("OG Title", "fr_FR")


def test_whitespace_only_document():
    doc = extract(b"<html><body>   </body></html>")
    assert doc.text == "" and doc.elements == []
