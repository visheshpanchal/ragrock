"""Streaming pipeline that runs sync, async and parallel stages concurrently."""

from __future__ import annotations

import asyncio
import queue
import threading
import time
from collections.abc import AsyncIterable, AsyncIterator, Iterable, Iterator
from concurrent.futures import Executor, ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from .log import logger
from .stage import Failed, Stage

_STOP = object()
_DONE = object()


@dataclass
class _Context:
    loop: asyncio.AbstractEventLoop
    threads: Executor
    processes: Executor | None


@dataclass
class _Crash:
    error: BaseException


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

    Example::

        pipe = Pipeline(Load(), Parse(workers=4), Embed())

        async for out in pipe.run(paths):  # async code
            ...
        for out in pipe.run_sync(paths):   # sync code (scripts, Jupyter, Flask)
            ...
    """

    def __init__(
        self,
        *stages: Stage,
        queue_size: int = 100,
        threads: int = 16,
        processes: int | None = None,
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

    async def _worker(self, stage, inq, outq, ctx):
        while (item := await inq.get()) is not _STOP:
            if isinstance(item, Failed):
                await outq.put(item)
            else:
                await outq.put(await stage.handle(item, ctx))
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
    async def _feed(source, q):
        if hasattr(source, "__aiter__"):
            async for x in source:
                await q.put(x)
        else:
            for x in source:
                await q.put(x)
        await q.put(_STOP)

    @staticmethod
    async def _guard(coro, outq):
        # Surface crashes (bad source, setup/teardown errors) instead of hanging the consumer.
        try:
            await coro
        except Exception as e:
            await outq.put(_Crash(e))

    async def run(self, source: Iterable | AsyncIterable) -> AsyncIterator[Any]:
        """Stream ``source`` through all stages.

        Args:
            source: Sync or async iterable of input items.

        Yields:
            Output of the last stage, or :class:`Failed` for items that errored.

        Raises:
            Exception: Anything raised by the source or a stage's setup/teardown.
        """
        queues = [asyncio.Queue(self.queue_size) for _ in range(len(self.stages) + 1)]
        last = queues[-1]
        need_proc = any(getattr(s, "needs_processes", False) for s in self.stages)
        threads = ThreadPoolExecutor(self._n_threads)
        procs = ProcessPoolExecutor(self._n_procs) if need_proc else None
        ctx = _Context(asyncio.get_running_loop(), threads, procs)
        coros = [self._feed(source, queues[0])]
        coros += [
            self._run_stage(s, queues[i], queues[i + 1], ctx) for i, s in enumerate(self.stages)
        ]
        tasks = [asyncio.create_task(self._guard(c, last)) for c in coros]
        logger.info("pipeline start: {}", " -> ".join(s.name for s in self.stages))
        t0, done, failed = time.perf_counter(), 0, 0
        try:
            while (out := await last.get()) is not _STOP:
                if isinstance(out, _Crash):
                    logger.opt(exception=out.error).error("pipeline crashed: {!r}", out.error)
                    raise out.error
                done += 1
                failed += isinstance(out, Failed)
                yield out
            logger.info(
                "pipeline done: {} items ({} failed) in {:.2f}s",
                done,
                failed,
                time.perf_counter() - t0,
            )
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            threads.shutdown(wait=False, cancel_futures=True)
            if procs:
                procs.shutdown(wait=False, cancel_futures=True)

    async def collect(self, source: Iterable | AsyncIterable) -> list[Any]:
        """Run the pipeline and return all outputs as a list."""
        return [x async for x in self.run(source)]

    def run_sync(self, source: Iterable | AsyncIterable) -> Iterator[Any]:
        """Blocking version of :meth:`run` for non-async code.

        The event loop runs in a background thread, so this also works where a
        loop is already running (Jupyter, FastAPI handlers). Breaking out of the
        loop early stops the pipeline and cleans up.

        Args:
            source: Sync or async iterable of input items.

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
            agen = self.run(source)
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

    def collect_sync(self, source: Iterable | AsyncIterable) -> list[Any]:
        """Blocking version of :meth:`collect`."""
        return list(self.run_sync(source))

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
