"""Configuration that controls which extraction methods are used and when."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class PDFStrategy(str, Enum):
    AUTO = "auto"  # native text -> OCR if page has no/little text -> LLM if OCR confidence low
    NATIVE = "native"  # text layer only (fastest, no OCR/LLM)
    OCR = "ocr"  # force OCR on every page (LLM fallback still applies if enabled)
    LLM = "llm"  # send every page image to the vision LLM
    OCR_ONLY = "ocr_only"  # force OCR, never call the LLM


class LLMMode(str, Enum):
    OFF = "off"  # never call the LLM
    FALLBACK = "fallback"  # only when OCR confidence < llm_confidence_threshold
    ALWAYS_FOR_SCANNED = "always_for_scanned"  # every page that needed OCR goes to the LLM
    ALWAYS = "always"  # every PDF page goes to the LLM


class OCRConfig(BaseModel):
    languages: str = Field(default="eng", description="Tesseract language codes, e.g. 'eng+hin'")
    dpi: int = Field(default=300, ge=72, le=600)
    psm: int = Field(default=3, description="Tesseract page segmentation mode")
    oem: int = Field(default=3, description="Tesseract OCR engine mode")
    tesseract_cmd: Optional[str] = None
    min_word_confidence: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Drop OCR words below this confidence (0 keeps everything)",
    )
    low_word_confidence: float = Field(
        default=0.6, ge=0.0, le=1.0, description="Words below this count as low-confidence"
    )
    preprocess: bool = Field(default=True, description="Grayscale + autocontrast before OCR")


class LLMConfig(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    mode: LLMMode = LLMMode.FALLBACK
    client: Optional[Any] = Field(
        default=None, description="An object implementing ragrock.llm.VisionLLMClient"
    )
    confidence_threshold: float = Field(
        default=0.75,
        ge=0.0,
        le=1.0,
        description="OCR page confidence below this triggers the LLM in FALLBACK mode",
    )
    dpi: int = Field(
        default=200, ge=72, le=400, description="Render DPI for page images sent to LLM"
    )
    max_pages: Optional[int] = Field(
        default=None, description="Cap LLM calls per document (cost control)"
    )
    max_workers: int = Field(default=4, ge=1, description="Parallel LLM calls")
    selection: Literal["prefer_llm", "highest_confidence"] = Field(
        default="prefer_llm",
        description=(
            "prefer_llm: use the LLM result unless its confidence < min_llm_confidence. "
            "highest_confidence: keep whichever of OCR / LLM reports the higher confidence."
        ),
    )
    min_llm_confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    prompt: Optional[str] = Field(
        default=None, description="Override the default transcription prompt"
    )


class ExtractionConfig(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    pdf_strategy: PDFStrategy = PDFStrategy.AUTO
    pdf_password: Optional[str] = None
    min_native_chars_per_page: int = Field(
        default=50, description="Fewer native characters than this -> page treated as scanned"
    )
    ocr_if_image_coverage_above: float = Field(
        default=0.6,
        ge=0.0,
        le=1.0,
        description="Also OCR a page with a text layer if images cover more than this fraction of it",
    )
    extract_tables: bool = True
    detect_headings: bool = True
    remove_headers_footers: bool = Field(
        default=True, description="Drop lines repeated at the top/bottom of most PDF pages"
    )
    include_page_markers: bool = Field(
        default=False, description="Insert <!-- page N --> comments between pages in markdown"
    )
    page_separator: str = "\n\n"
    html_remove_tags: list[str] = Field(
        default_factory=lambda: [
            "script",
            "style",
            "noscript",
            "nav",
            "footer",
            "header",
            "aside",
            "form",
            "iframe",
            "svg",
        ]
    )
    html_keep_links: bool = False
    xml_text_only: bool = Field(
        default=False, description="XML: emit only text nodes without element-name headings"
    )
    ocr: OCRConfig = Field(default_factory=OCRConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
