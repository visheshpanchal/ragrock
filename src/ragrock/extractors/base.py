"""Base class and shared helpers for format-specific extractors."""

from __future__ import annotations

import asyncio
import re
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor

from ..config import ExtractionConfig
from ..models import (
    Document,
    DocumentElement,
    DocumentMetadata,
    ElementType,
    ExtractionMethod,
    PageResult,
    Table,
)
from ..utils import (
    join_blocks,
    markdown_to_text,
    normalize_text,
    table_to_text,
    weighted_confidence,
)


class BaseExtractor(ABC):
    """Every extractor turns raw bytes into a :class:`Document`."""

    def __init__(self, config: ExtractionConfig | None = None) -> None:
        self.config = config or ExtractionConfig()

    @abstractmethod
    def extract(self, data: bytes, metadata: DocumentMetadata) -> Document: ...

    def build_document(
        self,
        metadata: DocumentMetadata,
        pages: list[PageResult],
        warnings: list[str] | None = None,
    ) -> Document:
        cfg = self.config
        md_parts, text_parts, elements, tables = [], [], [], []
        methods: list[ExtractionMethod] = []
        for page in pages:
            if cfg.include_page_markers and len(pages) > 1:
                md_parts.append(f"<!-- page {page.page_number} -->")
            md_parts.append(page.markdown)
            text_parts.append(page.text)
            elements.extend(page.elements)
            tables.extend(e.table for e in page.elements if e.table is not None)
            if page.method not in methods:
                methods.append(page.method)

        doc = Document(
            text=join_blocks(text_parts, cfg.page_separator),
            markdown=join_blocks(md_parts, cfg.page_separator),
            metadata=metadata,
            pages=pages,
            elements=elements,
            tables=tables,
            confidence=weighted_confidence((p.confidence, len(p.text)) for p in pages)
            if pages
            else 0.0,
            methods_used=methods,
            warnings=list(warnings or []),
        )
        for p in pages:
            doc.warnings.extend(f"page {p.page_number}: {w}" for w in p.warnings)
        return doc


class AsyncBaseExtractor(BaseExtractor):
    """An extractor whose work is a coroutine, e.g. a call to a remote OCR or LLM service.

    Implement :meth:`aextract`. :class:`~ragrock.stage.AsyncExtractStage` awaits it
    on the event loop, so many documents can wait on the network at once without a
    thread each. :meth:`extract` runs it to completion, so the extractor also works
    in :class:`~ragrock.stage.ExtractStage`, :class:`~ragrock.stage.ParallelExtractStage`
    and :meth:`~ragrock.extractor.DocumentExtractor.extract`.
    """

    @abstractmethod
    async def aextract(self, data: bytes, metadata: DocumentMetadata) -> Document: ...

    def extract(self, data: bytes, metadata: DocumentMetadata) -> Document:
        """Run :meth:`aextract` to completion from sync code.

        Uses a fresh event loop. If this thread already runs a loop (Jupyter, an
        async web handler), the coroutine runs on a short-lived helper thread.
        """
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.aextract(data, metadata))
        with ThreadPoolExecutor(1, thread_name_prefix="ragrock-aextract") as pool:
            return pool.submit(lambda: asyncio.run(self.aextract(data, metadata))).result()


def render_elements(elements: list[DocumentElement]) -> tuple[str, str]:
    """Join elements into (markdown, text). Consecutive list items are kept tight."""
    md_out: list[str] = []
    txt_out: list[str] = []
    prev_list = False
    for el in elements:
        is_list = el.type == ElementType.LIST_ITEM
        sep = "\n" if (is_list and prev_list) else "\n\n"
        if md_out:
            md_out.append(sep)
            txt_out.append(sep)
        md_out.append(el.markdown)
        txt_out.append(el.text)
        prev_list = is_list
    return "".join(md_out).strip(), "".join(txt_out).strip()


def make_page(
    page_number: int,
    elements: list[DocumentElement],
    method: ExtractionMethod,
    confidence: float,
    **kwargs,
) -> PageResult:
    md, text = render_elements(elements)
    return PageResult(
        page_number=page_number,
        method=method,
        confidence=round(confidence, 4),
        text=text,
        markdown=md,
        elements=elements,
        word_count=len(text.split()),
        **kwargs,
    )


