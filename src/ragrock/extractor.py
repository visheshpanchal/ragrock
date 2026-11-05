"""Main entry point: :class:`DocumentExtractor`."""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

from .config import ExtractionConfig
from .extractors.registry import Detector, ExtractorLike, ExtractorRegistry
from .log import logger
from .models import Document, FileType
from .pipeline import Pipeline
from .stage import (
    CleanStage,
    DetectStage,
    ExtractionJob,
    ExtractStage,
    Failed,
    LoadStage,
    ParallelExtractStage,
    Source,
    Stage,
    UnsupportedFileType,
    detect_type,
)

__all__ = ["DocumentExtractor", "UnsupportedFileType"]


class DocumentExtractor:
    """Extract PDF / DOCX / HTML / XML (or any registered type) into a :class:`Document`.

    Work is split into stages: :class:`LoadStage` -> :class:`DetectStage` ->
    :class:`ExtractStage` (-> :class:`CleanStage` if ``clean`` is given).
    ``extract()`` runs them in order; ``extract_many()`` streams many sources
    through a :class:`~ragrock.pipeline.Pipeline`.

    Args:
        config: Extraction settings.
        clean: Optional clean stage appended after extraction.

    Example::

        from ragrock import DocumentExtractor, ExtractionConfig, LLMConfig, LLMMode
        from ragrock.llm import OpenRouterVisionClient

        cfg = ExtractionConfig(llm=LLMConfig(mode=LLMMode.FALLBACK, client=OpenRouterVisionClient()))
        doc = DocumentExtractor(cfg).extract("scan.pdf")
        print(doc.confidence, doc.markdown[:500])
    """

    def __init__(
        self, config: ExtractionConfig | None = None, clean: CleanStage | None = None
    ) -> None:
        self.config = config or ExtractionConfig()
        self.registry = ExtractorRegistry.default(self.config)
        self.clean = clean

    # ------------------------------------------------------------------ public
    @property
    def extractors(self) -> ExtractorRegistry:
        """Alias of :attr:`registry`, for building your own stages."""
        return self.registry

    def register(
        self,
        file_type: FileType | str,
        extractor: ExtractorLike,
        *,
        extensions: Iterable[str] = (),
        detector: Detector | None = None,
        priority: int = 0,
    ) -> None:
        """Add a new file type or replace a built-in one.

        Args:
            file_type: Built-in :class:`FileType` or any new name, e.g. ``"xbrl"``.
            extractor: Extractor instance, extractor class or a
                ``(data, metadata) -> Document`` function.
            extensions: File extensions for this type, e.g. ``[".ts", ".mp4"]``.
            detector: ``(data, file_name) -> bool`` content sniffer, checked first.
            priority: Higher-priority detectors run first.

        Example::

            ex.register("video", transcribe, extensions=[".ts", ".mp4"])
            ex.register("xbrl", XBRLExtractor, detector=is_xbrl)
        """
        self.registry.register(
            file_type, extractor, extensions=extensions, detector=detector, priority=priority
        )

    def stages(self, max_workers: int = 4, parallel: bool = False) -> list[Stage]:
        """Build the extraction stages.

        Args:
            max_workers: Concurrent documents in the load and extract stages.
            parallel: Use processes instead of threads for extraction.

        Returns:
            Stages ready to pass to :class:`~ragrock.pipeline.Pipeline`, optionally
            followed by your own (chunking, embedding, ...).
        """
        extract_cls = ParallelExtractStage if parallel else ExtractStage
        stages: list[Stage] = [
            LoadStage(workers=max_workers),
            DetectStage(self.registry),
            extract_cls(self.registry, workers=max_workers),
        ]
        if self.clean is not None:
            stages.append(self.clean)
        return stages

    def extract(
        self,
        source: Source,
        file_type: FileType | str | None = None,
        file_name: str | None = None,
        extra_metadata: dict | None = None,
    ) -> Document:
        """Extract one document from a path, raw bytes or a binary file object."""
        job = ExtractionJob(source, 0, file_type, file_name, extra_metadata)
        for stage in self.stages(max_workers=1):
            job = stage.process(job)
        return job.document

    def _pipeline(
        self, sources: Iterable[Source], max_workers: int, parallel: bool
    ) -> tuple[Pipeline, Iterable[ExtractionJob]]:
        jobs = (ExtractionJob(src, i) for i, src in enumerate(sources))
        return Pipeline(*self.stages(max_workers, parallel), threads=max_workers * 2), jobs

    @staticmethod
    def _keep(out: ExtractionJob | Failed, skip_errors: bool) -> bool:
        if not isinstance(out, Failed):
            return True
        if not skip_errors:
            raise out.error
        src = out.item.source
        logger.opt(exception=out.error).error(
            "failed to extract {!r}", src if not isinstance(src, bytes) else "<bytes>"
        )
        return False

    async def aextract_many(
        self,
        sources: Iterable[Source],
        max_workers: int = 4,
        skip_errors: bool = True,
        parallel: bool = False,
    ) -> list[Document]:
        """Async version of :meth:`extract_many`."""
        pipe, jobs = self._pipeline(sources, max_workers, parallel)
        done = [out async for out in pipe.run(jobs) if self._keep(out, skip_errors)]
        return [j.document for j in sorted(done, key=lambda j: j.index)]

    def extract_many(
        self,
        sources: Iterable[Source],
        max_workers: int = 4,
        skip_errors: bool = True,
        parallel: bool = False,
    ) -> list[Document]:
        """Extract several documents concurrently (order is preserved).

        Works from plain scripts and inside a running event loop (Jupyter).

        Args:
            sources: Paths, bytes or binary file objects.
            max_workers: Documents processed at the same time.
            skip_errors: Log and drop failures instead of raising the first one.
            parallel: Extract in worker processes instead of threads.

        Returns:
            Documents in input order.
        """
        pipe, jobs = self._pipeline(sources, max_workers, parallel)
        done = [out for out in pipe.run_sync(jobs) if self._keep(out, skip_errors)]
        return [j.document for j in sorted(done, key=lambda j: j.index)]

    def extract_directory(
        self, directory: str | os.PathLike, recursive: bool = True, **kwargs
    ) -> list[Document]:
        """Extract every supported file under ``directory`` (sorted by path)."""
        root = Path(directory)
        pattern = "**/*" if recursive else "*"
        exts = self.registry.extensions
        files = sorted(p for p in root.glob(pattern) if p.is_file() and p.suffix.lower() in exts)
        return self.extract_many(files, **kwargs)

    detect_type = staticmethod(detect_type)  # built-in types only; see registry.detect()
