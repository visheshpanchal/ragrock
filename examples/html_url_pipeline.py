"""Fetch HTML pages from URLs and extract them with a ragrock Pipeline.

Shows all three stage types working together:

    FetchStage (SyncStage)       download the URL in a thread (blocking I/O)
    DetectStage (SyncStage)      detect file type + build metadata
    ParallelExtractStage         parse HTML in worker processes (CPU-bound)
    PreviewStage (AsyncStage)    async step on the event loop (stand-in for embedding / DB calls)

Run:
    python examples/html_url_pipeline.py
"""

from __future__ import annotations

import asyncio
import urllib.request

from ragrock import DocumentExtractor
from ragrock.pipeline import Pipeline
from ragrock.stage import (
    AsyncStage,
    DetectStage,
    ExtractionJob,
    Failed,
    ParallelExtractStage,
    SyncStage,
    read_source,
)

URLS = [
    "https://en.wikipedia.org/wiki/Retrieval-augmented_generation",
    "https://docs.python.org/3/library/asyncio.html",
    "https://peps.python.org/pep-0008/",
]


class FetchStage(SyncStage):
    """Download ``http(s)://`` sources; anything else is read like :class:`LoadStage`.

    Args:
        timeout: Request timeout in seconds.
        **kwargs: Passed to :class:`~ragrock.stage.Stage`.
    """

    def __init__(self, timeout: float = 20, **kwargs):
        super().__init__(**kwargs)
        self.timeout = timeout

    def process(self, job: ExtractionJob) -> ExtractionJob:
        src = job.source
        if isinstance(src, str) and src.startswith(("http://", "https://")):
            req = urllib.request.Request(src, headers={"User-Agent": "ragrock-example/0.1"})
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                job.data = resp.read()
            job.label = src
            job.file_type = job.file_type or "html"  # URLs have no file extension
        else:
            job.data, job.label, job.file_name = read_source(src, job.file_name)
        return job


class PreviewStage(AsyncStage):
    """Summarise each extracted document."""

    async def process(self, job: ExtractionJob) -> dict:
        doc = job.document
        return {
            "url": job.label,
            "title": doc.metadata.title,
            "words": doc.word_count,
            "headings": sum(e.type.value == "heading" for e in doc.elements),
            "preview": doc.text[:120].replace("\n", " "),
        }


async def main() -> None:
    extractor = DocumentExtractor()
    pipe = Pipeline(
        FetchStage(workers=4),
        DetectStage(extractor.registry),
        ParallelExtractStage(extractor.registry, workers=2),
        PreviewStage(),
        processes=2,
    )
    jobs = (ExtractionJob(url, i) for i, url in enumerate(URLS))

    async for out in pipe.run(jobs):
        if isinstance(out, Failed):
            print(f"FAILED in {out.stage}: {out.item.source} -> {out.error!r}\n")
            continue
        print(f"{out['title']}\n  {out['url']}")
        print(f"  {out['words']} words, {out['headings']} headings")
        print(f"  {out['preview']}...\n")

    print(pipe.report())


if __name__ == "__main__":  # required: ParallelStage starts worker processes
    asyncio.run(main())
