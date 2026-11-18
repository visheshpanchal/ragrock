"""Evaluation with async stages: retrieval metrics plus an async LLM-judge slot.

The corpus is extracted once with ragrock, then each *query* flows through:

    EmbedStage (AsyncStage)      tokenise the query (stand-in for an embedding API)
    RetrieveStage (AsyncStage)   rank chunks          -> capture("retrieved_ids", "contexts")
    GenerateStage (AsyncStage)   answer from context  -> capture("answer")

Evaluators run after the last stage, concurrently, on each query:

    RecallAtK, MRR      sync, pure Python, use trace.labels["relevant"]
    FaithfulnessJudge   async; this is where ragas or your own LLM judge goes
    QualityGate         RunEvaluator: pass/fail for the whole run (CI friendly)

A custom :class:`Reporter` prints one line per query while the run is going
and a short report at the end.

Run:
    python examples/evaluation_02_async_retrieval.py
"""

from __future__ import annotations

import asyncio
import math
import re
from collections import Counter

from evaluation_corpus import PAGES, QUERIES, html_page

from ragrock import DocumentExtractor
from ragrock.evaluation import (
    EvalOptions,
    Evaluator,
    Labeled,
    Reporter,
    RunEvaluator,
    capture,
    record,
)
from ragrock.pipeline import Pipeline
from ragrock.stage import AsyncStage

WORD = re.compile(r"[a-z0-9]+")


def tokens(text: str) -> list[str]:
    return WORD.findall(text.lower())


# ------------------------------------------------------------------ index
def build_index() -> list[dict]:
    """Extract every page and split it into one chunk per sentence."""
    ex = DocumentExtractor()
    chunks = []
    for doc_id in PAGES:
        doc = ex.extract(html_page(doc_id), file_type="html")
        for sent in re.split(r"(?<=\.)\s+|\n+", doc.text):
            if len(sent.split()) > 4:
                chunks.append({"doc_id": doc_id, "text": sent, "tf": Counter(tokens(sent))})
    return chunks


# ------------------------------------------------------------------ stages
class EmbedStage(AsyncStage):
    async def process(self, q: dict) -> dict:
        await asyncio.sleep(0.01)  # pretend network call
        q["terms"] = tokens(q["text"])
        record("terms", len(q["terms"]))
        return q


class RetrieveStage(AsyncStage):
    """TF-IDF ranking over chunks. Swap in your vector DB client."""

    def __init__(self, chunks: list[dict], k: int = 3, **kwargs):
        super().__init__(**kwargs)
        self.chunks, self.k = chunks, k
        df = Counter(t for c in chunks for t in c["tf"])
        self.idf = {t: math.log(1 + len(chunks) / n) for t, n in df.items()}

    async def process(self, q: dict) -> dict:
        await asyncio.sleep(0.02)
        scored = sorted(
            ((sum(c["tf"][t] * self.idf.get(t, 0) for t in q["terms"]), c) for c in self.chunks),
            key=lambda x: -x[0],
        )[: self.k]
        q["hits"] = [c for s, c in scored if s > 0]
        record("k", self.k)
        record("top_score", scored[0][0])
        record("empty", not q["hits"])
        # Heavy data for evaluators; dropped unless mode="full".
        capture("retrieved_ids", [c["doc_id"] for c in q["hits"]])
        capture("contexts", [c["text"] for c in q["hits"]])
        return q


class GenerateStage(AsyncStage):
    """Extractive 'answer': the best context. Replace with your LLM call."""

    async def process(self, q: dict) -> dict:
        await asyncio.sleep(0.03)
        q["answer"] = q["hits"][0]["text"] if q["hits"] else "I don't know."
        record("answer_words", len(q["answer"].split()))
        capture("answer", q["answer"])
        return q


# ------------------------------------------------------------------ evaluators
class RecallAtK(Evaluator):
    name = "recall@k"
    requires = {"RetrieveStage": ["retrieved_ids"]}

    def evaluate(self, item, trace):
        got = set(trace.captured("RetrieveStage", "retrieved_ids"))
        want = set(trace.labels["relevant"])
        return {"recall": len(got & want) / len(want), "hit": bool(got & want)}


class MRR(Evaluator):
    requires = {"RetrieveStage": ["retrieved_ids"]}

    def evaluate(self, item, trace):
        want = set(trace.labels["relevant"])
        for rank, doc_id in enumerate(trace.captured("RetrieveStage", "retrieved_ids"), 1):
            if doc_id in want:
                return {"mrr": 1 / rank}
        return {"mrr": 0.0}


class FaithfulnessJudge(Evaluator):
    """Async evaluator slot. Here: token overlap of answer vs contexts.

    For ragas, build a ``SingleTurnSample`` from ``trace`` and ``await``
    ``metric.single_turn_ascore(sample)`` here (see evaluation_05_ragas.py).
    """

    name = "judge"
    requires = {"GenerateStage": ["answer"], "RetrieveStage": ["contexts"]}

    async def setup(self):
        print("judge: connect LLM client")

    async def evaluate(self, item, trace):
        await asyncio.sleep(0.05)  # pretend LLM latency; runs concurrently per item
        answer = set(tokens(trace.captured("GenerateStage", "answer")))
        context = set(tokens(" ".join(trace.captured("RetrieveStage", "contexts"))))
        return {"faithfulness": len(answer & context) / max(1, len(answer))}


class QualityGate(RunEvaluator):
    """Pass/fail for the whole run, from the aggregated scores."""

    def __init__(self, min_recall: float = 0.8):
        self.min_recall = min_recall

    def evaluate(self, summary, traces):
        recall = summary.score("recall@k", "recall") or 0.0
        return {"recall": round(recall, 3), "passed": recall >= self.min_recall}


# ------------------------------------------------------------------ reporter
class ConsoleReporter(Reporter):
    """Your summary space: print, plot, push, fail CI... anything."""

    def on_start(self, info):
        print(f"run {info.run_id} tags={info.tags}")

    def on_trace(self, trace):
        scores = {k: round(v, 2) for e in trace.evaluations.values() for k, v in e.items()}
        print(f"  {trace.item_id}: {trace.captured('RetrieveStage', 'retrieved_ids')} {scores}")

    def on_summary(self, summary):
        print(f"\n{summary.items} queries in {summary.duration:.2f}s")
        for name, stats in summary.scores.items():
            print(f"  {name}: " + ", ".join(f"{m}={s.mean:.3f}" for m, s in stats.items()))
        print(f"  gate: {summary.run_scores['QualityGate']}")


async def main() -> None:
    chunks = build_index()
    pipe = Pipeline(
        EmbedStage(workers=8),
        RetrieveStage(chunks, k=3, workers=4),
        GenerateStage(workers=4),
        evaluators=[RecallAtK(), MRR(), FaithfulnessJudge()],
        run_evaluators=[QualityGate(min_recall=0.8)],
        reporters=[ConsoleReporter()],
    )
    source = [Labeled(dict(q), {"relevant": q["relevant"]}, id=q["id"]) for q in QUERIES]

    # Same pipeline, evaluation switched on for this run only.
    opts = EvalOptions(evaluate=True, workers=8, tags={"retriever": "tfidf", "k": 3})
    answers = await pipe.collect(source, opts)
    print(f"\nfirst answer: {answers[0]['answer']}")


if __name__ == "__main__":
    asyncio.run(main())
