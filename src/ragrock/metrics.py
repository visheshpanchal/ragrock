"""Per-item stage metrics: what each stage recorded about each item.

Stage code calls :func:`record` / :func:`capture` from inside ``process()``. The
call is a no-op unless the pipeline runs with evaluation enabled, so stages can
call it unconditionally. It works the same in sync, async and parallel stages.

This module has no dependencies on the rest of ragrock so stages can import it
without import cycles. Evaluators, summaries and reporters live in
:mod:`ragrock.evaluation`.
"""

from __future__ import annotations

import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Literal

Status = Literal["ok", "failed", "skipped"]


class Recorder:
    """Collects the metrics of one item in one stage.

    Args:
        full: Keep :func:`capture` data too (``mode="full"``).
    """

    __slots__ = ("capture", "full", "metrics")

    def __init__(self, full: bool = False):
        self.full = full
        self.metrics: dict[str, Any] = {}
        self.capture: dict[str, Any] = {}

    def merge(self, metrics: dict[str, Any], capture: dict[str, Any]) -> None:
        self.metrics.update(metrics)
        if self.full:
            self.capture.update(capture)


_current: ContextVar[Recorder | None] = ContextVar("ragrock_recorder", default=None)


def record(name: str, value: Any) -> None:
    """Record a small metric (number, bool or short string) for the current item.

    Numbers are averaged in the run summary, bools become rates and strings are
    counted. Does nothing when evaluation is off.

    Example::

        class Retrieve(AsyncStage):
            async def process(self, q):
                hits = await self.index.search(q.text, k=10)
                record("top_score", hits[0].score)
                return hits
    """
    rec = _current.get()
    if rec is not None:
        rec.metrics[name] = value


def increment(name: str, by: int | float = 1) -> None:
    """Add ``by`` to a counter metric for the current item."""
    rec = _current.get()
    if rec is not None:
        rec.metrics[name] = rec.metrics.get(name, 0) + by


def capture(name: str, value: Any) -> None:
    """Keep heavier data for evaluators (retrieved ids, contexts, answers).

    Only stored with ``mode="full"``; dropped otherwise. Keep values
    JSON-serialisable if you use :class:`~ragrock.evaluation.JsonlReporter`.
    """
    rec = _current.get()
    if rec is not None and rec.full:
        rec.capture[name] = value


def is_recording() -> bool:
    """``True`` inside a stage when evaluation is on. Use it to skip costly metrics."""
    return _current.get() is not None


def _run_recorded(fn, item, full: bool) -> tuple[Any, dict, dict]:
    """Call ``fn(item)`` with a fresh recorder (used in worker processes)."""
    rec = Recorder(full)
    token = _current.set(rec)
    try:
        return fn(item), rec.metrics, rec.capture
    finally:
        _current.reset(token)


@dataclass
class StageRecord:
    """What happened to one item in one stage.

    Attributes:
        stage: Stage name.
        kind: ``SyncStage`` / ``AsyncStage`` / ``ParallelStage`` or the class name.
        status: ``ok``, ``failed``, or ``skipped`` (the item had already failed).
        duration: Seconds spent in the stage.
        metrics: Values from :func:`record` and :meth:`Stage.metrics`.
        capture: Values from :func:`capture` (``mode="full"`` only).
        error: ``repr()`` of the exception when ``status == "failed"``.
    """

    stage: str
    kind: str
    status: Status = "ok"
    duration: float = 0.0
    metrics: dict[str, Any] = field(default_factory=dict)
    capture: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"


@dataclass
class Trace:
    """Everything recorded about one item as it moved through the pipeline.

    Evaluators receive it together with the final item.

    Attributes:
        item_id: Stable id: :class:`Labeled` ``id`` or the input position.
        labels: Ground truth from :class:`Labeled` (expected answer, relevant ids...).
        stages: Stage name -> :class:`StageRecord`, in execution order.
        evaluations: Evaluator name -> scores, filled by the evaluation stage.
        eval_errors: Evaluator name -> reason it failed or was skipped.
        sampled: ``False`` if sampling excluded this item from evaluation.
        started: Wall-clock time the item entered the pipeline.
    """

    item_id: str
    labels: dict[str, Any] = field(default_factory=dict)
    stages: dict[str, StageRecord] = field(default_factory=dict)
    evaluations: dict[str, dict[str, Any]] = field(default_factory=dict)
    eval_errors: dict[str, str] = field(default_factory=dict)
    sampled: bool = True
    started: float = field(default_factory=time.time)

    @property
    def failed(self) -> bool:
        """``True`` if any stage failed for this item."""
        return any(r.status == "failed" for r in self.stages.values())

    @property
    def duration(self) -> float:
        """Total seconds spent in stages."""
        return sum(r.duration for r in self.stages.values())

    def metric(self, stage: str, name: str, default: Any = None) -> Any:
        """Shortcut for ``trace.stages[stage].metrics[name]`` with a default."""
        rec = self.stages.get(stage)
        return rec.metrics.get(name, default) if rec else default

    def captured(self, stage: str, name: str, default: Any = None) -> Any:
        """Shortcut for ``trace.stages[stage].capture[name]`` with a default."""
        rec = self.stages.get(stage)
        return rec.capture.get(name, default) if rec else default

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "labels": self.labels,
            "stages": {n: vars(r).copy() for n, r in self.stages.items()},
            "evaluations": self.evaluations,
            "eval_errors": self.eval_errors,
            "sampled": self.sampled,
            "started": self.started,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Trace:
        return cls(
            item_id=d["item_id"],
            labels=d.get("labels") or {},
            stages={n: StageRecord(**r) for n, r in (d.get("stages") or {}).items()},
            evaluations=d.get("evaluations") or {},
            eval_errors=d.get("eval_errors") or {},
            sampled=d.get("sampled", True),
            started=d.get("started", 0.0),
        )


@dataclass
class Labeled:
    """Wrap a source item to attach ground truth for evaluators.

    The pipeline unwraps it: stages see ``item``, evaluators see ``labels`` in
    ``trace.labels``. Works (and is simply unwrapped) when evaluation is off.

    Example::

        pipe.run([Labeled(job, {"relevant_ids": ["a", "b"]}, id="q1"), ...])
    """

    item: Any
    labels: dict[str, Any] = field(default_factory=dict)
    id: str | None = None
