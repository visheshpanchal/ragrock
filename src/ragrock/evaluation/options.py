"""When and how much to trace / evaluate a pipeline run."""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Literal

Mode = Literal["off", "stats", "full"]

ENV_MODE = "RAGROCK_EVAL"
ENV_SAMPLE = "RAGROCK_EVAL_SAMPLE"

_TRUE = {"1", "true", "yes", "on", "eval", "evaluate"}
_FALSE = {"", "0", "false", "no", "off"}


@dataclass(frozen=True)
class EvalOptions:
    """Controls tracing and evaluation for one run.

    Args:
        mode: ``"off"`` no tracing (zero overhead), ``"stats"`` per-stage metrics
            from :func:`~ragrock.metrics.record`, ``"full"`` also keeps
            :func:`~ragrock.metrics.capture` data for evaluators. Defaults to
            ``"full"`` when ``evaluate=True``, else ``"stats"``.
        evaluate: Run the pipeline's item and run evaluators.
        sample: Fraction of items to evaluate (``0.1`` = 10%). Sampling is
            deterministic per ``item_id``, so reruns evaluate the same items.
        workers: Items evaluated at the same time.
        run_id: Id for this run. Defaults to a timestamp plus a short random part.
        tags: Free-form labels stored with the summary, e.g. ``{"model": "claude-opus-5-5"}``.

    Shorthands accepted wherever ``EvalOptions`` is: ``True`` (full + evaluate),
    ``False`` (off), or a mode string (``"stats"``).
    """

    mode: Mode | None = None
    evaluate: bool = False
    sample: float = 1.0
    workers: int = 4
    run_id: str | None = None
    tags: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if self.mode is None:
            object.__setattr__(self, "mode", "full" if self.evaluate else "stats")
        if self.mode not in ("off", "stats", "full"):
            raise ValueError(f"mode must be 'off', 'stats' or 'full', not {self.mode!r}")
        if not 0.0 <= self.sample <= 1.0:
            raise ValueError("sample must be between 0 and 1")
        if self.workers < 1:
            raise ValueError("workers must be >= 1")
        if self.evaluate and self.mode == "off":
            object.__setattr__(self, "mode", "full")

    @property
    def tracing(self) -> bool:
        return self.mode != "off"

    @property
    def full(self) -> bool:
        return self.mode == "full"

    @classmethod
    def off(cls) -> EvalOptions:
        return cls(mode="off")

    @classmethod
    def from_env(cls, environ: dict[str, str] | None = None) -> EvalOptions:
        """Read ``RAGROCK_EVAL`` (off / stats / full / 1) and ``RAGROCK_EVAL_SAMPLE``.

        Unset means off. ``1`` / ``true`` / ``eval`` mean full + evaluate.
        """
        env = os.environ if environ is None else environ
        raw = env.get(ENV_MODE, "").strip().lower()
        sample = float(env.get(ENV_SAMPLE, "1") or 1)
        if raw in _FALSE:
            return cls(mode="off", sample=sample)
        if raw in _TRUE:
            return cls(mode="full", evaluate=True, sample=sample)
        if raw in ("stats", "full"):
            return cls(mode=raw, sample=sample)
        raise ValueError(f"{ENV_MODE}={raw!r}: use off, stats, full or 1")

    @classmethod
    def coerce(cls, value: EvalOptions | bool | str | None) -> EvalOptions | None:
        """Turn the shorthands into ``EvalOptions``; ``None`` stays ``None``."""
        if value is None or isinstance(value, EvalOptions):
            return value
        if value is True:
            return cls(mode="full", evaluate=True)
        if value is False:
            return cls.off()
        if isinstance(value, str):
            return cls(mode=value)  # type: ignore[arg-type]
        raise TypeError(f"evaluation must be EvalOptions, bool or str, not {type(value)!r}")

    def with_run_id(self) -> EvalOptions:
        """Copy with ``run_id`` filled in."""
        if self.run_id:
            return self
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        return replace(self, run_id=f"{stamp}-{uuid.uuid4().hex[:6]}")


def resolve(
    run_value: EvalOptions | bool | str | None, pipeline_value: EvalOptions | bool | str | None
) -> EvalOptions:
    """Pick the options for a run: ``run()`` argument > ``Pipeline()`` argument > environment."""
    for v in (run_value, pipeline_value):
        opts = EvalOptions.coerce(v)
        if opts is not None:
            return opts
    return EvalOptions.from_env()
