"""Detect stage: work out the file type and build metadata."""

from __future__ import annotations

from ..extractors.registry import (
    EXT_MAP,
    ExtractorRegistry,
    UnsupportedFileType,
    as_file_type,
    detect_type,
    type_key,
)
from ..log import logger
from ..models import DocumentMetadata
from ..utils import sha256_bytes
from .job import ExtractionJob
from .stage import SyncStage

__all__ = ["EXT_MAP", "DetectStage", "UnsupportedFileType", "detect_type"]


class DetectStage(SyncStage):
    """Set the job's :class:`DocumentMetadata` (file type, size, sha256).

    Args:
        registry: Used to detect custom types. ``None`` = built-in types only.
        **kwargs: Passed to :class:`~ragrock.stage.Stage`.
    """

    def __init__(self, registry: ExtractorRegistry | None = None, **kwargs) -> None:
        super().__init__(**kwargs)
        self.registry = registry

    def process(self, job: ExtractionJob) -> ExtractionJob:
        if job.file_type:
            ftype = as_file_type(job.file_type)
        elif self.registry is not None:
            ftype = self.registry.detect(job.data, job.file_name)
        else:
            ftype = detect_type(job.data, job.file_name)
        job.metadata = DocumentMetadata(
            source=job.label,
            file_name=job.file_name,
            file_type=ftype,
            size_bytes=len(job.data),
            sha256=sha256_bytes(job.data),
            extra=dict(job.extra_metadata or {}),
        )
        logger.debug("{}: type {}", job.label, type_key(job.metadata.file_type))
        return job

    def metrics(self, job: ExtractionJob, out: ExtractionJob) -> dict:
        return {"file_type": type_key(out.metadata.file_type), "bytes": out.metadata.size_bytes}
