"""Reporters decide what happens with traces and the final summary.

Subclass :class:`Reporter` to print, plot, push to a dashboard, MLflow,
Langfuse, a database... Every hook may be a normal or an ``async`` method.
Sync hooks run in the pipeline's thread pool, one call at a time, so a slow
reporter never blocks the stages (it only applies backpressure).
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import IO, Any

from ..log import logger
from ..metrics import Trace
from .summary import RunInfo, RunSummary


class Reporter:
    """Base class: override any hook you need. All are optional.

    Hooks are called in this order: :meth:`on_start` once, :meth:`on_trace`
    per item (in output order), :meth:`on_summary` once when the run finished
    normally, and :meth:`close` always (also after a crash or early stop).

    Example::

        class SlackReporter(Reporter):
            async def on_summary(self, summary):
                await post(f"recall {summary.score('recall', 'recall'):.2f}")
    """

    def on_start(self, info: RunInfo) -> Any:
        """The run is starting."""

    def on_trace(self, trace: Trace) -> Any:
        """One item finished (evaluated if evaluation is on)."""

    def on_summary(self, summary: RunSummary) -> Any:
        """The run finished. ``summary`` also ends up in ``pipeline.last_summary``."""

    def close(self) -> Any:
        """Release resources. Always called, even if the run crashed."""


class LogReporter(Reporter):
    """Logs :meth:`RunSummary.table` at INFO. The default reporter.

    Args:
        level: Loguru level name.
    """

    def __init__(self, level: str = "INFO"):
        self.level = level

    def on_summary(self, summary: RunSummary) -> None:
        logger.log(self.level, "evaluation summary\n{}", summary.table())


class MemoryReporter(Reporter):
    """Keeps every trace and the summary in memory. Handy in tests and notebooks.

    Attributes:
        info: The :class:`RunInfo` of the last run.
        traces: Traces of the last run, in output order.
        summary: :class:`RunSummary` of the last run, or ``None``.
    """

    def __init__(self):
        self.info: RunInfo | None = None
        self.traces: list[Trace] = []
        self.summary: RunSummary | None = None

    def on_start(self, info: RunInfo) -> None:
        self.info, self.traces, self.summary = info, [], None

    def on_trace(self, trace: Trace) -> None:
        self.traces.append(trace)

    def on_summary(self, summary: RunSummary) -> None:
        self.summary = summary


class JsonlReporter(Reporter):
    """Writes one JSON line per event to ``<directory>/<run_id>.jsonl``.

    Line types: ``{"type": "start", ...}``, ``{"type": "trace", ...}`` and
    ``{"type": "summary", ...}``. The file can be re-scored later with
    :func:`ragrock.evaluation.replay`.

    Args:
        directory: Folder for run files (created if missing).
        path: Exact file path instead of ``directory`` / ``run_id``.
    """

    def __init__(self, directory: str | Path = "runs", path: str | Path | None = None):
        self.directory = Path(directory)
        self.fixed_path = Path(path) if path else None
        self.path: Path | None = None
        self._fh: IO[str] | None = None

    def _write(self, kind: str, data: dict) -> None:
        if self._fh is not None:
            self._fh.write(json.dumps({"type": kind, **data}, default=str) + "\n")

    def on_start(self, info: RunInfo) -> None:
        self.path = self.fixed_path or self.directory / f"{info.run_id}.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path.open("w", encoding="utf-8")
        self._write("start", asdict(info))

    def on_trace(self, trace: Trace) -> None:
        self._write("trace", trace.to_dict())

    def on_summary(self, summary: RunSummary) -> None:
        self._write("summary", summary.to_dict())

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None
            logger.info("traces written to {}", self.path)
