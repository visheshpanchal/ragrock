"""Stage types a :class:`~ragrock.pipeline.Pipeline` can run."""

from __future__ import annotations

import contextvars
import os
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ..log import logger
from ..metrics import Recorder, StageRecord, Trace, _current, _run_recorded

if TYPE_CHECKING:
    from ..pipeline import _Context


@dataclass
class Failed:
    """An item that failed in a stage. Later stages pass it through untouched.

    Attributes:
        stage: Name of the stage that failed.
        item: The input item that caused the failure.
        error: The exception that was raised.
    """

    stage: str
    item: Any
    error: BaseException


class Stage(ABC):
    """Base class for one step of a pipeline.

    Subclasses decide how ``process()`` is executed by implementing ``_execute()``.

    Args:
        name: Display name. Defaults to the class name.
        workers: How many items this stage handles at the same time.
    """

    default_workers = 1

    def __init__(self, name: str | None = None, workers: int | None = None):
        self.name = name or type(self).__name__
        self.workers = workers or self.default_workers
        if self.workers < 1:
            raise ValueError("workers must be >= 1")
        self.reset_metrics()

    @abstractmethod
    def process(self, item: Any) -> Any:
        """Transform one item. Implemented by user subclasses."""

    async def setup(self) -> None:
        """Run once before the first item."""

    async def teardown(self) -> None:
        """Run once after the last item, even on error."""

    def on_error(self, item: Any, exc: Exception) -> Any:
        """Return the value emitted when ``process()`` raises. Defaults to :class:`Failed`."""
        return Failed(self.name, item, exc)

    def metrics(self, item: Any, out: Any) -> dict[str, Any] | None:
        """Extra metrics computed from the input and output of ``process()``.

        Only called when evaluation is on, always in the main process (so it
        works for :class:`ParallelStage` too). Override it to report numbers
        without touching ``process()``. Values are merged with :func:`record`.
        """
        return None

    @property
    def kind(self) -> str:
        """``SyncStage`` / ``AsyncStage`` / ``ParallelStage``, or the class name."""
        for c in type(self).__mro__:
            if c in (SyncStage, AsyncStage, ParallelStage):
                return c.__name__
        return type(self).__name__

    def reset_metrics(self) -> None:
        """Zero the ``processed`` / ``errors`` / ``busy_time`` counters."""
        self.processed = 0
        self.errors = 0
        self.busy_time = 0.0

    @abstractmethod
    async def _execute(self, item: Any, ctx: _Context) -> Any:
        """How to run ``process()`` for this kind of stage."""

    async def handle(self, item: Any, ctx: _Context, trace: Trace | None = None) -> Any:
        """Run one item, record metrics and turn exceptions into ``on_error()`` results.

        Args:
            item: Input item.
            ctx: Pipeline context (event loop and executors).
            trace: When given, a :class:`~ragrock.metrics.StageRecord` is added to it.
        """
        rec = Recorder(ctx.capture) if trace is not None else None
        token = _current.set(rec)
        error = None
        t0 = time.perf_counter()
        try:
            out = await self._execute(item, ctx)
            self.processed += 1
            logger.trace("{}: item done in {:.3f}s", self.name, time.perf_counter() - t0)
        except Exception as e:
            self.errors += 1
            error = e
            logger.warning("{}: item failed: {!r}", self.name, e)
            out = self.on_error(item, e)
        finally:
            _current.reset(token)
        dt = time.perf_counter() - t0
        self.busy_time += dt
        if trace is not None:
            if error is None:
                try:
                    rec.metrics.update(self.metrics(item, out) or {})
                except Exception as e:  # a broken metric must not fail the item
                    logger.warning("{}: metrics() failed: {!r}", self.name, e)
            trace.stages[self.name] = StageRecord(
                self.name,
                self.kind,
                "ok" if error is None else "failed",
                dt,
                rec.metrics,
                rec.capture,
                None if error is None else repr(error),
            )
        return out


class SyncStage(Stage):
    """Blocking code (requests, file I/O, sync DB drivers), run in the thread pool."""

    async def _execute(self, item, ctx: _Context):
        # Copy the context so record() / capture() in the thread reach this item's recorder.
        run = contextvars.copy_context().run
        return await ctx.loop.run_in_executor(ctx.threads, run, self.process, item)


class AsyncStage(Stage):
    """Non-blocking coroutine code, awaited directly on the event loop."""

    @abstractmethod
    async def process(self, item): ...

    async def _execute(self, item, ctx: _Context):
        return await self.process(item)


class ParallelStage(Stage):
    """CPU-bound code, run in the process pool.

    The instance is pickled to the worker, so keep its attributes picklable and
    define the subclass at module top level. Changes made to ``self`` inside
    ``process()`` happen in the child process and are not seen by the parent.
    Defaults to one worker per CPU.
    """

    needs_processes = True
    default_workers = os.cpu_count() or 1

    def __getstate__(self):
        s = self.__dict__.copy()
        for k in ("processed", "errors", "busy_time"):
            s.pop(k, None)
        return s

    async def _execute(self, item, ctx):
        rec = _current.get()
        if rec is None:
            return await ctx.loop.run_in_executor(ctx.processes, self.process, item)
        # The child has its own recorder; its metrics come back with the result.
        out, metrics, capture = await ctx.loop.run_in_executor(
            ctx.processes, _run_recorded, self.process, item, rec.full
        )
        rec.merge(metrics, capture)
        return out
