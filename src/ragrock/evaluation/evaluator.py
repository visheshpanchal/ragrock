"""Item and run evaluators, and the stage that runs them at the end of a pipeline."""

from __future__ import annotations

import asyncio
import inspect
import time
import zlib
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from concurrent.futures import Executor
from typing import TYPE_CHECKING, Any

from ..log import logger
from ..metrics import Trace
from ..stage.stage import AsyncStage, Failed
from .summary import RunSummary

if TYPE_CHECKING:
    from ..pipeline import _Context

Scores = Mapping[str, Any] | float | int | bool | None


class Evaluator(ABC):
    """Scores one item after it has passed through every stage.

    Implement :meth:`evaluate` as a normal or an ``async`` method. Sync
    evaluators run in the pipeline's thread pool, async ones on the event loop
    (best for LLM judges such as ragas). Return a mapping of metric -> value,
    a single number (stored under :attr:`name`), or ``None`` to skip the item.

    Attributes:
        name: Key in ``trace.evaluations`` and the summary. Defaults to the class name.
        requires: Stage name -> metric or capture keys this evaluator reads.
            Unknown stage names raise at pipeline start; items missing a key
            are skipped and counted in ``summary.eval_errors``.
        on_failed: Also evaluate items that failed in a stage.

    Example::

        class RecallAtK(Evaluator):
            requires = {"retrieve": ["retrieved_ids"]}

            def evaluate(self, item, trace):
                got = set(trace.captured("retrieve", "retrieved_ids"))
                want = set(trace.labels["relevant_ids"])
                return {"recall": len(got & want) / len(want)}
    """

    name: str = ""
    requires: Mapping[str, Sequence[str]] = {}
    on_failed: bool = False

    @abstractmethod
    def evaluate(self, item: Any, trace: Trace) -> Scores | Awaitable[Scores]:
        """Score one item. ``item`` is the last stage's output (``None`` in replay)."""

    def setup(self) -> None | Awaitable[None]:
        """Run once before the first item (open clients, load models)."""

    def teardown(self) -> None | Awaitable[None]:
        """Run once after the last item."""


class RunEvaluator(ABC):
    """Scores the whole run once, after the last item.

    Attributes:
        name: Key in ``summary.run_scores``. Defaults to the class name.
        needs_traces: Keep every trace in memory and pass them to
            :meth:`evaluate`. Off by default: the summary already holds
            per-stage and per-evaluator aggregates.
    """

    name: str = ""
    needs_traces: bool = False

    @abstractmethod
    def evaluate(self, summary: RunSummary, traces: list[Trace] | None) -> Any | Awaitable[Any]:
        """Return anything; it is stored in ``summary.run_scores[name]``."""


class FunctionEvaluator(Evaluator):
    """Wraps a plain (sync or async) ``fn(item, trace)`` as an :class:`Evaluator`."""

    def __init__(
        self,
        fn: Callable[[Any, Trace], Any],
        name: str | None = None,
        requires: Mapping[str, Sequence[str]] | None = None,
        on_failed: bool = False,
    ):
        self.fn = fn
        self.name = name or fn.__name__
        self.requires = requires or {}
        self.on_failed = on_failed
        if inspect.iscoroutinefunction(fn):
            self.evaluate = fn  # type: ignore[method-assign]  # keeps async detection

    def evaluate(self, item, trace):
        return self.fn(item, trace)


def evaluator(
    fn: Callable | None = None,
    *,
    name: str | None = None,
    requires: Mapping[str, Sequence[str]] | None = None,
    on_failed: bool = False,
):
    """Decorator that turns a function into an :class:`Evaluator`.

    Example::

        @evaluator(requires={"extract": ["confidence"]})
        def low_confidence(item, trace):
            return {"low": trace.metric("extract", "confidence") < 0.75}
    """

    def wrap(f):
        return FunctionEvaluator(f, name, requires, on_failed)

    return wrap(fn) if fn is not None else wrap


def name_of(ev: Any) -> str:
    return getattr(ev, "name", "") or type(ev).__name__


def as_evaluator(ev: Evaluator | Callable) -> Evaluator:
    if isinstance(ev, Evaluator):
        return ev
    if callable(ev):
        return FunctionEvaluator(ev)
    raise TypeError(f"{ev!r} is not an Evaluator or callable")


