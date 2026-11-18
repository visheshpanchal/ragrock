"""Run-level summary built from item traces."""

from __future__ import annotations

import hashlib
import math
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any

from ..metrics import Trace


@dataclass
class StageInfo:
    """Static description of a stage in a run."""

    name: str
    kind: str
    workers: int


@dataclass
class RunInfo:
    """Passed to :meth:`Reporter.on_start`; also part of :class:`RunSummary`.

    Attributes:
        run_id: Unique id of the run.
        stages: Stages in execution order.
        mode: Tracing mode (``stats`` / ``full``).
        evaluate: Whether evaluators run.
        sample: Fraction of items evaluated.
        tags: User tags from :class:`EvalOptions`.
        fingerprint: Hash of stage names, kinds and workers. Equal fingerprints
            mean the same pipeline shape, so runs are comparable.
        started_at: Unix time the run started.
    """

    run_id: str
    stages: list[StageInfo]
    mode: str = "stats"
    evaluate: bool = False
    sample: float = 1.0
    tags: dict[str, Any] = field(default_factory=dict)
    fingerprint: str = ""
    started_at: float = 0.0

    def __post_init__(self):
        if not self.fingerprint:
            shape = "|".join(f"{s.name}:{s.kind}:{s.workers}" for s in self.stages)
            self.fingerprint = hashlib.sha1(shape.encode()).hexdigest()[:12]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> RunInfo:
        d = dict(d)
        d["stages"] = [StageInfo(**s) for s in d.get("stages", [])]
        return cls(**d)


class Stat:
    """Streaming aggregate of one metric.

    Numbers (and bools, as 0/1) get count / mean / min / max; strings get value
    counts. Other values are ignored.
    """

    __slots__ = ("count", "max", "min", "total", "values")

    def __init__(self):
        self.count = 0
        self.total = 0.0
        self.min = math.inf
        self.max = -math.inf
        self.values: Counter[str] = Counter()

    def add(self, v: Any) -> None:
        if isinstance(v, (bool, int, float)) and not (isinstance(v, float) and math.isnan(v)):
            v = float(v)
            self.count += 1
            self.total += v
            self.min = min(self.min, v)
            self.max = max(self.max, v)
        elif isinstance(v, str):
            self.values[v] += 1

    @property
    def mean(self) -> float | None:
        return self.total / self.count if self.count else None

    def to_dict(self) -> dict[str, Any]:
        if self.count:
            return {"count": self.count, "mean": self.mean, "min": self.min, "max": self.max}
        return {"values": dict(self.values)}

    def __repr__(self) -> str:
        return f"Stat({self})"

    def __str__(self) -> str:
        if self.count:
            return f"mean={self.mean:.4g} min={self.min:.4g} max={self.max:.4g} n={self.count}"
        return ", ".join(f"{k}={n}" for k, n in self.values.most_common(5))


