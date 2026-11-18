"""Extract stage: run the format-specific extractor on the raw bytes."""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import time
from collections.abc import Mapping
from concurrent.futures import Executor
from typing import TYPE_CHECKING

from ..extractors.base import BaseExtractor
from ..extractors.registry import ExtractorRegistry, type_key
from ..log import logger
from ..models import Document
from .job import ExtractionJob
from .stage import AsyncStage, ParallelStage, SyncStage

if TYPE_CHECKING:
    from ..pipeline import _Context


def is_async_extractor(extractor: object) -> bool:
    """``True`` if ``extractor`` has a coroutine ``aextract(data, metadata)`` method."""
    return inspect.iscoroutinefunction(getattr(extractor, "aextract", None))


class _ExtractMixin:
    def __init__(
        self, extractors: ExtractorRegistry | Mapping[str, BaseExtractor], **kwargs
    ) -> None:
        super().__init__(**kwargs)
        self.extractors = extractors

    def _extractor_for(self, job: ExtractionJob) -> BaseExtractor:
        logger.debug("{}: extracting as {}", job.label, type_key(job.metadata.file_type))
        return self.extractors[job.metadata.file_type]

    @staticmethod
    def _finish(job: ExtractionJob, doc: Document, t0: float) -> ExtractionJob:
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

    def metrics(self, job: ExtractionJob, out: ExtractionJob) -> dict:
        """Document stats for evaluation: pages, chars, words, confidence, warnings."""
        doc = out.document
        return {
            "file_type": type_key(doc.metadata.file_type),
            "pages": len(doc.pages),
            "chars": len(doc.text),
            "words": doc.word_count,
            "confidence": doc.confidence,
            "warnings": len(doc.warnings),
        }

    def process(self, job: ExtractionJob) -> ExtractionJob:
        extractor = self._extractor_for(job)
        t0 = time.perf_counter()
        doc = extractor.extract(job.data, job.metadata)
        return self._finish(job, doc, t0)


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


class AsyncExtractStage(_ExtractMixin, AsyncStage):
    """Await async extractors on the event loop; run sync ones in the thread pool.

    Async extractors (:class:`~ragrock.extractors.base.AsyncBaseExtractor`, an
    ``async def`` function, or anything with a coroutine ``aextract()``) are
    awaited directly, so ``workers=50`` means 50 documents waiting on a remote
    OCR / LLM service with no thread each. Sync extractors (the built-in PDF,
    DOCX, HTML and XML ones) run in the pipeline's thread pool exactly like
    :class:`ExtractStage`, so they never block the event loop. One registry can
    mix both kinds.

    Args:
        extractors: An :class:`ExtractorRegistry` (or mapping) of file type -> extractor.
        **kwargs: Passed to :class:`~ragrock.stage.Stage` (``name``, ``workers``).
    """

    async def _extract(self, job: ExtractionJob, threads: Executor | None) -> ExtractionJob:
        extractor = self._extractor_for(job)
        t0 = time.perf_counter()
        if is_async_extractor(extractor):
            doc = await extractor.aextract(job.data, job.metadata)
        else:
            loop = asyncio.get_running_loop()
            run = contextvars.copy_context().run  # keep record() working in the thread
            doc = await loop.run_in_executor(
                threads, run, extractor.extract, job.data, job.metadata
            )
        return self._finish(job, doc, t0)

    async def process(self, job: ExtractionJob) -> ExtractionJob:
        """Extract one job outside a pipeline; sync extractors use the default executor."""
        return await self._extract(job, None)

    async def _execute(self, job: ExtractionJob, ctx: _Context) -> ExtractionJob:
        # Inside a pipeline, sync extractors share the pipeline's thread pool.
        return await self._extract(job, ctx.threads)
