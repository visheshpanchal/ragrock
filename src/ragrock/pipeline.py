"""Streaming pipeline that runs sync, async and parallel stages concurrently."""

from __future__ import annotations

import asyncio
import queue
import threading
import time
from collections.abc import AsyncIterable, AsyncIterator, Callable, Iterable, Iterator, Sequence
from concurrent.futures import Executor, ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from .evaluation.evaluator import (
    EvaluationStage,
    Evaluator,
    RunEvaluator,
    as_evaluator,
    check_requires,
)
from .evaluation.options import EvalOptions, resolve
from .evaluation.reporter import LogReporter, Reporter
from .evaluation.session import EvalSession
from .evaluation.summary import RunSummary, StageInfo
from .log import logger
from .metrics import Labeled, StageRecord, Trace
from .stage import Failed, Stage

_STOP = object()
_DONE = object()


@dataclass
class _Context:
    loop: asyncio.AbstractEventLoop
    threads: Executor
    processes: Executor | None
    capture: bool = False  # keep capture() data (mode="full")


@dataclass
class _Crash:
    error: BaseException


class _Envelope:
    """Private wrapper that carries an item's trace between stages."""

    __slots__ = ("payload", "trace")

    def __init__(self, payload: Any, trace: Trace | None):
        self.payload = payload
        self.trace = trace


