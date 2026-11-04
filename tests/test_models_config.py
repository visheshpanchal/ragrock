import pytest
from pydantic import ValidationError

import ragrock
from ragrock import (
    BoundingBox,
    Document,
    DocumentMetadata,
    ExtractionConfig,
    ExtractionMethod,
    FileType,
    LLMConfig,
    LLMMode,
    OCRConfig,
    PageResult,
    PDFStrategy,
    Table,
)


def test_public_api_exports():
    for name in ragrock.__all__:
        assert hasattr(ragrock, name), name
    assert ragrock.__version__


class TestConfig:
    def test_defaults(self):
        cfg = ExtractionConfig()
        assert cfg.pdf_strategy is PDFStrategy.AUTO
        assert cfg.llm.mode is LLMMode.FALLBACK
        assert cfg.llm.client is None
        assert cfg.ocr.languages == "eng"
        assert "script" in cfg.html_remove_tags

    def test_default_lists_are_not_shared(self):
        a, b = ExtractionConfig(), ExtractionConfig()
        a.html_remove_tags.append("table")
        assert "table" not in b.html_remove_tags

    def test_enums_accept_strings(self):
        cfg = ExtractionConfig(pdf_strategy="ocr_only", llm={"mode": "always"})
        assert cfg.pdf_strategy is PDFStrategy.OCR_ONLY
        assert cfg.llm.mode is LLMMode.ALWAYS

    @pytest.mark.parametrize(
        "factory",
        [
            lambda: OCRConfig(dpi=10),
            lambda: OCRConfig(min_word_confidence=1.5),
            lambda: LLMConfig(confidence_threshold=-0.1),
            lambda: LLMConfig(max_workers=0),
            lambda: LLMConfig(selection="random"),
            lambda: ExtractionConfig(ocr_if_image_coverage_above=2),
        ],
    )
    def test_validation(self, factory):
        with pytest.raises(ValidationError):
            factory()

    def test_arbitrary_client_allowed(self):
        client = object()
        assert LLMConfig(client=client).client is client


class TestModels:
    def test_bounding_box_frozen(self):
        bb = BoundingBox(x0=0, y0=0, x1=1, y1=1)
        with pytest.raises(ValidationError):
            bb.x0 = 5

    def test_table_markdown_is_computed(self):
        t = Table(header=["a"], rows=[["1"]])
        assert t.markdown == "| a |\n|---|\n| 1 |"
        assert t.model_dump()["markdown"] == t.markdown

    def test_document_helpers(self):
        meta = DocumentMetadata(source="x", file_type=FileType.PDF)
        pages = [
            PageResult(page_number=1, method=ExtractionMethod.NATIVE, confidence=1.0),
            PageResult(page_number=2, method=ExtractionMethod.OCR, confidence=0.4),
        ]
        doc = Document(
            text="one two  three", markdown="# md", metadata=meta, pages=pages, confidence=0.7
        )
        assert doc.char_count == 14
        assert doc.word_count == 3
        assert [p.page_number for p in doc.pages_below(0.5)] == [2]
        assert doc.content() == "# md"
        assert doc.content("text") == "one two  three"
        assert len(doc.id) == 32
        assert doc.extracted_at.tzinfo is not None

    def test_document_json_roundtrip(self):
        meta = DocumentMetadata(source="x", file_type="html")
        doc = Document(text="t", markdown="m", metadata=meta, confidence=1.0)
        again = Document.model_validate_json(doc.model_dump_json())
        assert again.metadata.file_type is FileType.HTML
        assert again.text == "t"

    def test_confidence_bounds(self):
        meta = DocumentMetadata(source="x", file_type=FileType.PDF)
        with pytest.raises(ValidationError):
            Document(text="", markdown="", metadata=meta, confidence=1.2)