def check_requires(evaluators: Iterable[Evaluator], stage_names: Iterable[str]) -> None:
    """Raise ``ValueError`` if an evaluator requires a stage the pipeline doesn't have."""
    names = set(stage_names)
    bad = [
        f"{name_of(ev)} -> {stage!r}"
        for ev in evaluators
        for stage in (ev.requires or {})
        if stage not in names
    ]
    if bad:
        raise ValueError(
            f"evaluator requires unknown stage(s): {', '.join(bad)}; "
            f"pipeline stages are {sorted(names)}"
        )


def _missing(ev: Evaluator, trace: Trace) -> str | None:
    for stage, keys in (ev.requires or {}).items():
        rec = trace.stages.get(stage)
        if rec is None or rec.status != "ok":
            return f"stage {stage!r} has no ok record"
        for k in keys:
            if k not in rec.metrics and k not in rec.capture:
                return f"missing {stage}.{k} (is it captured with mode='full'?)"
    return None


async def call_maybe_async(fn: Callable, *args, threads: Executor | None = None) -> Any:
    """Await ``fn`` if it is async, otherwise run it in ``threads``."""
    if inspect.iscoroutinefunction(fn):
        return await fn(*args)
    out = await asyncio.get_running_loop().run_in_executor(threads, fn, *args)
    if inspect.isawaitable(out):
        out = await out
    return out


def is_sampled(item_id: str, rate: float) -> bool:
    """Deterministic sampling: the same ``item_id`` always gets the same answer."""
    if rate >= 1.0:
        return True
    if rate <= 0.0:
        return False
    return zlib.crc32(item_id.encode()) / 2**32 < rate


def _normalise(name: str, out: Scores) -> dict[str, Any] | None:
    if out is None:
        return None
    if isinstance(out, Mapping):
        return dict(out)
    if isinstance(out, (int, float, bool)):
        return {name: out}
    raise TypeError(f"evaluator {name} returned {type(out).__name__}; return a dict or number")


async def _one(ev: Evaluator, item: Any, trace: Trace, threads: Executor | None) -> None:
    name = name_of(ev)
    if (isinstance(item, Failed) or trace.failed) and not ev.on_failed:
        return
    reason = _missing(ev, trace)
    if reason:
        trace.eval_errors[name] = reason
        return
    try:
        scores = _normalise(name, await call_maybe_async(ev.evaluate, item, trace, threads=threads))
    except Exception as e:
        logger.warning("evaluator {} failed on {}: {!r}", name, trace.item_id, e)
        trace.eval_errors[name] = repr(e)
        return
    if scores is not None:
        trace.evaluations[name] = scores


async def evaluate_trace(
    evaluators: Sequence[Evaluator],
    item: Any,
    trace: Trace,
    threads: Executor | None = None,
) -> Trace:
    """Run every evaluator on one item concurrently; results go into ``trace``.

    An evaluator error never fails the item: it is logged and stored in
    ``trace.eval_errors``.
    """
    await asyncio.gather(*(_one(ev, item, trace, threads) for ev in evaluators))
    return trace


class EvaluationStage(AsyncStage):
    """Runs item evaluators. Added by the pipeline as the last stage when
    ``evaluate=True``; you never add it yourself.

    It receives the item *and* its trace, passes the item through unchanged
    and writes scores to ``trace.evaluations``.
    """

    takes_trace = True

    def __init__(self, evaluators: Sequence[Evaluator], sample: float = 1.0, **kwargs):
        super().__init__(name=kwargs.pop("name", "evaluate"), **kwargs)
        self.evaluators = list(evaluators)
        self.sample = sample

    async def setup(self) -> None:
        for ev in self.evaluators:
            await call_maybe_async(ev.setup)

    async def teardown(self) -> None:
        for ev in self.evaluators:
            await call_maybe_async(ev.teardown)

    async def process(self, item):  # pragma: no cover - the pipeline calls handle_traced()
        return item

    async def handle_traced(self, item: Any, trace: Trace | None, ctx: _Context) -> Any:
        if trace is None:
            return item
        trace.sampled = is_sampled(trace.item_id, self.sample)
        if trace.sampled:
            t0 = time.perf_counter()
            await evaluate_trace(self.evaluators, item, trace, ctx.threads)
            self.busy_time += time.perf_counter() - t0
            self.processed += 1
        return item