class Pipeline:
    """Chain of stages connected by bounded queues.

    Every stage runs at the same time; items flow through as soon as they are
    ready. With ``workers > 1`` a stage may emit items out of input order.
    Failed items come out as :class:`~ragrock.stage.Failed` instead of raising.

    Args:
        *stages: Stages in execution order.
        queue_size: Max items buffered between two stages.
        threads: Thread pool size shared by all :class:`SyncStage` s.
        processes: Process pool size for :class:`ParallelStage` s (``None`` = CPU count).
        evaluators: Item :class:`~ragrock.evaluation.Evaluator` s (or plain
            ``fn(item, trace)`` functions) run after the last stage when evaluation is on.
        run_evaluators: :class:`~ragrock.evaluation.RunEvaluator` s run once per run.
        reporters: Where traces and the summary go. ``None`` = ``[LogReporter()]``;
            ``[]`` = nowhere (the summary is still in :attr:`last_summary`).
        evaluation: Default :class:`~ragrock.evaluation.EvalOptions` (or ``True`` /
            ``"stats"``) for every run. ``None`` = read ``RAGROCK_EVAL``.

    Example::

        pipe = Pipeline(Load(), Parse(workers=4), Embed())

        async for out in pipe.run(paths):  # async code
            ...
        for out in pipe.run_sync(paths):   # sync code (scripts, Jupyter, Flask)
            ...

        pipe.collect_sync(paths, evaluation=True)  # traced + evaluated run
        print(pipe.last_summary.table())
    """

    def __init__(
        self,
        *stages: Stage,
        queue_size: int = 100,
        threads: int = 16,
        processes: int | None = None,
        evaluators: Sequence[Evaluator | Callable] = (),
        run_evaluators: Sequence[RunEvaluator] = (),
        reporters: Sequence[Reporter] | None = None,
        evaluation: EvalOptions | bool | str | None = None,
    ):
        if not stages:
            raise ValueError("pipeline needs at least one stage")
        for s in stages:
            if not isinstance(s, Stage):
                raise TypeError(f"{s!r} is not a Stage subclass instance")
        self.stages = list(stages)
        self.queue_size = queue_size
        self._n_threads = threads
        self._n_procs = processes
        self.evaluators = [as_evaluator(e) for e in evaluators]
        self.run_evaluators = list(run_evaluators)
        self.reporters = [LogReporter()] if reporters is None else list(reporters)
        self.evaluation = EvalOptions.coerce(evaluation)
        self.last_summary: RunSummary | None = None

    @staticmethod
    async def _worker(stage, inq, outq, ctx):
        while (env := await inq.get()) is not _STOP:
            if getattr(stage, "takes_trace", False):
                env.payload = await stage.handle_traced(env.payload, env.trace, ctx)
            elif isinstance(env.payload, Failed):
                if env.trace is not None:
                    env.trace.stages[stage.name] = StageRecord(stage.name, stage.kind, "skipped")
            else:
                env.payload = await stage.handle(env.payload, ctx, env.trace)
            await outq.put(env)
        await inq.put(_STOP)  # wake sibling workers

    async def _run_stage(self, stage, inq, outq, ctx):
        stage.reset_metrics()
        logger.debug("{}: setup ({}, {} workers)", stage.name, stage.kind, stage.workers)
        await stage.setup()
        try:
            await asyncio.gather(
                *(self._worker(stage, inq, outq, ctx) for _ in range(stage.workers))
            )
        finally:
            await stage.teardown()
            logger.debug(
                "{}: teardown (ok={} err={} busy={:.2f}s)",
                stage.name,
                stage.processed,
                stage.errors,
                stage.busy_time,
            )
        await outq.put(_STOP)

    @staticmethod
    def _wrap(x: Any, i: int, tracing: bool) -> _Envelope:
        if isinstance(x, Labeled):
            trace = Trace(x.id or str(i), dict(x.labels)) if tracing else None
            return _Envelope(x.item, trace)
        return _Envelope(x, Trace(str(i)) if tracing else None)

    @classmethod
    async def _feed(cls, source, q, tracing: bool = False):
        i = 0
        if hasattr(source, "__aiter__"):
            async for x in source:
                await q.put(cls._wrap(x, i, tracing))
                i += 1
        else:
            for x in source:
                await q.put(cls._wrap(x, i, tracing))
                i += 1
        await q.put(_STOP)

    def _plan(self, opts: EvalOptions) -> list[Stage]:
        """Stages for one run: the user's, plus the evaluation stage if needed."""
        stages = list(self.stages)
        if not opts.tracing:
            return stages
        names = [s.name for s in stages]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(
                f"stage names must be unique when evaluation is on: {dupes}; pass name=..."
            )
        if opts.evaluate and self.evaluators:
            check_requires(self.evaluators, names)
            stages.append(EvaluationStage(self.evaluators, opts.sample, workers=opts.workers))
        return stages

    @staticmethod
    async def _guard(coro, outq):
        # Surface crashes (bad source, setup/teardown errors) instead of hanging the consumer.
        try:
            await coro
        except Exception as e:
            await outq.put(_Crash(e))

    async def run(
        self,
        source: Iterable | AsyncIterable,
        evaluation: EvalOptions | bool | str | None = None,
        *,
        with_trace: bool = False,
    ) -> AsyncIterator[Any]:
        """Stream ``source`` through all stages.

        Args:
            source: Sync or async iterable of input items. Wrap an item in
                :class:`~ragrock.metrics.Labeled` to give evaluators ground truth.
            evaluation: :class:`~ragrock.evaluation.EvalOptions` for this run, or
                ``True`` (trace + evaluate), ``False`` (off), ``"stats"`` /
                ``"full"``. Overrides the pipeline default and ``RAGROCK_EVAL``.
            with_trace: Yield ``(item, trace)`` pairs instead of items. ``trace``
                is ``None`` when evaluation is off.

        Yields:
            Output of the last stage, or :class:`Failed` for items that errored.

        Raises:
            Exception: Anything raised by the source or a stage's setup/teardown.
        """
        opts = resolve(evaluation, self.evaluation).with_run_id()
        stages = self._plan(opts)
        queues = [asyncio.Queue(self.queue_size) for _ in range(len(stages) + 1)]
        last = queues[-1]
        need_proc = any(getattr(s, "needs_processes", False) for s in stages)
        threads = ThreadPoolExecutor(self._n_threads)
        procs = ProcessPoolExecutor(self._n_procs) if need_proc else None
        ctx = _Context(asyncio.get_running_loop(), threads, procs, capture=opts.full)
        session = None
        self.last_summary = None
        if opts.tracing:
            session = EvalSession(
                opts,
                [StageInfo(s.name, s.kind, s.workers) for s in self.stages],
                self.run_evaluators,
                self.reporters,
                threads,
                self.queue_size,
            )
        coros = [self._feed(source, queues[0], opts.tracing)]
        coros += [self._run_stage(s, queues[i], queues[i + 1], ctx) for i, s in enumerate(stages)]
        tasks: list[asyncio.Task] = []
        logger.info("pipeline start: {}", " -> ".join(s.name for s in stages))
        t0, done, failed = time.perf_counter(), 0, 0
        try:
            if session is not None:
                logger.info(
                    "evaluation: run {} mode={} evaluate={}", opts.run_id, opts.mode, opts.evaluate
                )
                await session.start()
            tasks = [asyncio.create_task(self._guard(c, last)) for c in coros]
            while (env := await last.get()) is not _STOP:
                if isinstance(env, _Crash):
                    logger.opt(exception=env.error).error("pipeline crashed: {!r}", env.error)
                    raise env.error
                done += 1
                failed += isinstance(env.payload, Failed)
                if session is not None:
                    await session.add(env.trace)
                yield (env.payload, env.trace) if with_trace else env.payload
            logger.info(
                "pipeline done: {} items ({} failed) in {:.2f}s",
                done,
                failed,
                time.perf_counter() - t0,
            )
            if session is not None:
                self.last_summary = await session.finish()
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for c in coros[len(tasks) :]:
                c.close()  # never started (reporter on_start crashed)
            if session is not None:
                await session.close()  # before the thread pool goes away
            threads.shutdown(wait=False, cancel_futures=True)
            if procs:
                procs.shutdown(wait=False, cancel_futures=True)

    async def collect(
        self,
        source: Iterable | AsyncIterable,
        evaluation: EvalOptions | bool | str | None = None,
        *,
        with_trace: bool = False,
    ) -> list[Any]:
        """Run the pipeline and return all outputs as a list. Arguments as in :meth:`run`."""
        return [x async for x in self.run(source, evaluation, with_trace=with_trace)]

    def run_sync(
        self,
        source: Iterable | AsyncIterable,
        evaluation: EvalOptions | bool | str | None = None,
        *,
        with_trace: bool = False,
    ) -> Iterator[Any]:
        """Blocking version of :meth:`run` for non-async code.

        The event loop runs in a background thread, so this also works where a
        loop is already running (Jupyter, FastAPI handlers). Breaking out of the
        loop early stops the pipeline and cleans up.

        Args:
            source: Sync or async iterable of input items.
            evaluation: Same as in :meth:`run`.
            with_trace: Same as in :meth:`run`.

        Yields:
            Output of the last stage, or :class:`Failed` for items that errored.

        Raises:
            Exception: Anything raised by the source or a stage's setup/teardown.
        """
        out: queue.Queue = queue.Queue(self.queue_size)
        stop = threading.Event()

        def put(msg) -> bool:
            # Block for backpressure, but give up once the consumer has gone away.
            while not stop.is_set():
                try:
                    out.put(msg, timeout=0.05)
                    return True
                except queue.Full:
                    pass
            return False

        async def pump() -> None:
            agen = self.run(source, evaluation, with_trace=with_trace)
            try:
                async for item in agen:
                    if not put(item):
                        return
                put(_DONE)
            except Exception as e:
                put(_Crash(e))
            finally:
                await agen.aclose()

        thread = threading.Thread(
            target=asyncio.run, args=(pump(),), name="ragrock-pipeline", daemon=True
        )
        thread.start()
        finished = False
        try:
            while (msg := out.get()) is not _DONE:
                if isinstance(msg, _Crash):
                    raise msg.error
                yield msg
            finished = True
        finally:
            if not finished:
                logger.debug("pipeline stopped early by the consumer")
            stop.set()
            thread.join()

    def collect_sync(
        self,
        source: Iterable | AsyncIterable,
        evaluation: EvalOptions | bool | str | None = None,
        *,
        with_trace: bool = False,
    ) -> list[Any]:
        """Blocking version of :meth:`collect`."""
        return list(self.run_sync(source, evaluation, with_trace=with_trace))

    def report(self) -> str:
        """Per-stage metrics from the last run, logged at INFO.

        Returns:
            The report table, so it can also be printed or saved.
        """
        w = max(len("stage"), *(len(s.name) for s in self.stages)) + 2
        lines = [f"{'stage':<{w}}{'type':<15}{'workers':>8}{'ok':>6}{'err':>6}{'busy s':>9}"]
        lines += [
            f"{s.name:<{w}}{s.kind:<15}{s.workers:>8}{s.processed:>6}"
            f"{s.errors:>6}{s.busy_time:>9.2f}"
            for s in self.stages
        ]
        table = "\n".join(lines)
        logger.info("stage report\n{}", table)
        return table
