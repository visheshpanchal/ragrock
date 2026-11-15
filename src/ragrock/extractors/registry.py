"""Registry that maps file types to extractors, including user-defined types."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Iterable
from enum import Enum
from pathlib import Path
from typing import Union

from ..config import ExtractionConfig
from ..log import logger
from ..models import Document, DocumentMetadata, FileType
from .base import AsyncBaseExtractor, BaseExtractor

ExtractFn = Callable[[bytes, DocumentMetadata], Document]
"""Plain function extractor: ``(data, metadata) -> Document``."""

AsyncExtractFn = Callable[[bytes, DocumentMetadata], Awaitable[Document]]
"""Coroutine function extractor: ``async (data, metadata) -> Document``."""

Detector = Callable[[bytes, str | None], bool]
"""Content sniffer: ``(data, file_name) -> True`` if the bytes are this type."""

ExtractorLike = Union[BaseExtractor, type[BaseExtractor], ExtractFn, AsyncExtractFn]

EXT_MAP: dict[str, FileType] = {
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


def type_key(file_type: FileType | str) -> str:
    """Normalise a file type to its lowercase string key (``FileType.PDF`` -> ``"pdf"``)."""
    return file_type.value if isinstance(file_type, Enum) else str(file_type).lower()


def as_file_type(file_type: FileType | str) -> FileType | str:
    """Return the :class:`FileType` member for built-in types, else the string key."""
    key = type_key(file_type)
    try:
        return FileType(key)
    except ValueError:
        return key


def detect_type(data: bytes, file_name: str | None = None) -> FileType:
    """Detect a built-in file type from the extension, falling back to the content.

    Args:
        data: Raw file bytes.
        file_name: Optional name whose extension is checked first.

    Returns:
        The detected :class:`FileType`.

    Raises:
        UnsupportedFileType: If neither the name nor the content matches.
    """
    if file_name:
        ext = Path(file_name).suffix.lower()
        if ext in EXT_MAP:
            return EXT_MAP[ext]
    head = data[:2048].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if head.startswith(b"%pdf") or b"%pdf-" in data[:1024].lower():
        return FileType.PDF
    if data[:2] == b"PK" and b"word/" in data[:65536]:
        return FileType.DOCX
    if head.startswith(b"<!doctype html") or b"<html" in head:
        return FileType.HTML
    if head.startswith((b"<?xml", b"<")):
        return FileType.XML
    raise UnsupportedFileType(f"cannot detect file type for {file_name or '<bytes>'}")


class FunctionExtractor(BaseExtractor):
    """Adapt a plain ``(data, metadata) -> Document`` function to :class:`BaseExtractor`.

    Args:
        fn: The extract function. Must be a top-level function for parallel stages.
        config: Extraction config (available to ``fn`` via ``self.config`` only if needed).
    """

    def __init__(self, fn: ExtractFn, config: ExtractionConfig | None = None) -> None:
        super().__init__(config)
        self.fn = fn

    def extract(self, data: bytes, metadata: DocumentMetadata) -> Document:
        return self.fn(data, metadata)


class AsyncFunctionExtractor(AsyncBaseExtractor):
    """Adapt an ``async (data, metadata) -> Document`` function to :class:`AsyncBaseExtractor`.

    Args:
        fn: The coroutine function. Must be top-level for parallel stages.
        config: Extraction config.
    """

    def __init__(self, fn: AsyncExtractFn, config: ExtractionConfig | None = None) -> None:
        super().__init__(config)
        self.fn = fn

    async def aextract(self, data: bytes, metadata: DocumentMetadata) -> Document:
        return await self.fn(data, metadata)


class ExtractorRegistry:
    """File type -> extractor, plus how to recognise each type.

    Detection order: registered detectors (highest ``priority`` first), then
    registered extensions, then the built-in rules in :func:`detect_type`.
    A detector lets a specialised type (e.g. XBRL) claim files that would
    otherwise match a generic one (``.xml``).

    Args:
        config: Passed to extractor classes registered without an instance.
    """

    def __init__(self, config: ExtractionConfig | None = None) -> None:
        self.config = config or ExtractionConfig()
        self._extractors: dict[str, BaseExtractor] = {}
        self._extensions: dict[str, str] = {}
        self._detectors: list[tuple[int, str, Detector]] = []

    @classmethod
    def default(cls, config: ExtractionConfig | None = None) -> ExtractorRegistry:
        """Registry with the built-in PDF / DOCX / HTML / XML extractors."""
        from .docx import DOCXExtractor
        from .html import HTMLExtractor
        from .pdf import PDFExtractor
        from .xml import XMLExtractor

        reg = cls(config)
        for ftype, ext_cls in (
            (FileType.PDF, PDFExtractor),
            (FileType.DOCX, DOCXExtractor),
            (FileType.HTML, HTMLExtractor),
            (FileType.XML, XMLExtractor),
        ):
            reg.register(ftype, ext_cls)
        return reg

    def register(
        self,
        file_type: FileType | str,
        extractor: ExtractorLike,
        *,
        extensions: Iterable[str] = (),
        detector: Detector | None = None,
        priority: int = 0,
    ) -> None:
        """Add or replace the extractor for a file type.

        Args:
            file_type: Built-in :class:`FileType` or any new name, e.g. ``"xbrl"``.
            extractor: Extractor instance, extractor class (built with this
                registry's config) or a ``(data, metadata) -> Document`` function,
                sync or ``async``.
            extensions: File extensions that map to this type, e.g. ``[".ts"]``.
            detector: Content sniffer, checked before extensions.
            priority: Detectors with higher priority run first.
        """
        key = type_key(file_type)
        if isinstance(extractor, type) and issubclass(extractor, BaseExtractor):
            extractor = extractor(self.config)
        elif not isinstance(extractor, BaseExtractor):
            if not callable(extractor):
                raise TypeError(f"{extractor!r} is not an extractor or a function")
            wrapper = (
                AsyncFunctionExtractor
                if inspect.iscoroutinefunction(extractor)
                else FunctionExtractor
            )
            extractor = wrapper(extractor, self.config)
        self._extractors[key] = extractor
        logger.debug("registered {} -> {}", key, type(extractor).__name__)
        for ext in extensions:
            self._extensions[ext.lower() if ext.startswith(".") else f".{ext.lower()}"] = key
        if detector is not None:
            self._detectors = [d for d in self._detectors if d[1] != key]
            self._detectors.append((priority, key, detector))
            self._detectors.sort(key=lambda d: -d[0])

    def __getitem__(self, file_type: FileType | str) -> BaseExtractor:
        try:
            return self._extractors[type_key(file_type)]
        except KeyError:
            raise UnsupportedFileType(f"no extractor registered for {file_type!r}") from None

    def __contains__(self, file_type: object) -> bool:
        return isinstance(file_type, (str, Enum)) and type_key(file_type) in self._extractors

    @property
    def types(self) -> list[str]:
        """Registered file type keys."""
        return list(self._extractors)

    @property
    def extensions(self) -> set[str]:
        """Every extension this registry can extract (built-in + registered)."""
        return {e for e, t in EXT_MAP.items() if t.value in self._extractors} | set(
            self._extensions
        )

    def detect(self, data: bytes, file_name: str | None = None) -> FileType | str:
        """Detect the file type of ``data``.

        Args:
            data: Raw file bytes.
            file_name: Optional name used for extension matching.

        Returns:
            A :class:`FileType` for built-in types, else the registered string key.

        Raises:
            UnsupportedFileType: If nothing matches.
        """
        for _, key, detector in self._detectors:
            if detector(data, file_name):
                logger.debug("{}: matched detector for {}", file_name or "<bytes>", key)
                return as_file_type(key)
        if file_name:
            key = self._extensions.get(Path(file_name).suffix.lower())
            if key:
                return as_file_type(key)
        return detect_type(data, file_name)