def _pct(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    return sorted_vals[min(len(sorted_vals) - 1, max(0, math.ceil(q * len(sorted_vals)) - 1))]


@dataclass
class StageSummary:
    """Aggregated numbers for one stage.

    Attributes:
        ok / failed / skipped: Item counts by status.
        total_time: Sum of item durations (busy time).
        p50 / p95 / max_time: Item latency in seconds.
        metrics: Metric name -> :class:`Stat`.
    """

    name: str
    kind: str = ""
    workers: int = 1
    ok: int = 0
    failed: int = 0
    skipped: int = 0
    total_time: float = 0.0
    p50: float = 0.0
    p95: float = 0.0
    max_time: float = 0.0
    metrics: dict[str, Stat] = field(default_factory=dict)

    @property
    def items(self) -> int:
        return self.ok + self.failed + self.skipped

    @property
    def mean_time(self) -> float:
        n = self.ok + self.failed
        return self.total_time / n if n else 0.0

    def to_dict(self) -> dict[str, Any]:
        d = {k: v for k, v in vars(self).items() if k != "metrics"}
        d["metrics"] = {k: s.to_dict() for k, s in self.metrics.items()}
        return d


@dataclass
class RunSummary:
    """Final result of a traced run, given to :meth:`Reporter.on_summary`.

    Also available as ``pipeline.last_summary`` after the run.

    Attributes:
        info: :class:`RunInfo` of the run.
        items / failed / evaluated: Item counts.
        duration: Wall-clock seconds of the run.
        stages: Stage name -> :class:`StageSummary`.
        scores: Evaluator name -> metric name -> :class:`Stat` over all items.
        eval_errors: Evaluator name -> number of items it failed or skipped.
        run_scores: :class:`RunEvaluator` name -> its result.
        extra: Free space for reporters or run evaluators to add anything.
    """

    info: RunInfo
    items: int = 0
    failed: int = 0
    evaluated: int = 0
    duration: float = 0.0
    stages: dict[str, StageSummary] = field(default_factory=dict)
    scores: dict[str, dict[str, Stat]] = field(default_factory=dict)
    eval_errors: dict[str, int] = field(default_factory=dict)
    run_scores: dict[str, Any] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def run_id(self) -> str:
        return self.info.run_id

    def score(self, evaluator: str, metric: str) -> float | None:
        """Mean of one evaluator metric, or ``None`` if never produced."""
        s = self.scores.get(evaluator, {}).get(metric)
        return s.mean if s else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "info": asdict(self.info),
            "items": self.items,
            "failed": self.failed,
            "evaluated": self.evaluated,
            "duration": self.duration,
            "stages": {n: s.to_dict() for n, s in self.stages.items()},
            "scores": {e: {m: s.to_dict() for m, s in ms.items()} for e, ms in self.scores.items()},
            "eval_errors": self.eval_errors,
            "run_scores": self.run_scores,
            "extra": self.extra,
        }

    def table(self) -> str:
        """Human-readable summary: stage table, metrics and evaluator scores."""
        names = list(self.stages)
        w = max([len("stage"), *map(len, names)]) + 2
        lines = [
            f"run {self.run_id}  ({self.items} items, {self.failed} failed, "
            f"{self.evaluated} evaluated, {self.duration:.2f}s)",
            f"{'stage':<{w}}{'type':<15}{'ok':>6}{'err':>6}{'skip':>6}{'mean s':>9}{'p95 s':>9}",
        ]
        for s in self.stages.values():
            lines.append(
                f"{s.name:<{w}}{s.kind:<15}{s.ok:>6}{s.failed:>6}{s.skipped:>6}"
                f"{s.mean_time:>9.3f}{s.p95:>9.3f}"
            )
        for s in self.stages.values():
            for m, st in s.metrics.items():
                lines.append(f"  {s.name}.{m}: {st}")
        if self.scores or self.eval_errors:
            lines.append("scores")
            for e, ms in self.scores.items():
                for m, st in ms.items():
                    lines.append(f"  {e}.{m}: {st}")
            for e, n in self.eval_errors.items():
                lines.append(f"  {e}: {n} item(s) failed or skipped")
        for e, v in self.run_scores.items():
            lines.append(f"run {e}: {v}")
        return "\n".join(lines)


class Aggregator:
    """Builds a :class:`RunSummary` one trace at a time (no traces kept)."""

    def __init__(self, info: RunInfo):
        self.summary = RunSummary(info)
        for s in info.stages:
            self.summary.stages[s.name] = StageSummary(s.name, s.kind, s.workers)
        self._times: dict[str, list[float]] = {s.name: [] for s in info.stages}

    def add(self, trace: Trace) -> None:
        sm = self.summary
        sm.items += 1
        sm.failed += trace.failed
        for name, r in trace.stages.items():
            st = sm.stages.get(name)
            if st is None:  # stage unknown to info (replay of an old file)
                st = sm.stages[name] = StageSummary(name, r.kind)
                self._times[name] = []
            if r.status == "ok":
                st.ok += 1
            elif r.status == "failed":
                st.failed += 1
            else:
                st.skipped += 1
                continue
            st.total_time += r.duration
            self._times[name].append(r.duration)
            for k, v in r.metrics.items():
                st.metrics.setdefault(k, Stat()).add(v)
        if trace.evaluations:
            sm.evaluated += 1
        for ev, scores in trace.evaluations.items():
            bucket = sm.scores.setdefault(ev, {})
            for k, v in scores.items():
                bucket.setdefault(k, Stat()).add(v)
        for ev in trace.eval_errors:
            sm.eval_errors[ev] = sm.eval_errors.get(ev, 0) + 1

    def finish(self, duration: float) -> RunSummary:
        sm = self.summary
        sm.duration = duration
        for name, times in self._times.items():
            times.sort()
            st = sm.stages[name]
            st.p50, st.p95 = _pct(times, 0.5), _pct(times, 0.95)
            st.max_time = times[-1] if times else 0.0
        return sm
