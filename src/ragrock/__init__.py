"""ragrock - PDF / DOCX / HTML / XML -> clean markdown + text for RAG pipelines."""

from .config import ExtractionConfig, LLMConfig, LLMMode, OCRConfig, PDFStrategy
from .extractor import DocumentExtractor, UnsupportedFileType
from .llm import (
    AnthropicVisionClient,
    CallableVisionClient,
    LLMResult,
    OpenAICompatibleVisionClient,
    VisionLLMClient,
)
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
    "DocumentExtractor",
    "UnsupportedFileType",
    "ExtractionConfig",
    "OCRConfig",
    "LLMConfig",
    "LLMMode",
    "PDFStrategy",
    "VisionLLMClient",
    "AnthropicVisionClient",
    "OpenAICompatibleVisionClient",
    "CallableVisionClient",
    "LLMResult",
    "Document",
    "DocumentElement",
    "DocumentMetadata",
    "PageResult",
    "Table",
    "BoundingBox",
    "ElementType",
    "ExtractionMethod",
    "ExtractionStats",
    "FileType",
]

__version__ = "0.1.0"
