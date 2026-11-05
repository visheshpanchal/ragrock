"""Stage types a :class:`~ragrock.pipeline.Pipeline` can run."""

from __future__ import annotations

import os
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ..log import logger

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

    async def handle(self, item: Any, ctx: _Context) -> Any:
        """Run one item, record metrics and turn exceptions into ``on_error()`` results."""
        t0 = time.perf_counter()
        try:
            out = await self._execute(item, ctx)
            self.processed += 1
            logger.trace("{}: item done in {:.3f}s", self.name, time.perf_counter() - t0)
        except Exception as e:
            self.errors += 1
            logger.warning("{}: item failed: {!r}", self.name, e)
            out = self.on_error(item, e)
        self.busy_time += time.perf_counter() - t0
        return out


class SyncStage(Stage):
    """Blocking code (requests, file I/O, sync DB drivers), run in the thread pool."""

    async def _execute(self, item, ctx: _Context):
        return await ctx.loop.run_in_executor(ctx.threads, self.process, item)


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
        return await ctx.loop.run_in_executor(ctx.processes, self.process, item)
