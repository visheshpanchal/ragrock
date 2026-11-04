"""Small text / markdown helpers shared by all extractors."""

from __future__ import annotations

import difflib
import hashlib
import re
import unicodedata
from typing import Iterable, Optional

_WS_RE = re.compile(r"[ \t ]+")
_MANY_NL_RE = re.compile(r"\n{3,}")
_BULLET_RE = re.compile(r"^\s*([•●▪◦‣⁃∙\-\*·])\s+")
_NUMBERED_RE = re.compile(r"^\s*(\(?\d{1,3}[\.\)]|\(?[a-zA-Z][\.\)])\s+")


def normalize_text(text: str) -> str:
    """Unicode-normalise, fix ligatures/hyphenation, collapse whitespace."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)  # de-hyphenate line breaks
    text = _WS_RE.sub(" ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    text = _MANY_NL_RE.sub("\n\n", text)
    return text.strip()


def escape_cell(value: Optional[str]) -> str:
    if value is None:
        return ""
    return normalize_text(str(value)).replace("\n", " ").replace("|", "\\|")


def table_to_markdown(header: Optional[list[str]], rows: list[list[str]]) -> str:
    all_rows = ([header] if header else []) + list(rows)
    if not all_rows:
        return ""
    width = max(len(r) for r in all_rows)
    if width == 0:
        return ""
    pad = lambda r: [escape_cell(c) for c in r] + [""] * (width - len(r))  # noqa: E731
    head = pad(header) if header else pad(all_rows[0])
    body = [pad(r) for r in (rows if header else all_rows[1:])]
    lines = ["| " + " | ".join(head) + " |", "|" + "|".join(["---"] * width) + "|"]
    lines += ["| " + " | ".join(r) + " |" for r in body]
    return "\n".join(lines)


def table_to_text(header: Optional[list[str]], rows: list[list[str]]) -> str:
    all_rows = ([header] if header else []) + list(rows)
    return "\n".join("\t".join(escape_cell(c) for c in r) for r in all_rows)


def detect_list_item(text: str) -> tuple[bool, bool, str]:
    """Return (is_list_item, ordered, text_without_marker)."""
    m = _BULLET_RE.match(text)
    if m:
        return True, False, text[m.end() :].strip()
    m = _NUMBERED_RE.match(text)
    if m and len(text) > len(m.group(0)) + 1:
        return True, True, text  # keep the original number
    return False, False, text


_MD_STRIP = [
    (re.compile(r"<!--.*?-->", re.S), ""),
    (re.compile(r"^```.*?$", re.M), ""),
    (re.compile(r"^#{1,6}\s+", re.M), ""),
    (re.compile(r"^\s*>\s?", re.M), ""),
    (re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$", re.M), ""),
    (re.compile(r"!\[([^\]]*)\]\([^)]*\)"), r"\1"),
    (re.compile(r"\[([^\]]+)\]\([^)]*\)"), r"\1"),
    (re.compile(r"(\*\*|__)(.+?)\1"), r"\2"),
    (re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])"), r"\1"),
    (re.compile(r"`([^`]+)`"), r"\1"),
]


def markdown_to_text(md: str) -> str:
    """Rough markdown -> plain text (used for LLM output)."""
    text = md
    for pattern, repl in _MD_STRIP:
        text = pattern.sub(repl, text)
    lines = []
    for line in text.split("\n"):
        s = line.strip()
        if s.startswith("|") and s.endswith("|"):
            s = "\t".join(c.strip() for c in s.strip("|").split("|"))
        lines.append(s)
    return normalize_text("\n".join(lines))


def join_blocks(blocks: Iterable[str], sep: str = "\n\n") -> str:
    return sep.join(b for b in blocks if b and b.strip())


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def text_similarity(a: str, b: str) -> float:
    """Token-level similarity in [0, 1]; used to cross-check OCR against LLM output."""
    ta, tb = a.lower().split(), b.lower().split()
    if not ta or not tb:
        return 0.0
    return difflib.SequenceMatcher(None, ta, tb, autojunk=False).ratio()


def weighted_confidence(pairs: Iterable[tuple[float, int]]) -> float:
    total = weight = 0.0
    for conf, w in pairs:
        w = max(w, 1)
        total += conf * w
        weight += w
    return round(total / weight, 4) if weight else 0.0
