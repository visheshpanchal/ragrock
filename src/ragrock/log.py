"""Logging for ragrock, built on loguru.

ragrock is silent by default (a library should not print unless asked). Turn
logs on with :func:`setup_logging`, or set ``RAGROCK_LOG_LEVEL`` in the
environment; the variable also reaches ``ParallelStage`` worker processes.

Levels used:

    TRACE    every item through every stage
    DEBUG    per-document details, stage setup/teardown, registry changes
    INFO     pipeline start/finish summaries and stage reports
    WARNING  an item failed in a stage (the pipeline keeps going)
    ERROR    a document was dropped, or the pipeline crashed

Example::

    from ragrock.log import setup_logging

    setup_logging("DEBUG")                                  # coloured, to stderr
    setup_logging("INFO", sink="ragrock.log", rotation="10 MB", retention=5)
    setup_logging("INFO", serialize=True)                   # JSON lines
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any

from loguru import logger

__all__ = ["DEFAULT_FORMAT", "disable_logging", "logger", "setup_logging", "to_std_logging"]

DEFAULT_FORMAT = (
    "<green>{time:HH:mm:ss.SSS}</green> | <level>{level: <8}</level> | "
    "<cyan>{name}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>"
)

_handler_ids: list[int] = []

logger.disable("ragrock")


def setup_logging(
    level: str | int = "INFO",
    *,
    sink: Any = sys.stderr,
    fmt: str = DEFAULT_FORMAT,
    only_ragrock: bool = True,
    remove_default: bool = True,
    **kwargs: Any,
) -> int:
    """Enable ragrock logs and add a loguru sink for them.

    Calling it again replaces the sink added by the previous call.

    Args:
        level: Minimum level, e.g. ``"DEBUG"``.
        sink: Anything loguru accepts: a stream, a file path, a function or a
            ``logging.Handler``.
        fmt: loguru format string.
        only_ragrock: Only send ragrock records to this sink.
        remove_default: Remove loguru's built-in stderr handler (id 0) so lines
            are not printed twice.
        **kwargs: Passed to ``logger.add`` (``rotation``, ``retention``,
            ``serialize``, ``enqueue``, ``colorize``, ...).

    Returns:
        The loguru handler id.
    """
    logger.enable("ragrock")
    if remove_default:
        try:
            logger.remove(0)
        except ValueError:
            pass
    while _handler_ids:
        try:
            logger.remove(_handler_ids.pop())
        except ValueError:
            pass
    if isinstance(sink, Path):
        sink = str(sink)
    hid = logger.add(
        sink,
        level=level,
        format=fmt,
        filter="ragrock" if only_ragrock else None,
        **kwargs,
    )
    _handler_ids.append(hid)
    return hid


def disable_logging() -> None:
    """Silence ragrock again and remove the sink added by :func:`setup_logging`."""
    logger.disable("ragrock")
    while _handler_ids:
        try:
            logger.remove(_handler_ids.pop())
        except ValueError:
            pass


class _PropagateHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        logging.getLogger(record.name).handle(record)


def to_std_logging(level: str | int = "DEBUG") -> int:
    """Forward ragrock logs to the standard ``logging`` module (Django, pytest caplog, ...).

    Records keep their module name (``ragrock.pipeline`` ...), so existing
    ``logging`` config for the ``ragrock`` logger applies.

    Args:
        level: Minimum level to forward.

    Returns:
        The loguru handler id.
    """
    return setup_logging(level, sink=_PropagateHandler(), fmt="{message}", remove_default=False)


def _from_env() -> int | None:
    level = os.environ.get("RAGROCK_LOG_LEVEL")
    return setup_logging(level.upper()) if level else None


_from_env()
