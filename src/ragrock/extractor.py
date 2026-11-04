"""Main entry point: :class:`DocumentExtractor`."""

from __future__ import annotations

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import BinaryIO, Iterable, Optional, Union

from .config import ExtractionConfig
from .extractors.base import BaseExtractor
from .extractors.docx import DOCXExtractor
from .extractors.html import HTMLExtractor
from .extractors.pdf import PDFExtractor
from .extractors.xml import XMLExtractor
from .models import Document, DocumentMetadata, FileType
from .utils import sha256_bytes

logger = logging.getLogger("ragrock")

Source = Union[str, os.PathLike, bytes, BinaryIO]

_EXT_MAP: dict[str, FileType] = {
    ".pdf": FileType.PDF,
    ".docx": FileType.DOCX,
    ".docm": FileType.DOCX,
    ".html": FileType.HTML,
    ".htm": FileType.HTML,
    ".xhtml": FileType.HTML,
    ".xml": FileType.XML,
}


class UnsupportedFileType(ValueError):
    pass


class DocumentExtractor:
    """Extract PDF / DOCX / HTML / XML into a :class:`Document` (text + markdown + metadata).

    Example::

        from ragrock import DocumentExtractor, ExtractionConfig, LLMConfig, LLMMode
        from ragrock.llm import AnthropicVisionClient

        cfg = ExtractionConfig(llm=LLMConfig(mode=LLMMode.FALLBACK, client=AnthropicVisionClient()))
        doc = DocumentExtractor(cfg).extract("scan.pdf")
        print(doc.confidence, doc.markdown[:500])
    """

    def __init__(self, config: Optional[ExtractionConfig] = None) -> None:
        self.config = config or ExtractionConfig()
        self._extractors: dict[FileType, BaseExtractor] = {
            FileType.PDF: PDFExtractor(self.config),
            FileType.DOCX: DOCXExtractor(self.config),
            FileType.HTML: HTMLExtractor(self.config),
            FileType.XML: XMLExtractor(self.config),
        }

    # ------------------------------------------------------------------ public
    def register(self, file_type: FileType, extractor: BaseExtractor) -> None:
        """Swap in a custom extractor for a file type."""
        self._extractors[file_type] = extractor

    def extract(
        self,
        source: Source,
        file_type: Optional[Union[FileType, str]] = None,
        file_name: Optional[str] = None,
        extra_metadata: Optional[dict] = None,
    ) -> Document:
        """Extract one document from a path, raw bytes or a binary file object."""
        data, src_label, name = self._read(source, file_name)
        ftype = FileType(file_type) if file_type else self.detect_type(data, name)
        metadata = DocumentMetadata(
            source=src_label,
            file_name=name,
            file_type=ftype,
            size_bytes=len(data),
            sha256=sha256_bytes(data),
            extra=dict(extra_metadata or {}),
        )
        logger.info("extracting %s as %s", src_label, ftype.value)
        return self._extractors[ftype].extract(data, metadata)

    def extract_many(
        self,
        sources: Iterable[Source],
        max_workers: int = 4,
        skip_errors: bool = True,
    ) -> list[Document]:
        """Extract several documents in parallel threads (order is preserved)."""
        sources = list(sources)

        def run(src: Source) -> Optional[Document]:
            try:
                return self.extract(src)
            except Exception:  # noqa: BLE001
                if not skip_errors:
                    raise
                logger.exception(
                    "failed to extract %r", src if not isinstance(src, bytes) else "<bytes>"
                )
                return None

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            results = list(pool.map(run, sources))
        return [d for d in results if d is not None]

    def extract_directory(
        self, directory: Union[str, os.PathLike], recursive: bool = True, **kwargs
    ) -> list[Document]:
        root = Path(directory)
        pattern = "**/*" if recursive else "*"
        files = sorted(
            p for p in root.glob(pattern) if p.is_file() and p.suffix.lower() in _EXT_MAP
        )
        return self.extract_many(files, **kwargs)

    # ----------------------------------------------------------------- helpers
    @staticmethod
    def detect_type(data: bytes, file_name: Optional[str] = None) -> FileType:
        if file_name:
            ext = Path(file_name).suffix.lower()
            if ext in _EXT_MAP:
                return _EXT_MAP[ext]
        head = data[:2048].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
        if head.startswith(b"%pdf") or b"%pdf-" in data[:1024].lower():
            return FileType.PDF
        if data[:2] == b"PK" and b"word/" in data[:65536]:
            return FileType.DOCX
        if head.startswith(b"<!doctype html") or b"<html" in head:
            return FileType.HTML
        if head.startswith(b"<?xml") or head.startswith(b"<"):
            return FileType.XML
        raise UnsupportedFileType(f"cannot detect file type for {file_name or '<bytes>'}")

    @staticmethod
    def _read(source: Source, file_name: Optional[str]) -> tuple[bytes, str, Optional[str]]:
        if isinstance(source, (bytes, bytearray)):
            return bytes(source), file_name or "<bytes>", file_name
        if isinstance(source, (str, os.PathLike)):
            path = Path(source)
            return path.read_bytes(), str(path.resolve()), file_name or path.name
        if hasattr(source, "read"):
            data = source.read()
            name = file_name or (Path(getattr(source, "name", "")).name or None)
            return data, getattr(source, "name", None) or name or "<stream>", name
        raise TypeError(f"unsupported source type: {type(source)!r}")
