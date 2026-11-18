"""Clean stage: tidy extracted text with built-in and custom cleaner functions."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Sequence

from ..log import logger
from ..metrics import record
from ..models import Document
from .job import ExtractionJob
from .stage import SyncStage

TextCleaner = Callable[[str], str]
"""Applied to every text / markdown string in the document."""

DocCleaner = Callable[[Document], Document | None]
"""Applied once to the whole document; may edit it in place or return a new one."""

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f​-‍⁠﻿­]")
_HYPHEN_RE = re.compile(r"(\w)-\n(?=[a-z])")
_SPACES_RE = re.compile(r"(?<=\S)[ \t ]{2,}")
_BLANK_LINES_RE = re.compile(r"\n[ \t]*\n(?:[ \t]*\n)+")


def normalize_unicode(text: str) -> str:
    """NFKC-normalise (ligatures like ``ﬁ`` -> ``fi``, full-width -> ASCII)."""
    return unicodedata.normalize("NFKC", text)


def remove_control_chars(text: str) -> str:
    """Drop control, zero-width, BOM and soft-hyphen characters; keep ``\\n`` and ``\\t``."""
    return _CONTROL_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))


def fix_hyphenation(text: str) -> str:
    """Join words split across lines: ``retrie-\\nval`` -> ``retrieval``."""
    return _HYPHEN_RE.sub(r"\1", text)


def collapse_spaces(text: str) -> str:
    """Collapse runs of spaces inside lines and strip trailing spaces; keeps indentation."""
    return "\n".join(_SPACES_RE.sub(" ", line).rstrip() for line in text.split("\n"))


def collapse_blank_lines(text: str) -> str:
    """Replace 2+ blank lines with one."""
    return _BLANK_LINES_RE.sub("\n\n", text).strip()


DEFAULT_CLEANERS: tuple[TextCleaner, ...] = (
    normalize_unicode,
    remove_control_chars,
    fix_hyphenation,
    collapse_spaces,
    collapse_blank_lines,
)


def clean_document(
    doc: Document,
    cleaners: Sequence[TextCleaner] = DEFAULT_CLEANERS,
    doc_cleaners: Sequence[DocCleaner] = (),
) -> Document:
    """Run cleaners over a document in place.

    Text cleaners are applied to the document, page and element text and
    markdown, and to table cells. Doc cleaners then run in order.

    Args:
        doc: Document to clean.
        cleaners: ``str -> str`` functions, applied in order.
        doc_cleaners: ``Document -> Document | None`` functions, applied after.

    Returns:
        The cleaned document.
    """

    def run(s: str) -> str:
        for fn in cleaners:
            s = fn(s)
        return s

    if cleaners:
        doc.text, doc.markdown = run(doc.text), run(doc.markdown)
        for page in doc.pages:
            page.text, page.markdown = run(page.text), run(page.markdown)
            page.word_count = len(page.text.split())
        for el in doc.elements:
            el.text, el.markdown = run(el.text), run(el.markdown)
        for table in doc.tables:
            table.rows = [[run(c) for c in row] for row in table.rows]
            if table.header:
                table.header = [run(c) for c in table.header]
    for fn in doc_cleaners:
        doc = fn(doc) or doc
    return doc


class CleanStage(SyncStage):
    """Clean ``job.document`` with built-in and/or custom functions.

    Args:
        cleaners: Text cleaners to use. ``None`` = :data:`DEFAULT_CLEANERS`;
            pass ``[]`` to disable them.
        extra: More text cleaners, run after ``cleaners``.
        doc_cleaners: Whole-document functions, run last.
        **kwargs: Passed to :class:`~ragrock.stage.Stage`.

    Example::

        def redact_emails(text: str) -> str:
            return re.sub(r"\\S+@\\S+", "[email]", text)

        CleanStage(extra=[redact_emails])
    """

    def __init__(
        self,
        *,
        extra: Iterable[TextCleaner] = (),
        doc_cleaners: Iterable[DocCleaner] = (),
        **kwargs,
    ) -> None:
        super().__init__(**kwargs)
        self.cleaners = (*DEFAULT_CLEANERS, *extra)
        self.doc_cleaners = tuple(doc_cleaners)

    def process(self, job: ExtractionJob) -> ExtractionJob:
        before = len(job.document.text)
        job.document = clean_document(job.document, self.cleaners, self.doc_cleaners)
        after = len(job.document.text)
        logger.debug("{}: cleaned {} -> {} chars", job.label, before, after)
        record("chars_before", before)
        record("chars_after", after)
        record("removed_ratio", 1 - after / before if before else 0.0)
        return job
