"""Pydantic v2 data models returned by the extractors."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator


class FileType(str, Enum):
    PDF = "pdf"
    DOCX = "docx"
    HTML = "html"
    XML = "xml"


class ExtractionMethod(str, Enum):
    """How a piece of content was obtained."""

    NATIVE = "native"  # embedded text layer / structured markup
    OCR = "ocr"  # Tesseract OCR
    LLM = "llm"  # vision LLM transcription


class ElementType(str, Enum):
    TITLE = "title"
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"
    TABLE = "table"
    CODE = "code"
    QUOTE = "quote"
    IMAGE = "image"
    PAGE_HEADER = "page_header"
    PAGE_FOOTER = "page_footer"
    OTHER = "other"


class BoundingBox(BaseModel):
    """Coordinates in PDF points (native) or pixels scaled back to points (OCR)."""

    model_config = ConfigDict(frozen=True)

    x0: float
    y0: float
    x1: float
    y1: float


class Table(BaseModel):
    rows: list[list[str]] = Field(default_factory=list)
    header: list[str] | None = None
    caption: str | None = None
    page_number: int | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def markdown(self) -> str:
        from .utils import table_to_markdown

        return table_to_markdown(self.header, self.rows)


class DocumentElement(BaseModel):
    """A single structural item (heading, paragraph, table ...) in reading order."""

    type: ElementType
    text: str = Field(description="Plain text of the element")
    markdown: str = Field(description="Markdown rendering of the element")
    level: int | None = Field(default=None, description="Heading level 1-6 or list depth")
    page_number: int | None = None
    bbox: BoundingBox | None = None
    method: ExtractionMethod = ExtractionMethod.NATIVE
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    table: Table | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class PageResult(BaseModel):
    """Per-page result (PDF). For other formats the whole document is page 1."""

    page_number: int
    method: ExtractionMethod
    confidence: float = Field(ge=0.0, le=1.0)
    text: str = ""
    markdown: str = ""
    elements: list[DocumentElement] = Field(default_factory=list)
    width: float | None = None
    height: float | None = None
    word_count: int = 0
    low_confidence_words: int = Field(
        default=0, description="OCR words below the configured word-confidence threshold"
    )
    methods_tried: list[ExtractionMethod] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class DocumentMetadata(BaseModel):
    source: str = Field(description="Path, URL or a label for in-memory input")
    file_name: str | None = None
    file_type: FileType | str = Field(
        description="Built-in FileType, or the name of a custom registered type"
    )

    @field_validator("file_type", mode="before")
    @classmethod
    def _builtin_type(cls, v: Any) -> Any:
        try:
            return FileType(v)
        except ValueError:
            return v

    mime_type: str | None = None
    size_bytes: int | None = None
    sha256: str | None = None
    title: str | None = None
    author: str | None = None
    subject: str | None = None
    keywords: list[str] = Field(default_factory=list)
    language: str | None = None
    created_at: datetime | None = None
    modified_at: datetime | None = None
    page_count: int | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class ExtractionStats(BaseModel):
    pages_native: int = 0
    pages_ocr: int = 0
    pages_llm: int = 0
    llm_calls: int = 0
    llm_input_tokens: int = 0
    llm_output_tokens: int = 0
    duration_seconds: float = 0.0


class Document(BaseModel):
    """Final extraction result, ready for chunking / embedding."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    text: str = Field(description="Clean plain text of the whole document")
    markdown: str = Field(description="Markdown rendering of the whole document")
    metadata: DocumentMetadata
    pages: list[PageResult] = Field(default_factory=list)
    elements: list[DocumentElement] = Field(default_factory=list)
    tables: list[Table] = Field(default_factory=list)
    confidence: float = Field(
        ge=0.0, le=1.0, description="Character-weighted mean confidence over all pages"
    )
    methods_used: list[ExtractionMethod] = Field(default_factory=list)
    stats: ExtractionStats = Field(default_factory=ExtractionStats)
    warnings: list[str] = Field(default_factory=list)
    extracted_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @computed_field  # type: ignore[prop-decorator]
    @property
    def char_count(self) -> int:
        return len(self.text)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def word_count(self) -> int:
        return len(self.text.split())

    def pages_below(self, threshold: float) -> list[PageResult]:
        return [p for p in self.pages if p.confidence < threshold]

    def content(self, fmt: str = "markdown") -> str:
        return self.markdown if fmt == "markdown" else self.text
