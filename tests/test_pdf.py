from datetime import datetime, timedelta, timezone

import pytest

from ragrock import (
    DocumentExtractor,
    ExtractionConfig,
    ExtractionMethod,
    LLMConfig,
    LLMMode,
    PDFStrategy,
)
from ragrock.extractors.base import text_element
from ragrock.extractors.pdf import PDFExtractor, _parse_pdf_date
from ragrock.llm import LLMResult
from ragrock.models import BoundingBox, ElementType, PageResult

from .conftest import LOREM, FakeLLM, make_metadata

NATIVE, OCR, LLM = ExtractionMethod.NATIVE, ExtractionMethod.OCR, ExtractionMethod.LLM


def run(data: bytes, **cfg) -> "Document":  # noqa: F821
    return DocumentExtractor(ExtractionConfig(**cfg)).extract(data, file_type="pdf")


# ------------------------------------------------------------------ fake OCR
def ocr_data(words):
    """Build a pytesseract.image_to_data DICT from (text, conf, block, par, line, left, top, height)."""
    keys = ("text", "conf", "block_num", "par_num", "line_num", "left", "top", "height")
    d = {k: [] for k in (*keys, "width")}
    for w in words:
        for k, v in zip(keys, w):
            d[k].append(v)
        d["width"].append(10 * max(len(w[0]), 1))
    return d


SCAN_WORDS = [
    ("Invoice", 96, 1, 1, 1, 100, 100, 60),  # tall line -> heading level 1
    ("", -1, 1, 1, 1, 0, 0, 0),  # tesseract layout rows
    ("Total", 90, 2, 1, 1, 100, 300, 20),
    ("due", 40, 2, 1, 1, 160, 300, 20),  # low-confidence word
    ("now", 85, 2, 1, 1, 210, 300, 20),
    ("noise", 5, 2, 1, 1, 260, 300, 20),
    ("•", 90, 3, 1, 1, 100, 400, 20),
    ("pay", 90, 3, 1, 1, 120, 400, 20),
    ("online", 90, 3, 1, 1, 160, 400, 20),
    ("more", 90, 3, 1, 2, 100, 430, 20),
]


@pytest.fixture
def fake_tesseract(monkeypatch):
    """Pretend tesseract is installed and return SCAN_WORDS for every page."""
    import pytesseract

    state = {"words": SCAN_WORDS, "calls": 0, "error": None}

    def image_to_data(img, lang, config, output_type):
        state["calls"] += 1
        state["args"] = (lang, config)
        if state["error"]:
            raise state["error"]
        return ocr_data(state["words"])

    monkeypatch.setattr(PDFExtractor, "_check_ocr", lambda self: (True, ""))
    monkeypatch.setattr(pytesseract, "image_to_data", image_to_data)
    return state


@pytest.fixture
def no_tesseract(monkeypatch):
    monkeypatch.setattr(PDFExtractor, "_check_ocr", lambda self: (False, "not installed"))


