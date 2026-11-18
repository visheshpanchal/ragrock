"""Third-party metrics: plug ragas (or any library) in as an Evaluator.

Reuses the async retrieval pipeline from ``evaluation_02_async_retrieval.py``
and scores it with ragas metrics. ragas is *not* a ragrock dependency; the
adapter below is ~30 lines you own and can change.

:class:`RagasEvaluator` maps a trace to ragas fields (``user_input``,
``response``, ``retrieved_contexts``, ``reference``) and passes each metric
only the fields its ``ascore()`` accepts, so any ragas metric works:

* non-LLM metrics (used here, no API key): ``NonLLMStringSimilarity``,
  ``StringPresence``, ``RougeScore``, ``BleuScore``...
* LLM metrics (``Faithfulness``, ``ContextPrecisionWithReference``,
  ``AnswerRelevancy``...): create them with an LLM from
  ``ragas.llms.llm_factory(...)`` and add them to the list. They are async,
  so ``EvalOptions(workers=...)`` controls how many judge calls run at once.

Tested with ragas 0.4.4 (``ragas.metrics.collections``).

Run:
    pip install "ragas>=0.4" rapidfuzz rouge_score
    python examples/evaluation_05_ragas.py
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable

from evaluation_02_async_retrieval import EmbedStage, GenerateStage, RetrieveStage, build_index
from evaluation_corpus import PAGES, QUERIES

from ragrock.evaluation import EvalOptions, Evaluator, Labeled, MemoryReporter
from ragrock.pipeline import Pipeline


def rag_fields(item, trace) -> dict:
    """Trace -> ragas sample fields. Edit this to match your stage names."""
    return {
        "user_input": item["text"] if item else trace.labels["question"],
        "response": trace.captured("GenerateStage", "answer"),
        "retrieved_contexts": trace.captured("RetrieveStage", "contexts"),
        "reference": trace.labels["reference"],
    }


class RagasEvaluator(Evaluator):
    """Run ragas metrics on each item.

    Args:
        metrics: ragas metric instances (``ragas.metrics.collections``).
        fields: ``fn(item, trace) -> dict`` of ragas inputs.
        name: Key in ``trace.evaluations`` / the summary.
    """

    requires = {"GenerateStage": ["answer"], "RetrieveStage": ["contexts"]}

    def __init__(self, metrics: list, fields: Callable = rag_fields, name: str = "ragas"):
        self.metrics = metrics
        self.fields = fields
        self.name = name
        self._params = {
            m.name: set(inspect.signature(m.ascore).parameters) - {"self"} for m in metrics
        }

    async def evaluate(self, item, trace):
        data = self.fields(item, trace)

        async def one(m):
            kwargs = {k: v for k, v in data.items() if k in self._params[m.name]}
            result = await m.ascore(**kwargs)
            return m.name, float(getattr(result, "value", result))

        return dict(await asyncio.gather(*(one(m) for m in self.metrics)))


async def main() -> None:
    try:
        from ragas.metrics.collections import NonLLMStringSimilarity, RougeScore, StringPresence
    except ImportError:
        print('ragas is not installed: pip install "ragas>=0.4" rapidfuzz rouge_score')
        return

    metrics = [NonLLMStringSimilarity(), StringPresence(), RougeScore()]
    # LLM-judged metrics: build an LLM with ragas.llms.llm_factory(...) for your
    # provider, then e.g.  metrics.append(Faithfulness(llm=llm))

    mem = MemoryReporter()
    pipe = Pipeline(
        EmbedStage(workers=8),
        RetrieveStage(build_index(), k=3, workers=4),
        GenerateStage(workers=4),
        evaluators=[RagasEvaluator(metrics)],
        reporters=[mem],
    )
    # Reference answer = first sentence of the first relevant page.
    source = [
        Labeled(
            dict(q),
            {"question": q["text"], "reference": PAGES[q["relevant"][0]][1][0]},
            id=q["id"],
        )
        for q in QUERIES
    ]
    await pipe.collect(source, EvalOptions(evaluate=True, workers=4, tags={"judge": "ragas"}))

    for t in mem.traces:
        print(f"  {t.item_id}: { {k: round(v, 2) for k, v in t.evaluations['ragas'].items()} }")
    print()
    for metric, stat in pipe.last_summary.scores["ragas"].items():
        print(f"  {metric:<28} mean={stat.mean:.3f}")


if __name__ == "__main__":
    asyncio.run(main())
