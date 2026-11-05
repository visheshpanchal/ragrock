"""ragrock - PDF / DOCX / HTML / XML -> clean markdown + text for RAG pipelines."""

from .config import ExtractionConfig, LLMConfig, LLMMode, OCRConfig, PDFStrategy
from .extractor import DocumentExtractor, UnsupportedFileType
from .llm import (
    CallableVisionClient,
    LLMResult,
    OpenRouterVisionClient,
    VisionLLMClient,
)
from .log import disable_logging, setup_logging, to_std_logging
from .models import (
    BoundingBox,
    Document,
    DocumentElement,
    DocumentMetadata,
    ElementType,
    ExtractionMethod,
    ExtractionStats,
    FileType,
    PageResult,
    Table,
)

__all__ = [
    "BoundingBox",
    "CallableVisionClient",
    "Document",
    "DocumentElement",
    "DocumentExtractor",
    "DocumentMetadata",
    "ElementType",
    "ExtractionConfig",
    "ExtractionMethod",
    "ExtractionStats",
    "FileType",
    "LLMConfig",
    "LLMMode",
    "LLMResult",
    "OCRConfig",
    "OpenRouterVisionClient",
    "PDFStrategy",
    "PageResult",
    "Table",
    "UnsupportedFileType",
    "VisionLLMClient",
    "disable_logging",
    "setup_logging",
    "to_std_logging",
]

__version__ = "0.1.0"
