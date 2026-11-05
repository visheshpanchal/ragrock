"""Shared fixtures: small documents built in memory so the suite needs no binary test files."""

from __future__ import annotations

import io
import shutil

import pytest

from ragrock import DocumentExtractor, ExtractionConfig, LLMResult
from ragrock.log import disable_logging, logger, to_std_logging
from ragrock.models import DocumentMetadata, FileType

LOREM = (
    "Retrieval augmented generation combines a search step with a language model so that "
    "answers are grounded in source documents rather than model memory alone."
)


def pytest_collection_modifyitems(config, items):
    if shutil.which("tesseract"):
        return
    skip = pytest.mark.skip(reason="tesseract binary not installed")
    for item in items:
        if "tesseract" in item.keywords:
            item.add_marker(skip)


# --------------------------------------------------------------------- helpers
class FakeLLM:
    """VisionLLMClient stand-in that records calls and returns canned results."""

    def __init__(
        self,
        markdown: str = "# Scanned\n\nHello from the LLM.",
        confidence: float | None = 0.9,
        error: Exception | None = None,
    ):
        self.markdown = markdown
        self.confidence = confidence
        self.error = error
        self.calls: list[tuple[bytes, str]] = []

    def transcribe(self, image_png: bytes, prompt: str) -> LLMResult:
        self.calls.append((image_png, prompt))
        if self.error:
            raise self.error
        return LLMResult(
            markdown=self.markdown,
            confidence=self.confidence,
            model="fake",
            input_tokens=10,
            output_tokens=5,
        )


@pytest.fixture(autouse=True)
def _ragrock_logs_to_caplog():
    """Send ragrock's loguru records to std logging so ``caplog`` sees them."""
    hid = to_std_logging("TRACE")
    yield
    disable_logging()
    assert hid not in logger._core.handlers


@pytest.fixture
def fake_llm():
    return FakeLLM()


@pytest.fixture
def config():
    return ExtractionConfig()


@pytest.fixture
def extractor():
    return DocumentExtractor()


def make_metadata(file_type: FileType = FileType.PDF, **kw) -> DocumentMetadata:
    return DocumentMetadata(source="<test>", file_type=file_type, **kw)


# ------------------------------------------------------------------------ PDF
def _pdf_bytes(doc) -> bytes:
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture
def native_pdf() -> bytes:
    """One digital page: big title, bold sub-heading, body text, bullets and a ruled table."""
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 80), "Annual Report", fontsize=24, fontname="hebo")
    page.insert_text((72, 120), "Overview Section", fontsize=11, fontname="hebo")
    cut = LOREM.index(" ", 80)
    page.insert_text((72, 145), LOREM[:cut], fontsize=11)
    page.insert_text((72, 159), LOREM[cut + 1 :], fontsize=11)
    page.insert_text((72, 200), "• first bullet point", fontsize=11)
    page.insert_text((72, 230), "• second bullet point", fontsize=11)

    # ruled 3x3 table (whole numbers: PyMuPDF's table extractor splits "1.50" around the dot)
    x0, y0, cw, rh = 72, 260, 120, 24
    cells = [["Name", "Qty", "Price"], ["Apple", "3", "150"], ["Pear", "5", "225"]]
    for r, row in enumerate(cells):
        for c, val in enumerate(row):
            rect = pymupdf.Rect(x0 + c * cw, y0 + r * rh, x0 + (c + 1) * cw, y0 + (r + 1) * rh)
            page.draw_rect(rect, width=0.5)
            page.insert_textbox(rect + (4, 4, -4, -2), val, fontsize=10)

    for i in range(30):  # extra body text so 11pt is clearly the body size
        page.insert_text(
            (72, 360 + i * 12), f"Body line {i} with ordinary words in it.", fontsize=11
        )

    doc.set_metadata(
        {
            "title": "Annual Report 2025",
            "author": "Jane Doe",
            "subject": "Finance",
            "keywords": "finance; report, annual",
            "creationDate": "D:20250102030405+05'30'",
            "modDate": "D:20250203000000Z",
            "producer": "pytest",
        }
    )
    doc.set_toc([[1, "Annual Report", 1]])
    return _pdf_bytes(doc)


@pytest.fixture
def multipage_pdf() -> bytes:
    """Four pages with a repeated running header and page-number footers."""
    import pymupdf

    doc = pymupdf.open()
    for n in range(1, 5):
        page = doc.new_page()
        h = page.rect.height
        page.insert_text((72, 30), "ACME Corp Confidential", fontsize=9)
        page.insert_textbox(
            pymupdf.Rect(72, 110, 520, 300), f"Chapter {n} content. {LOREM}", fontsize=11
        )
        page.insert_text((300, h - 20), f"Page {n} of 4", fontsize=9)
    return _pdf_bytes(doc)


