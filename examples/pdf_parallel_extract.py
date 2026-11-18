"""Extract PDFs in threads and in worker processes, and compare.

    LoadStage (SyncStage)                read bytes
    DetectStage (SyncStage)              detect file type + build metadata
    ExtractStage (SyncStage)             PyMuPDF in a thread pool          <- run 1
    ParallelExtractStage (ParallelStage) PyMuPDF in a process pool         <- run 2
    SummaryStage (AsyncStage)            async step on the event loop

The pipeline is driven from async code with ``async for out in pipe.run(...)``.
The PDFs are generated locally, so no files or network are needed.

PyMuPDF does most of its work in C with the GIL released, so threads often
keep up with processes for PDFs. Processes also pay to pickle each PDF's bytes
to the worker and the Document back. Measure on your own files before
choosing.

Run:
    python examples/pdf_parallel_extract.py
    python examples/pdf_parallel_extract.py path/to/*.pdf
"""

from __future__ import annotations

import asyncio
import os
import random
import sys
import time

import pymupdf

from ragrock import DocumentExtractor, ExtractionConfig, PDFStrategy
from ragrock.pipeline import Pipeline
from ragrock.stage import (
    AsyncStage,
    DetectStage,
    ExtractionJob,
    ExtractStage,
    Failed,
    LoadStage,
    ParallelExtractStage,
)

N_PDFS = 12
PAGES_PER_PDF = 10
WORDS = ["retrieval", "augmented", "generation", "vector", "index", "chunk", "embed", "query"]


def make_pdf(seed: int) -> bytes:
    """A digital PDF with a heading, paragraphs and a table on every page."""
    rng = random.Random(seed)
    pdf = pymupdf.open()
    for p in range(PAGES_PER_PDF):
        page = pdf.new_page()
        page.insert_text((72, 72), f"Section {chr(65 + p % 26)}", fontsize=18)
        body = " ".join(rng.choice(WORDS) for _ in range(350))
        page.insert_textbox(pymupdf.Rect(72, 95, 520, 560), body, fontsize=10)
        y = 580
        for row in range(4):
            for col in range(3):
                rect = pymupdf.Rect(
                    72 + col * 150, y + row * 20, 222 + col * 150, y + 20 + row * 20
                )
                page.draw_rect(rect, width=0.5)
                page.insert_textbox(rect + (4, 4, 0, 0), f"r{row}c{col}", fontsize=9)
    data = pdf.tobytes()
    pdf.close()
    return data


class SummaryStage(AsyncStage):
    """Runs on the event loop in the main process; returns a small summary."""

    async def process(self, job: ExtractionJob) -> dict:
        doc = job.document
        return {
            "name": job.file_name,
            "pages": doc.metadata.page_count,
            "words": doc.word_count,
            "tables": len(doc.tables),
        }


async def run(extractor: DocumentExtractor, extract_stage, sources) -> float:
    pipe = Pipeline(
        LoadStage(workers=4),
        DetectStage(extractor.registry),
        extract_stage,
        SummaryStage(),
        # Shared by all SyncStages: load (4) + detect (1) + extract (if threads).
        threads=4 + 1 + extract_stage.workers,
        processes=extract_stage.workers,
    )
    jobs = (
        ExtractionJob(src, i, file_name=f"doc_{i:02d}.pdf" if isinstance(src, bytes) else None)
        for i, src in enumerate(sources)
    )
    t0 = time.perf_counter()
    done = 0
    async for out in pipe.run(jobs):
        if isinstance(out, Failed):
            print(f"  FAILED in {out.stage}: {out.error!r}")
        else:
            done += 1
    elapsed = time.perf_counter() - t0
    print(f"{type(extract_stage).__name__:<22} {done} PDFs in {elapsed:.2f}s")
    print(pipe.report(), "\n")
    return elapsed


async def main(paths: list[str]) -> None:
    sources = paths or [make_pdf(i) for i in range(N_PDFS)]
    workers = min(os.cpu_count() or 4, 8)
    print(f"{len(sources)} PDFs, {workers} extract workers\n")

    extractor = DocumentExtractor(ExtractionConfig(pdf_strategy=PDFStrategy.NATIVE))
    registry = extractor.registry

    # Same extraction code (_ExtractMixin); only where it runs differs.
    threads = await run(extractor, ExtractStage(registry, workers=workers), sources)
    procs = await run(extractor, ParallelExtractStage(registry, workers=workers), sources)

    faster = "threads" if threads < procs else "processes"
    ratio = max(threads, procs) / min(threads, procs)
    print(f"{faster} were {ratio:.1f}x faster on this machine")


if __name__ == "__main__":  # required: ParallelExtractStage starts worker processes
    asyncio.run(main(sys.argv[1:]))
