"""One traced run: aggregates traces, feeds reporters, runs run-evaluators."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from concurrent.futures import Executor

from ..log import logger
from ..metrics import Trace
from .evaluator import RunEvaluator, call_maybe_async, name_of
from .options import EvalOptions
from .reporter import Reporter
from .summary import Aggregator, RunInfo, RunSummary, StageInfo

_STOP = object()


class EvalSession:
    """Lifecycle of one traced run. Used by :class:`~ragrock.pipeline.Pipeline` and :func:`replay`.

    Reporter hooks run in a single background task, in order, so they never
    block the stages. An error in a reporter or run evaluator is logged and
    does not stop the run.
    """

    def __init__(
        self,
        opts: EvalOptions,
        stages: Sequence[StageInfo],
        run_evaluators: Sequence[RunEvaluator] = (),
        reporters: Sequence[Reporter] = (),
        threads: Executor | None = None,
        queue_size: int = 100,
        info: RunInfo | None = None,
    ):
        opts = opts.with_run_id()
        self.opts = opts
        self.info = info or RunInfo(
            run_id=opts.run_id,
            stages=list(stages),
            mode=opts.mode,
            evaluate=opts.evaluate,
            sample=opts.sample,
            tags=dict(opts.tags),
            started_at=time.time(),
        )
        self.run_evaluators = list(run_evaluators) if opts.evaluate else []
        self.reporters = list(reporters)
        self.threads = threads
        self.agg = Aggregator(self.info)
        self.traces: list[Trace] | None = (
            [] if any(r.needs_traces for r in self.run_evaluators) else None
        )
        self._queue: asyncio.Queue = asyncio.Queue(queue_size)
        self._task: asyncio.Task | None = None
        self._t0 = time.perf_counter()

    async def _hook(self, reporter: Reporter, hook: str, arg) -> None:
        try:
            await call_maybe_async(getattr(reporter, hook), arg, threads=self.threads)
        except Exception as e:
            logger.opt(exception=e).error("reporter {}.{} failed: {!r}", name_of(reporter), hook, e)

    async def _drain(self) -> None:
        while (trace := await self._queue.get()) is not _STOP:
            for r in self.reporters:
                await self._hook(r, "on_trace", trace)

    async def start(self) -> None:
        self._t0 = time.perf_counter()
        for r in self.reporters:
            await self._hook(r, "on_start", self.info)
        self._task = asyncio.create_task(self._drain())

    async def add(self, trace: Trace) -> None:
        self.agg.add(trace)
        if self.traces is not None:
            self.traces.append(trace)
        if self.reporters:
            await self._queue.put(trace)

    async def finish(self) -> RunSummary:
        """Flush reporters, run run-evaluators and call ``on_summary``."""
        if self._task is not None:
            await self._queue.put(_STOP)
            await self._task
            self._task = None
        summary = self.agg.finish(time.perf_counter() - self._t0)
        for ev in self.run_evaluators:
            name = name_of(ev)
            try:
                traces = self.traces if ev.needs_traces else None
                summary.run_scores[name] = await call_maybe_async(
                    ev.evaluate, summary, traces, threads=self.threads
                )
            except Exception as e:
                logger.opt(exception=e).error("run evaluator {} failed: {!r}", name, e)
                summary.run_scores[name] = {"error": repr(e)}
        for r in self.reporters:
            await self._hook(r, "on_summary", summary)
        return summary

    async def close(self) -> None:
        """Always called last: stop the reporter task and close reporters."""
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        for r in self.reporters:
            try:
                await call_maybe_async(r.close, threads=self.threads)
            except Exception as e:
                logger.opt(exception=e).error("reporter {}.close failed: {!r}", name_of(r), e)
