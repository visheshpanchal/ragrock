"""Sync stages: extract local files with blocking code running in a thread pool.

    LoadStage (SyncStage)      read files from disk
    DetectStage (SyncStage)    detect file type + build metadata
    ExtractStage (SyncStage)   run the HTML / XML / DOCX / PDF extractor
    SaveStage (SyncStage)      write each document's markdown next to the source

Use SyncStage for blocking libraries (file I/O, ``requests``, sync DB drivers).
Each worker is one thread, so ``workers=4`` handles four items at once.

The pipeline is driven with ``run_sync()``: plain ``for`` loop, no ``async``.
Logging is turned on with ``setup_logging``; try ``"DEBUG"`` or ``"TRACE"`` for
more detail, or set ``RAGROCK_LOG_LEVEL=DEBUG`` instead.

Run:
    python examples/sync_pipeline.py
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from ragrock import DocumentExtractor, setup_logging
from ragrock.pipeline import Pipeline
from ragrock.stage import DetectStage, ExtractionJob, ExtractStage, Failed, LoadStage, SyncStage

SAMPLES = {
    "intro.html": "<html><head><title>Intro</title></head><body><h1>RAG</h1>"
    "<p>Retrieval augmented generation grounds answers in documents.</p></body></html>",
    "steps.html": "<html><body><h1>Steps</h1><ol><li>Load</li><li>Extract</li>"
    "<li>Chunk</li><li>Embed</li></ol></body></html>",
    "catalog.xml": "<?xml version='1.0'?><catalog><book><title>RAG 101</title>"
    "<year>2024</year></book><book><title>Vectors</title><year>2025</year></book></catalog>",
    "broken.html": None,  # deleted after listing, so LoadStage fails on it
}


class SaveStage(SyncStage):
    """Write ``<source>.md`` and return its path."""

    def process(self, job: ExtractionJob) -> Path:
        out = Path(job.label).with_suffix(".md")
        out.write_text(job.document.markdown, encoding="utf-8")
        return out


def make_samples(root: Path) -> list[Path]:
    paths = []
    for name, body in SAMPLES.items():
        p = root / name
        p.write_text(body or "", encoding="utf-8")
        paths.append(p)
    (root / "broken.html").unlink()
    return paths


def main() -> None:
    setup_logging("INFO")
    extractor = DocumentExtractor()
    with tempfile.TemporaryDirectory() as tmp:
        paths = make_samples(Path(tmp))
        pipe = Pipeline(
            LoadStage(workers=4),
            DetectStage(extractor.registry),
            ExtractStage(extractor.registry, workers=4),
            SaveStage(),
        )
        jobs = (ExtractionJob(p, i) for i, p in enumerate(paths))

        for out in pipe.run_sync(jobs):
            if isinstance(out, Failed):
                print(f"FAILED in {out.stage}: {out.item.source.name} -> {out.error!r}")
            else:
                print(f"saved {out.name}: {out.read_text()[:60]!r}")

        pipe.report()  # logged at INFO


if __name__ == "__main__":
    main()