# ------------------------------------------------------------- native pages
class TestNative:
    def test_structure(self, native_pdf, no_tesseract):
        doc = run(native_pdf)
        assert doc.methods_used == [NATIVE]
        assert doc.confidence == 1.0
        assert doc.pages[0].methods_tried == [NATIVE]

        headings = [(e.level, e.text) for e in doc.elements if e.type is ElementType.HEADING]
        assert headings[:2] == [(1, "Annual Report"), (2, "Overview Section")]
        bullets = [e.text for e in doc.elements if e.type is ElementType.LIST_ITEM]
        assert bullets == ["first bullet point", "second bullet point"]
        assert LOREM in doc.text

    def test_table(self, native_pdf, no_tesseract):
        doc = run(native_pdf)
        assert len(doc.tables) == 1
        tbl = doc.tables[0]
        assert tbl.header == ["Name", "Qty", "Price"]
        assert tbl.rows == [["Apple", "3", "150"], ["Pear", "5", "225"]]
        assert "| Name | Qty | Price |" in doc.markdown
        # table cells are not repeated as paragraphs
        assert doc.text.count("Apple") == 1
        # table sits between the bullets and the body lines
        assert (
            doc.markdown.index("second bullet")
            < doc.markdown.index("| Name")
            < doc.markdown.index("Body line 0")
        )

    def test_tables_and_headings_can_be_disabled(self, native_pdf, no_tesseract):
        doc = run(native_pdf, extract_tables=False, detect_headings=False)
        assert doc.tables == []
        assert not any(e.type is ElementType.HEADING for e in doc.elements)
        assert "Apple" in doc.text

    def test_metadata(self, native_pdf, no_tesseract):
        meta = run(native_pdf).metadata
        assert meta.title == "Annual Report 2025"
        assert meta.author == "Jane Doe"
        assert meta.subject == "Finance"
        assert meta.keywords == ["finance", "report", "annual"]
        assert meta.page_count == 1
        assert meta.mime_type == "application/pdf"
        assert meta.created_at == datetime(
            2025, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=5, minutes=30))
        )
        assert meta.modified_at == datetime(2025, 2, 3, tzinfo=timezone.utc)
        assert meta.extra["producer"] == "pytest"
        assert meta.extra["toc"] == [{"level": 1, "title": "Annual Report", "page": 1}]

    def test_ocr_unavailable_warning(self, native_pdf, no_tesseract):
        assert any("OCR unavailable" in w for w in run(native_pdf).warnings)
        assert not any(
            "OCR unavailable" in w for w in run(native_pdf, pdf_strategy="native").warnings
        )

    def test_stats(self, multipage_pdf, no_tesseract):
        doc = run(multipage_pdf)
        assert doc.stats.pages_native == 4
        assert doc.stats.pages_ocr == doc.stats.pages_llm == doc.stats.llm_calls == 0
        assert doc.stats.duration_seconds >= 0


class TestHeadersFooters:
    def test_removed(self, multipage_pdf, no_tesseract):
        doc = run(multipage_pdf)
        assert "ACME Corp Confidential" not in doc.text
        assert "of 4" not in doc.text
        assert [p.text.split(".")[0] for p in doc.pages] == [
            f"Chapter {i} content" for i in range(1, 5)
        ]

    def test_kept_when_disabled(self, multipage_pdf, no_tesseract):
        doc = run(multipage_pdf, remove_headers_footers=False)
        assert doc.text.count("ACME Corp Confidential") == 4
        assert "Page 3 of 4" in doc.text

    def test_page_markers(self, multipage_pdf, no_tesseract):
        doc = run(multipage_pdf, include_page_markers=True)
        assert doc.markdown.count("<!-- page") == 4


class TestEncrypted:
    def test_requires_password(self, encrypted_pdf, no_tesseract):
        with pytest.raises(ValueError, match="encrypted"):
            run(encrypted_pdf)
        with pytest.raises(ValueError, match="encrypted"):
            run(encrypted_pdf, pdf_password="wrong")

    def test_with_password(self, encrypted_pdf, no_tesseract):
        doc = run(encrypted_pdf, pdf_password="user")
        assert "secret text" in doc.text
        assert doc.metadata.extra["encrypted"] is True


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, None),
        ("", None),
        ("garbage", None),
        ("D:2024", datetime(2024, 1, 1, tzinfo=timezone.utc)),
        ("D:20240315", datetime(2024, 3, 15, tzinfo=timezone.utc)),
        ("D:20240315101112Z", datetime(2024, 3, 15, 10, 11, 12, tzinfo=timezone.utc)),
        (
            "D:20240315101112-08'00'",
            datetime(2024, 3, 15, 10, 11, 12, tzinfo=timezone(-timedelta(hours=8))),
        ),
        ("20240315", datetime(2024, 3, 15, tzinfo=timezone.utc)),
        ("D:20241399", None),  # invalid month
    ],
)
def test_parse_pdf_date(value, expected):
    assert _parse_pdf_date(value) == expected


