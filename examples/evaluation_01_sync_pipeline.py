"""Evaluation with sync stages: per-stage stats plus an extraction-quality evaluator.

    LoadStage  (SyncStage)   read bytes                       -> records "bytes"
    DetectStage (SyncStage)  detect file type                 -> records "file_type"
    ExtractStage (SyncStage) HTML -> Document                 -> records pages, words, confidence
    CleanStage (SyncStage)   tidy text                        -> records chars removed
    ChunkStage (SyncStage)   split into chunks (your code)    -> record() / capture() calls

The same pipeline runs three times:

1. evaluation off (the default): no tracing, zero overhead;
2. ``evaluation="stats"``: per-stage numbers only, cheap enough for production;
3. ``evaluation=True``: stats + captured data + evaluators.

Nothing in the stages changes between runs. ``RAGROCK_EVAL=1`` would switch
run 1 on as well, without touching the code.

Run:
    python examples/evaluation_01_sync_pipeline.py
"""

from __future__ import annotations

from evaluation_corpus import EXTRACTION_LABELS, PAGES, html_page

from ragrock import DocumentExtractor
from ragrock.evaluation import EvalOptions, Evaluator, Labeled, capture, record
from ragrock.pipeline import Pipeline
from ragrock.stage import (
    CleanStage,
    DetectStage,
    ExtractionJob,
    ExtractStage,
    LoadStage,
    SyncStage,
)


class ChunkStage(SyncStage):
    """Split the cleaned text into word windows. Stand-in for your real chunker.

    Args:
        size: Words per chunk.
        **kwargs: Passed to :class:`~ragrock.stage.Stage`.
    """

    def __init__(self, size: int = 12, **kwargs):
        super().__init__(**kwargs)
        self.size = size

    def process(self, job: ExtractionJob) -> dict:
        words = job.document.text.split()
        chunks = [" ".join(words[i : i + self.size]) for i in range(0, len(words), self.size)]
        # Cheap numbers: always kept when evaluation is on.
        record("chunks", len(chunks))
        record("avg_chunk_words", len(words) / max(1, len(chunks)))
        # Heavy data: kept only with mode="full", for evaluators.
        capture("title", job.document.metadata.title)
        capture("text", job.document.text)
        return {"id": job.extra_metadata["id"], "chunks": chunks}


class ExtractionQuality(Evaluator):
    """Did extraction keep the title and the key words of the first paragraph?"""

    requires = {"ChunkStage": ["title", "text"], "ExtractStage": ["confidence"]}

    def evaluate(self, item, trace):
        want = trace.labels
        text = trace.captured("ChunkStage", "text").lower()
        found = [w for w in want["must_contain"] if w.lower() in text]
        return {
            "title_match": trace.captured("ChunkStage", "title") == want["title"],
            "keyword_recall": len(found) / len(want["must_contain"]),
            "confident": trace.metric("ExtractStage", "confidence") >= 0.9,
        }


def jobs():
    for i, doc_id in enumerate(PAGES):
        job = ExtractionJob(html_page(doc_id), i, file_name=f"{doc_id}.html")
        job.extra_metadata = {"id": doc_id}
        # Labeled attaches ground truth; stages still receive the plain job.
        yield Labeled(job, EXTRACTION_LABELS[doc_id], id=doc_id)


def main() -> None:
    ex = DocumentExtractor()
    pipe = Pipeline(
        LoadStage(),
        DetectStage(ex.registry),
        ExtractStage(ex.registry, workers=4),
        CleanStage(),
        ChunkStage(),
        evaluators=[ExtractionQuality()],
        # reporters=None -> LogReporter: the summary is logged at INFO.
    )

    print("1) evaluation off")
    out = pipe.collect_sync(jobs(), evaluation=False)
    print(f"   {len(out)} docs, summary = {pipe.last_summary}\n")

    print("2) stats only")
    pipe.collect_sync(jobs(), evaluation="stats")
    s = pipe.last_summary
    print(f"   mean chunks/doc: {s.stages['ChunkStage'].metrics['chunks'].mean:.1f}")
    print(f"   extract p95: {s.stages['ExtractStage'].p95 * 1000:.1f} ms\n")

    print("3) stats + evaluation")
    results = pipe.collect_sync(
        jobs(), EvalOptions(evaluate=True, tags={"chunk_size": 12}), with_trace=True
    )
    for item, trace in results:
        print(f"   {item['id']:<10} {trace.evaluations['ExtractionQuality']}")
    print()
    print(pipe.last_summary.table())


if __name__ == "__main__":
    main()
