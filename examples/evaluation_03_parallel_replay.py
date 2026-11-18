"""Evaluation with parallel stages, saved to JSONL, then re-scored offline.

    LoadStage (SyncStage)                read bytes
    DetectStage (SyncStage)              detect file type
    ParallelExtractStage                 parse HTML in worker processes
    KeywordStage (ParallelStage)         CPU work in worker processes; record()
                                         and capture() inside the child are sent
                                         back to the parent with the result

Step 1 runs the pipeline with ``mode="full"`` but *no* evaluators, and a
:class:`JsonlReporter` saves every trace. That is the cheap production run.

Step 2 calls :func:`replay` on the saved file with evaluators that did not
exist during step 1. The pipeline does not run again: no fetching, no OCR, no
LLM cost. Add a metric next week and re-score last month's runs.

Run:
    python examples/evaluation_03_parallel_replay.py
"""

from __future__ import annotations

import asyncio
import re
import tempfile
from collections import Counter
from pathlib import Path

from evaluation_corpus import EXTRACTION_LABELS, PAGES, html_page

from ragrock import DocumentExtractor
from ragrock.evaluation import (
    EvalOptions,
    JsonlReporter,
    Labeled,
    LogReporter,
    RunEvaluator,
    capture,
    evaluator,
    record,
    replay,
)
from ragrock.log import setup_logging
from ragrock.pipeline import Pipeline
from ragrock.stage import (
    DetectStage,
    ExtractionJob,
    LoadStage,
    ParallelExtractStage,
    ParallelStage,
)

STOP = {"a", "an", "and", "the", "of", "to", "is", "it", "in", "for", "with", "that", "as"}


class KeywordStage(ParallelStage):
    """Top keywords per document, computed in a worker process.

    Module-level class: ParallelStage instances are pickled to the workers.
    """

    def process(self, job: ExtractionJob) -> dict:
        words = [w for w in re.findall(r"[a-z]+", job.document.text.lower()) if w not in STOP]
        counts = Counter(words)
        record("unique_ratio", len(counts) / max(1, len(words)))  # runs in the child
        capture("keywords", [w for w, _ in counts.most_common(5)])
        capture("text", job.document.text)
        return {"name": job.file_name, "keywords": [w for w, _ in counts.most_common(5)]}


class Throughput(RunEvaluator):
    """Run-level numbers from the summary: items per second and slowest stage."""

    def evaluate(self, summary, traces):
        slowest = max(summary.stages.values(), key=lambda s: s.total_time)
        return {
            "docs_per_s": round(summary.items / max(summary.duration, 1e-9), 1),
            "slowest_stage": slowest.name,
        }


# Evaluators written *after* the run. They read only the trace (item is None in replay).
@evaluator(requires={"KeywordStage": ["text"]})
def keyword_recall(item, trace):
    text = trace.captured("KeywordStage", "text").lower()
    want = trace.labels["must_contain"]
    return {"recall": sum(w.lower() in text for w in want) / len(want)}


@evaluator(requires={"KeywordStage": ["keywords"]})
def title_in_keywords(item, trace):
    title_words = set(re.findall(r"[a-z]+", trace.labels["title"].lower())) - STOP
    return {"hit": bool(title_words & set(trace.captured("KeywordStage", "keywords")))}


def jobs():
    for i, doc_id in enumerate(PAGES):
        job = ExtractionJob(html_page(doc_id), i, file_name=f"{doc_id}.html")
        yield Labeled(job, EXTRACTION_LABELS[doc_id], id=doc_id)


async def run_pipeline(out_dir: Path) -> Path:
    ex = DocumentExtractor()
    jsonl = JsonlReporter(out_dir)
    pipe = Pipeline(
        LoadStage(),
        DetectStage(ex.registry),
        ParallelExtractStage(ex.registry, workers=2),
        KeywordStage(workers=2),
        processes=2,
        run_evaluators=[Throughput()],
        reporters=[jsonl, LogReporter()],
    )
    # mode="full": keep capture() data so later evaluators have something to read.
    opts = EvalOptions(mode="full", evaluate=True, run_id="baseline", tags={"parser": "html"})
    async for out in pipe.run(jobs(), opts):
        print(f"  {out['name']:<16} {out['keywords']}")
    s = pipe.last_summary
    print(f"\n  unique_ratio mean: {s.stages['KeywordStage'].metrics['unique_ratio'].mean:.2f}")
    print(f"  run scores: {s.run_scores}")
    return jsonl.path


def main() -> None:
    setup_logging("INFO")  # LogReporter writes the summary table through ragrock's logger
    with tempfile.TemporaryDirectory() as tmp:
        print("step 1: parallel run, traces saved")
        path = asyncio.run(run_pipeline(Path(tmp)))
        print(f"  saved {path.name} ({path.stat().st_size} bytes)\n")

        print("step 2: replay with new evaluators (pipeline not re-run)")
        summary = replay(
            path,
            evaluators=[keyword_recall, title_in_keywords],
            reporters=[],  # or LogReporter(), JsonlReporter(...), your dashboard...
            run_id="baseline-rescored",
        )
        print(f"  tags: {summary.info.tags}")
        print(f"  keyword recall: {summary.score('keyword_recall', 'recall'):.2f}")
        print(f"  title in top-5 keywords: {summary.score('title_in_keywords', 'hit'):.2f}")


if __name__ == "__main__":  # required: ParallelStage starts worker processes
    main()
