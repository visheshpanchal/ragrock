"""Load stage: read a source into raw bytes."""

from __future__ import annotations

import os
from pathlib import Path

from ..log import logger
from .job import ExtractionJob, Source
from .stage import SyncStage


def read_source(source: Source, file_name: str | None = None) -> tuple[bytes, str, str | None]:
    """Read a path, bytes or binary stream.

    Args:
        source: Path, ``bytes``/``bytearray`` or object with ``read()``.
        file_name: Name override.

    Returns:
        ``(data, source_label, file_name)``.

    Raises:
        TypeError: If the source type is not supported.
    """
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


class LoadStage(SyncStage):
    """Read the job's source (path, bytes or stream) into raw bytes."""

    def process(self, job: ExtractionJob) -> ExtractionJob:
        job.data, job.label, job.file_name = read_source(job.source, job.file_name)
        logger.debug("{}: loaded {} bytes", job.label, len(job.data))
        return job

    def metrics(self, job: ExtractionJob, out: ExtractionJob) -> dict:
        return {"bytes": len(out.data)}
