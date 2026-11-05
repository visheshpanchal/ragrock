"""Extract stage: run the format-specific extractor on the raw bytes."""

from __future__ import annotations

import time
from collections.abc import Mapping

from ..extractors.base import BaseExtractor
from ..extractors.registry import ExtractorRegistry, type_key
from ..log import logger
from .job import ExtractionJob
from .stage import ParallelStage, SyncStage


class _ExtractMixin:
    def __init__(
        self, extractors: ExtractorRegistry | Mapping[str, BaseExtractor], **kwargs
    ) -> None:
        super().__init__(**kwargs)
        self.extractors = extractors

    def process(self, job: ExtractionJob) -> ExtractionJob:
        ftype = type_key(job.metadata.file_type)
        logger.debug("{}: extracting as {}", job.label, ftype)
        t0 = time.perf_counter()
        doc = self.extractors[job.metadata.file_type].extract(job.data, job.metadata)
        logger.debug(
            "{}: {} pages, {} chars, confidence {:.2f}, methods {} in {:.2f}s",
            job.label,
            len(doc.pages),
            len(doc.text),
            doc.confidence,
            [m.value for m in doc.methods_used],
            time.perf_counter() - t0,
        )
        if doc.warnings:
            logger.warning(
                "{}: {} warning(s), first: {}", job.label, len(doc.warnings), doc.warnings[0]
            )
        job.document = doc
        job.data = b""  # no need to carry (or pickle back) the raw bytes
        return job


class ExtractStage(_ExtractMixin, SyncStage):
    """Run the format extractor in a thread. Safe with any LLM client.

    Args:
        extractors: An :class:`ExtractorRegistry` (or mapping) of file type -> extractor.
        **kwargs: Passed to :class:`~ragrock.stage.Stage` (``name``, ``workers``).
    """


class ParallelExtractStage(_ExtractMixin, ParallelStage):
    """Run the format extractor in a worker process.

    Best for pure-Python extractors (HTML, XML, custom). For PDFs prefer
    :class:`ExtractStage`: PyMuPDF already releases the GIL. The registry,
    config, LLM client and any extract functions must be picklable.
    """