# -------------------------------------------------------------------- OCR
class TestOCR:
    def test_scanned_page_uses_ocr(self, scanned_pdf, fake_tesseract):
        doc = run(scanned_pdf, llm=LLMConfig(mode="off"))
        page = doc.pages[0]
        assert page.method is OCR
        assert page.methods_tried == [NATIVE, OCR]
        assert page.metadata["image_coverage"] == 1.0
        assert page.metadata["ocr_languages"] == "eng"
        assert page.width and page.height
        assert doc.stats.pages_ocr == 1

        heading, para, item = page.elements
        assert (heading.type, heading.level, heading.text) == (ElementType.HEADING, 1, "Invoice")
        assert para.text == "Total due now noise"
        assert para.metadata["word_count"] == 4
        # a wrapped continuation line joins the list item above it
        assert item.type is ElementType.LIST_ITEM and item.text == "pay online more"
        assert page.low_confidence_words == 2  # "due" and "noise" < 0.6
        assert 0 < page.confidence < 1
        assert all(e.method is OCR and e.bbox for e in page.elements)

    def test_ocr_config_passed_through(self, scanned_pdf, fake_tesseract):
        run(
            scanned_pdf,
            ocr={"languages": "eng+hin", "psm": 6, "oem": 1, "dpi": 72, "preprocess": False},
        )
        assert fake_tesseract["args"] == ("eng+hin", "--oem 1 --psm 6")

    def test_min_word_confidence_drops_words(self, scanned_pdf, fake_tesseract):
        doc = run(scanned_pdf, ocr={"min_word_confidence": 0.5}, llm={"mode": "off"})
        assert "noise" not in doc.text and "due" not in doc.text
        assert "Total now" in doc.text

    def test_empty_ocr_result(self, scanned_pdf, fake_tesseract):
        fake_tesseract["words"] = []
        page = run(scanned_pdf, llm={"mode": "off"}).pages[0]
        assert page.method is OCR and page.confidence == 0.0 and page.text == ""

    def test_ocr_failure_is_reported(self, scanned_pdf, fake_tesseract):
        fake_tesseract["error"] = RuntimeError("boom")
        doc = run(scanned_pdf, llm={"mode": "off"})
        assert doc.pages[0].method is NATIVE
        assert "page 1: OCR failed: boom" in doc.warnings

    def test_no_ocr_no_text(self, scanned_pdf, no_tesseract):
        doc = run(scanned_pdf)
        assert doc.confidence == 0.0
        assert "page 1: no text layer and OCR unavailable" in doc.warnings
        assert any("no LLM client is configured" in w for w in doc.warnings)

    def test_ocr_only_strategy_ignores_text_layer(self, native_pdf, fake_tesseract, fake_llm):
        doc = run(
            native_pdf, pdf_strategy="ocr_only", llm=LLMConfig(mode="always", client=fake_llm)
        )
        assert doc.pages[0].method is OCR
        assert doc.pages[0].methods_tried == [OCR]
        assert fake_llm.calls == []  # OCR_ONLY never calls the LLM

    def test_image_heavy_page_keeps_native_text(self, native_pdf, fake_tesseract, monkeypatch):
        monkeypatch.setattr(PDFExtractor, "_image_coverage", staticmethod(lambda page: 0.9))
        page = run(native_pdf, llm={"mode": "off"}).pages[0]
        assert page.method is NATIVE  # OCR found less text than the text layer
        assert page.methods_tried == [NATIVE, OCR]
        assert "ocr_confidence" in page.metadata

    def test_image_heavy_page_prefers_richer_ocr(self, native_pdf, fake_tesseract, monkeypatch):
        monkeypatch.setattr(PDFExtractor, "_image_coverage", staticmethod(lambda page: 0.9))
        fake_tesseract["words"] = [
            (f"word{i}", 95, 1, 1, i // 10, 10 * i, 50 + 3 * i, 20) for i in range(400)
        ]
        page = run(native_pdf, llm={"mode": "off"}).pages[0]
        assert page.method is OCR
        assert page.metadata["image_coverage"] == 0.9

    @pytest.mark.tesseract
    def test_real_tesseract(self):
        import pymupdf

        src = pymupdf.open()
        src.new_page().insert_text((72, 100), "Hello OCR World", fontsize=40)
        pix = src[0].get_pixmap(dpi=150)
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_image(page.rect, pixmap=pix)
        out = run(doc.tobytes(), pdf_strategy="ocr_only")
        assert "Hello" in out.text and out.pages[0].method is OCR


def _ocr_page(n, texts_and_y, height=800.0):
    els = [
        text_element(
            ElementType.PARAGRAPH,
            t,
            page_number=n,
            method=OCR,
            confidence=0.9,
            bbox=BoundingBox(x0=0, y0=y, x1=100, y1=y + 10),
        )
        for t, y in texts_and_y
    ]
    from ragrock.extractors.base import make_page

    return make_page(n, els, OCR, 0.9, height=height)


def test_strip_ocr_margins():
    pages = [
        _ocr_page(n, [("Company Header", 5), (f"Body of page {n}", 400), (str(n), 790)])
        for n in range(1, 5)
    ]
    pages.append(PageResult(page_number=5, method=NATIVE, confidence=1.0, text="native"))
    PDFExtractor._strip_ocr_margins(pages)
    for p in pages[:4]:
        assert p.text == f"Body of page {p.page_number}"
        assert p.metadata["removed_margin_lines"] == 2
    assert pages[4].text == "native"


def test_strip_ocr_margins_needs_three_pages():
    pages = [_ocr_page(n, [("Company Header", 5), ("Body", 400)]) for n in (1, 2)]
    PDFExtractor._strip_ocr_margins(pages)
    assert all("Company Header" in p.text for p in pages)


# -------------------------------------------------------------------- LLM
def _page(method=OCR, confidence=0.5, text="ocr text here"):
    return PageResult(
        page_number=1,
        method=method,
        confidence=confidence,
        text=text,
        markdown=text,
        methods_tried=[NATIVE, method] if method is OCR else [method],
    )


@pytest.mark.parametrize(
    "mode,scanned,page,expected",
    [
        (LLMMode.OFF, True, _page(), False),
        (LLMMode.ALWAYS, False, _page(NATIVE, 1.0), True),
        (LLMMode.ALWAYS_FOR_SCANNED, True, _page(confidence=0.99), True),
        (LLMMode.ALWAYS_FOR_SCANNED, False, _page(NATIVE, 1.0), False),
        (LLMMode.FALLBACK, False, _page(NATIVE, 1.0), False),
        (LLMMode.FALLBACK, True, _page(text=""), True),
        (LLMMode.FALLBACK, True, _page(confidence=0.5), True),
        (LLMMode.FALLBACK, True, _page(confidence=0.9), False),
        (LLMMode.FALLBACK, True, _page(NATIVE, 1.0), False),
    ],
)
def test_wants_llm(mode, scanned, page, expected):
    assert PDFExtractor()._wants_llm(mode, page, scanned) is expected


class TestLLMRouting:
    def test_fallback_on_low_ocr_confidence(self, scanned_pdf, fake_tesseract, fake_llm):
        fake_tesseract["words"] = [("blurry", 30, 1, 1, 1, 10, 300, 20)]
        doc = run(scanned_pdf, llm=LLMConfig(client=fake_llm, confidence_threshold=0.75))
        page = doc.pages[0]
        assert len(fake_llm.calls) == 1
        png, prompt = fake_llm.calls[0]
        assert png.startswith(b"\x89PNG") and "CONFIDENCE" in prompt
        assert page.method is LLM
        assert page.methods_tried == [NATIVE, OCR, LLM]
        assert page.confidence == 0.9
        assert page.metadata["previous_method"] == "ocr"
        assert page.metadata["llm_model"] == "fake"
        assert "agreement_with_previous" in page.metadata
        assert [e.type for e in page.elements] == [ElementType.HEADING, ElementType.PARAGRAPH]
        assert doc.stats.pages_llm == 1 and doc.stats.llm_calls == 1
        assert (doc.stats.llm_input_tokens, doc.stats.llm_output_tokens) == (10, 5)

    def test_no_fallback_when_ocr_is_good(self, scanned_pdf, fake_tesseract, fake_llm):
        fake_tesseract["words"] = [("clear", 99, 1, 1, 1, 10, 300, 20)]
        doc = run(scanned_pdf, llm=LLMConfig(client=fake_llm))
        assert fake_llm.calls == [] and doc.pages[0].method is OCR

    def test_scanned_without_ocr_goes_to_llm(self, scanned_pdf, no_tesseract, fake_llm):
        doc = run(scanned_pdf, llm=LLMConfig(client=fake_llm))
        assert doc.pages[0].method is LLM
        assert "agreement_with_previous" not in doc.pages[0].metadata

    def test_llm_strategy_sends_every_page(self, multipage_pdf, no_tesseract, fake_llm):
        doc = run(
            multipage_pdf,
            pdf_strategy="llm",
            llm=LLMConfig(mode="off", client=fake_llm, max_workers=1),
        )
        assert len(fake_llm.calls) == 4
        assert doc.methods_used == [LLM]

    def test_custom_prompt_and_dpi(self, scanned_pdf, no_tesseract, fake_llm):
        run(scanned_pdf, llm=LLMConfig(client=fake_llm, prompt="custom", dpi=72))
        assert fake_llm.calls[0][1] == "custom"

    def test_native_strategy_never_calls_llm(self, scanned_pdf, fake_llm):
        doc = run(scanned_pdf, pdf_strategy="native", llm=LLMConfig(mode="always", client=fake_llm))
        assert fake_llm.calls == [] and doc.pages[0].method is NATIVE

    def test_page_budget(self, multipage_pdf, no_tesseract, fake_llm):
        doc = run(multipage_pdf, llm=LLMConfig(mode="always", client=fake_llm, max_pages=2))
        assert len(fake_llm.calls) == 2
        assert [p.method for p in doc.pages] == [LLM, LLM, NATIVE, NATIVE]
        assert any("pages [3, 4] not sent" in w for w in doc.warnings)

    def test_llm_error_keeps_previous(self, multipage_pdf, no_tesseract):
        client = FakeLLM(error=RuntimeError("rate limited"))
        doc = run(multipage_pdf, llm=LLMConfig(mode="always", client=client))
        assert all(p.method is NATIVE for p in doc.pages)
        assert all(p.methods_tried[-1] is LLM for p in doc.pages)
        assert "page 1: LLM failed: rate limited" in doc.warnings
        assert doc.stats.llm_calls == 4


class TestMergeLLM:
    def merge(self, old, markdown="LLM text", confidence=0.9, **llm):
        ex = PDFExtractor(ExtractionConfig(llm=LLMConfig(**llm)))
        return ex._merge_llm(old, LLMResult(markdown=markdown, confidence=confidence, model="m"))

    def test_empty_output_keeps_old(self):
        old = _page()
        res = self.merge(old, markdown="   ")
        assert res is old and res.methods_tried[-1] is LLM
        assert "LLM returned empty output" in res.warnings[0]

    def test_missing_confidence_assumed(self):
        res = self.merge(_page(), confidence=None)
        assert res.method is LLM and res.confidence == 0.8
        assert "assumed 0.80" in res.warnings[0]

    def test_rejected_below_min_confidence(self):
        old = _page()
        res = self.merge(old, confidence=0.3, min_llm_confidence=0.5)
        assert res is old and res.metadata["llm_confidence"] == 0.3
        assert "kept ocr result" in res.warnings[-1]

    def test_low_confidence_used_when_nothing_else(self):
        res = self.merge(_page(text=""), confidence=0.3, min_llm_confidence=0.5)
        assert res.method is LLM
        assert "used anyway" in res.warnings[-1]

    def test_highest_confidence_selection(self):
        assert (
            self.merge(
                _page(confidence=0.95), confidence=0.9, selection="highest_confidence"
            ).method
            is OCR
        )
        assert (
            self.merge(_page(confidence=0.5), confidence=0.9, selection="highest_confidence").method
            is LLM
        )

    def test_prefer_llm_selection(self):
        assert self.merge(_page(confidence=0.95), confidence=0.9).method is LLM
