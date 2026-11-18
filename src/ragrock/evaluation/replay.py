"""Re-score a saved run without running the pipeline again."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path

from ..metrics import Trace
from .evaluator import (
    Evaluator,
    RunEvaluator,
    as_evaluator,
    call_maybe_async,
    evaluate_trace,
    is_sampled,
)
from .options import EvalOptions
from .reporter import LogReporter, Reporter
from .session import EvalSession
from .summary import Aggregator, RunInfo, RunSummary, StageInfo


def load_run(path: str | Path) -> tuple[RunInfo | None, list[Trace]]:
    """Read a :class:`~ragrock.evaluation.JsonlReporter` file.

    Returns:
        ``(info, traces)``. ``info`` is ``None`` if the file has no start line.
    """
    info, traces, _ = _read(path)
    return info, traces


def summarize_run(path: str | Path) -> RunSummary:
    """Rebuild the :class:`RunSummary` of a saved run, without evaluating anything.

    Stage stats and saved scores come from the traces; ``duration``,
    ``run_scores`` and ``extra`` from the summary line, if the run finished.
    Works on files of crashed or interrupted runs too.
    """
    old, traces, saved = _read(path)
    info = old or RunInfo(
        run_id=Path(path).stem, stages=[StageInfo(n, r.kind, 1) for n, r in _stage_records(traces)]
    )
    agg = Aggregator(info)
    for t in traces:
        agg.add(t)
    summary = agg.finish((saved or {}).get("duration", 0.0))
    if saved:
        summary.run_scores = saved.get("run_scores") or {}
        summary.extra = saved.get("extra") or {}
    else:
        summary.extra["incomplete"] = True
    return summary


def _read(path: str | Path) -> tuple[RunInfo | None, list[Trace], dict | None]:
    info, traces, saved = None, [], None
    with Path(path).open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            kind = row.pop("type", None)
            if kind == "start":
                info = RunInfo.from_dict(row)
            elif kind == "trace":
                traces.append(Trace.from_dict(row))
            elif kind == "summary":
                saved = row
    return info, traces, saved


async def areplay(
    path: str | Path,
    evaluators: Sequence[Evaluator | Callable] = (),
    run_evaluators: Sequence[RunEvaluator] = (),
    reporters: Sequence[Reporter] | None = None,
    *,
    sample: float = 1.0,
    workers: int = 8,
    run_id: str | None = None,
    tags: dict | None = None,
) -> RunSummary:
    """Async version of :func:`replay`."""
    old, traces = load_run(path)
    stages = old.stages if old else [StageInfo(n, r.kind, 1) for n, r in _stage_records(traces)]
    opts = EvalOptions(
        mode="full",
        evaluate=True,
        sample=sample,
        workers=workers,
        run_id=run_id,
        tags={**(old.tags if old else {}), **(tags or {}), "replay_of": old.run_id if old else ""},
    ).with_run_id()
    info = None
    if old:
        info = replace(old, run_id=opts.run_id, evaluate=True, sample=sample, tags=opts.tags)
    session = EvalSession(
        opts,
        stages,
        run_evaluators,
        [LogReporter()] if reporters is None else reporters,
        info=info,
    )
    evs = [as_evaluator(e) for e in evaluators]
    sem = asyncio.Semaphore(workers)

    async def score(trace: Trace) -> Trace:
        trace.evaluations, trace.eval_errors = {}, {}
        trace.sampled = is_sampled(trace.item_id, sample)
        if trace.sampled:
            async with sem:
                await evaluate_trace(evs, None, trace)
        return trace

    for ev in evs:
        await call_maybe_async(ev.setup)
    await session.start()
    try:
        for coro in asyncio.as_completed([score(t) for t in traces]):
            await session.add(await coro)
        return await session.finish()
    finally:
        await session.close()
        for ev in evs:
            await call_maybe_async(ev.teardown)


def replay(path: str | Path, *args, **kwargs) -> RunSummary:
    """Run evaluators over traces saved by :class:`~ragrock.evaluation.JsonlReporter`.

    Evaluators get ``item=None``: everything they need must be in the trace
    (:func:`~ragrock.metrics.record`, :func:`~ragrock.metrics.capture`, labels).
    Saved scores are replaced. Reporters receive the new run like a live one.

    Args:
        path: The ``.jsonl`` file.
        evaluators: Item evaluators.
        run_evaluators: Run evaluators.
        reporters: Defaults to ``[LogReporter()]``.
        sample: Fraction of items to evaluate.
        workers: Items evaluated at the same time.
        run_id: Id of the new run.
        tags: Extra tags; ``replay_of`` is set to the original run id.

    Returns:
        The new :class:`RunSummary`.
    """
    return asyncio.run(areplay(path, *args, **kwargs))


def _stage_records(traces: list[Trace]):
    seen = {}
    for t in traces:
        for n, r in t.stages.items():
            seen.setdefault(n, r)
    return seen.items()
