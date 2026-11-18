"""Per-stage metrics, evaluators and run summaries for pipelines.

Three pieces you plug into a :class:`~ragrock.pipeline.Pipeline`:

* stages **record** numbers with :func:`record` / :func:`capture`;
* **evaluators** score each item (:class:`Evaluator`) or the whole run
  (:class:`RunEvaluator`) after the last stage;
* **reporters** (:class:`Reporter`) decide where traces and the final
  :class:`RunSummary` go: log, file, dashboard, anything.

:class:`EvalOptions` switches it on per run, with no code changes::

    pipe = Pipeline(*stages, evaluators=[RecallAtK()], reporters=[LogReporter()])
    pipe.collect_sync(items)                                  # off (or RAGROCK_EVAL)
    pipe.collect_sync(items, evaluation=EvalOptions(evaluate=True))
"""

from ..metrics import Labeled, StageRecord, Trace, capture, increment, is_recording, record
from .evaluator import (
    EvaluationStage,
    Evaluator,
    FunctionEvaluator,
    RunEvaluator,
    evaluate_trace,
    evaluator,
)
from .options import ENV_MODE, ENV_SAMPLE, EvalOptions
from .replay import areplay, load_run, replay, summarize_run
from .reporter import JsonlReporter, LogReporter, MemoryReporter, Reporter
from .session import EvalSession
from .summary import RunInfo, RunSummary, StageInfo, StageSummary, Stat

__all__ = [
    "ENV_MODE",
    "ENV_SAMPLE",
    "EvalOptions",
    "EvalSession",
    "EvaluationStage",
    "Evaluator",
    "FunctionEvaluator",
    "JsonlReporter",
    "Labeled",
    "LogReporter",
    "MemoryReporter",
    "Reporter",
    "RunEvaluator",
    "RunInfo",
    "RunSummary",
    "StageInfo",
    "StageRecord",
    "StageSummary",
    "Stat",
    "Trace",
    "areplay",
    "capture",
    "evaluate_trace",
    "evaluator",
    "increment",
    "is_recording",
    "load_run",
    "record",
    "replay",
    "summarize_run",
]