@pytest.fixture
def scanned_pdf() -> bytes:
    """One page with no text layer, only a full-page image."""
    import pymupdf

    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 200), False)
    pix.set_rect(pix.irect, (255, 255, 255))
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(page.rect, pixmap=pix, keep_proportion=False)
    return _pdf_bytes(doc)


@pytest.fixture
def encrypted_pdf() -> bytes:
    import pymupdf

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "secret text " * 10)
    data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="user")
    doc.close()
    return data


# ----------------------------------------------------------------------- DOCX
@pytest.fixture
def docx_bytes() -> bytes:
    import docx

    d = docx.Document()
    d.core_properties.title = "Policy"
    d.core_properties.author = "HR Team"
    d.core_properties.subject = "Leave"
    d.core_properties.keywords = "hr; leave, policy"
    d.core_properties.language = "en-US"
    d.core_properties.category = "internal"

    d.add_paragraph("Leave Policy", style="Title")
    d.add_paragraph("Version two", style="Subtitle")
    d.add_heading("Scope", level=1)
    p = d.add_paragraph("Applies to ")
    p.add_run("all").bold = True
    p.add_run(" ")
    p.add_run("staff").italic = True
    p.add_run(" ")
    r = p.add_run("members")
    r.bold = r.italic = True
    p.add_run(".")
    d.add_paragraph("")  # empty -> skipped
    d.add_paragraph("Bullet one", style="List Bullet")
    d.add_paragraph("Step one", style="List Number")
    d.add_paragraph("Be kind.", style="Quote")
    d.add_paragraph("Figure 1: chart", style="Caption")

    t = d.add_table(rows=3, cols=2)
    for i, row in enumerate([["Type", "Days"], ["Annual", "20"], ["Sick", "10"]]):
        for j, val in enumerate(row):
            t.cell(i, j).text = val
    single = d.add_table(rows=1, cols=2)
    single.cell(0, 0).text = "lonely"
    single.cell(0, 1).text = "row"
    d.add_table(rows=1, cols=1)  # empty table -> skipped

    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


# ----------------------------------------------------------------- HTML / XML
HTML_DOC = b"""<!DOCTYPE html>
<html lang="en">
<head>
  <title> Test Page </title>
  <meta name="author" content="Alice">
  <meta name="description" content="A page for tests">
  <meta name="keywords" content="a, b ,c">
  <meta property="article:published_time" content="2025-01-01">
  <link rel="canonical" href="https://example.com/page">
  <style>.x{}</style>
  <script>alert(1)</script>
</head>
<body>
  <nav>Home | About</nav>
  <main>
    <!-- a comment -->
    <h1>Main Title</h1>
    <p>Some <strong>bold</strong> and <em>italic</em> text with <code>code</code>,
       a <a href="https://example.com">link</a> and x<sup>2</sup>.</p>
    <p>line one<br>line two</p>
    <div hidden>hidden text</div>
    <div style="display:none">invisible</div>
    <ul>
      <li>Item A
        <ol start="3"><li>Nested three</li><li>Nested four</li></ol>
      </li>
      <li>Item B</li>
    </ul>
    <table>
      <caption>Prices</caption>
      <thead><tr><th>Fruit</th><th>Cost</th></tr></thead>
      <tbody>
        <tr><td>Apple</td><td>1|2</td></tr>
        <tr><td colspan="2">Total</td></tr>
        <tr><td></td><td></td></tr>
      </tbody>
    </table>
    <pre><code class="language-python">print("hi")
</code></pre>
    <blockquote><p>Quoted words</p></blockquote>
    <img src="a.png" alt="A diagram">
    <img src="b.png">
    <dl><dt>Term</dt><dd>Definition</dd></dl>
    <figure><figcaption>Fig caption</figcaption></figure>
    <hr>
    <div>Loose <b>div</b> text</div>
  </main>
  <footer>Copyright</footer>
</body>
</html>"""

XML_DOC = b"""<?xml version="1.0" encoding="UTF-8"?>
<catalog xmlns="urn:books" xml:lang="en" id="main" edition="2">
  <title>Book Catalog</title>
  intro text
  <book id="b1"><author>Gambardella</author><title>XML Guide</title><price>44.95</price></book>
  <book id="b2"><author>Ralls</author><title>Midnight Rain</title><price>5.95</price><genre>Fantasy</genre></book>
  <note>Some <b>mixed</b> content</note>
  <empty/>
  <flag enabled="yes"/>
  <section name="extra">
    <para>Nested paragraph</para>
  </section>
  trailing tail
</catalog>"""

XHTML_DOC = b"""<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>X</title></head>
<body><h2>XHTML heading</h2><p>Body para</p></body></html>"""


@pytest.fixture
def html_bytes() -> bytes:
    return HTML_DOC


@pytest.fixture
def xml_bytes() -> bytes:
    return XML_DOC


@pytest.fixture
def xhtml_bytes() -> bytes:
    return XHTML_DOC
