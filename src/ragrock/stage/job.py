"""The item that flows through the extraction stages."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import BinaryIO, Union

from ..models import Document, DocumentMetadata, FileType

Source = Union[str, os.PathLike, bytes, BinaryIO]  # noqa: UP007


@dataclass
class ExtractionJob:
    """One document moving through the extraction stages.

    Attributes:
        source: Original path, bytes or file object.
        index: Position in the input, used to restore order.
        file_type: Forced file type, or ``None`` to detect it.
        file_name: Name override used for type detection and metadata.
        extra_metadata: Copied into ``DocumentMetadata.extra``.
        data: Raw bytes, filled by :class:`~ragrock.stage.LoadStage`.
        label: Source label for metadata, filled by :class:`~ragrock.stage.LoadStage`.
        metadata: Filled by :class:`~ragrock.stage.DetectStage`.
        document: Filled by :class:`~ragrock.stage.ExtractStage`.
    """

    source: Source
    index: int = 0
    file_type: FileType | str | None = None
    file_name: str | None = None
    extra_metadata: dict | None = None
    data: bytes = b""
    label: str = ""
    metadata: DocumentMetadata | None = None
    document: Document | None = None