# ---------------------------------------------------------------- markdown parsing
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_LIST_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")
_TABLE_SEP_RE = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


def _split_row(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [c.strip() for c in re.split(r"(?<!\\)\|", line)]


def markdown_to_elements(
    md: str,
    page_number: int | None,
    method: ExtractionMethod,
    confidence: float,
) -> list[DocumentElement]:
    """Parse markdown (e.g. from an LLM) into structured elements."""
    lines = md.replace("\r\n", "\n").split("\n")
    elements: list[DocumentElement] = []
    para: list[str] = []
    common = {"page_number": page_number, "method": method, "confidence": confidence}

    def flush_para() -> None:
        if para:
            raw = "\n".join(para).strip()
            if raw:
                etype = ElementType.QUOTE if raw.startswith(">") else ElementType.PARAGRAPH
                if raw.startswith("[Figure:"):
                    etype = ElementType.IMAGE
                elements.append(
                    DocumentElement(type=etype, text=markdown_to_text(raw), markdown=raw, **common)
                )
            para.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            flush_para()
            i += 1
            continue
        if stripped.startswith("```"):
            flush_para()
            block = [line]
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                block.append(lines[i])
                i += 1
            block.append("```")
            i += 1
            code = "\n".join(block)
            elements.append(
                DocumentElement(
                    type=ElementType.CODE, text="\n".join(block[1:-1]), markdown=code, **common
                )
            )
            continue
        m = _HEADING_RE.match(stripped)
        if m:
            flush_para()
            level = len(m.group(1))
            elements.append(
                DocumentElement(
                    type=ElementType.HEADING,
                    level=level,
                    text=markdown_to_text(m.group(2)),
                    markdown=f"{'#' * level} {m.group(2).strip()}",
                    **common,
                )
            )
            i += 1
            continue
        if (
            stripped.startswith("|")
            and i + 1 < len(lines)
            and _TABLE_SEP_RE.match(lines[i + 1].strip())
        ):
            flush_para()
            header = _split_row(stripped)
            rows = []
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_split_row(lines[i]))
                i += 1
            table = Table(header=header, rows=rows, page_number=page_number)
            elements.append(
                DocumentElement(
                    type=ElementType.TABLE,
                    text=table_to_text(header, rows),
                    markdown=table.markdown,
                    table=table,
                    **common,
                )
            )
            continue
        lm = _LIST_RE.match(line)
        if lm:
            flush_para()
            depth = len(lm.group(1).replace("\t", "  ")) // 2
            elements.append(
                DocumentElement(
                    type=ElementType.LIST_ITEM,
                    level=depth,
                    text=markdown_to_text(lm.group(3)),
                    markdown=line.rstrip(),
                    metadata={"ordered": lm.group(2)[0].isdigit()},
                    **common,
                )
            )
            i += 1
            continue
        para.append(line)
        i += 1
    flush_para()
    return elements


def text_element(
    etype: ElementType,
    text: str,
    *,
    markdown: str | None = None,
    level: int | None = None,
    **kwargs,
) -> DocumentElement | None:
    """Create an element from plain text, building markdown if not given."""
    text = text.strip("\n").rstrip() if etype == ElementType.CODE else normalize_text(text)
    if not text.strip():
        return None
    if markdown is None:
        if etype in (ElementType.HEADING, ElementType.TITLE):
            lvl = level or 1
            markdown = f"{'#' * lvl} {text.replace(chr(10), ' ')}"
        elif etype == ElementType.LIST_ITEM:
            markdown = f"{'  ' * (level or 0)}- {text}"
        elif etype == ElementType.QUOTE:
            markdown = "\n".join(f"> {ln}" for ln in text.split("\n"))
        elif etype == ElementType.CODE:
            markdown = f"```\n{text}\n```"
        else:
            markdown = text
    return DocumentElement(type=etype, text=text, markdown=markdown, level=level, **kwargs)
