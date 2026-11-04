"""HTML extraction with BeautifulSoup: boilerplate removal + structure-aware markdown."""

from __future__ import annotations

import re
import time
from typing import Optional

from ..models import (
    Document,
    DocumentElement,
    DocumentMetadata,
    ElementType,
    ExtractionMethod,
    Table,
)
from ..utils import normalize_text, table_to_text
from .base import BaseExtractor, make_page, text_element

_BLOCK_TAGS = {
    "p",
    "div",
    "section",
    "article",
    "main",
    "header",
    "footer",
    "aside",
    "nav",
    "ul",
    "ol",
    "li",
    "table",
    "pre",
    "blockquote",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "figure",
    "figcaption",
    "dl",
    "dt",
    "dd",
    "details",
    "summary",
    "address",
    "body",
    "form",
    "fieldset",
    "center",
}
_INLINE_WS = re.compile(r"[ \t\r\n ]+")


class HTMLExtractor(BaseExtractor):
    def extract(self, data: bytes, metadata: DocumentMetadata) -> Document:
        from bs4 import BeautifulSoup, Comment

        t0 = time.perf_counter()
        soup = BeautifulSoup(data, "lxml")
        self._fill_metadata(soup, metadata)

        for c in soup.find_all(string=lambda s: isinstance(s, Comment)):
            c.extract()
        for tag in soup.find_all(self.config.html_remove_tags):
            tag.decompose()
        for tag in soup.select(
            '[hidden], [aria-hidden="true"], [style*="display:none"], [style*="display: none"]'
        ):
            tag.decompose()

        root = soup.find("main") or soup.find("article") or soup.body or soup
        self._elements: list[DocumentElement] = []
        self._walk(root, list_depth=-1)

        page = make_page(
            1, self._elements, ExtractionMethod.NATIVE, 1.0, methods_tried=[ExtractionMethod.NATIVE]
        )
        doc = self.build_document(metadata, [page])
        doc.stats.pages_native = 1
        doc.stats.duration_seconds = round(time.perf_counter() - t0, 3)
        return doc

    # ------------------------------------------------------------------- walking
    def _add(self, el: Optional[DocumentElement]) -> None:
        if el is not None:
            self._elements.append(el)

    def _walk(self, node, list_depth: int) -> None:
        from bs4 import NavigableString, Tag

        inline_buf: list = []

        def flush() -> None:
            if inline_buf:
                md = self._inline_md_nodes(inline_buf)
                txt = self._inline_text_nodes(inline_buf)
                inline_buf.clear()
                if txt.strip():
                    self._add(
                        text_element(
                            ElementType.PARAGRAPH, txt, markdown=normalize_text(md), page_number=1
                        )
                    )

        for child in node.children:
            if isinstance(child, NavigableString):
                inline_buf.append(child)
                continue
            if not isinstance(child, Tag):
                continue
            name = child.name.lower()
            if name not in _BLOCK_TAGS and not self._has_block_child(child):
                if name == "img":
                    flush()
                    self._image(child)
                else:
                    inline_buf.append(child)
                continue

            flush()
            if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
                txt = self._inline_text_nodes([child])
                self._add(text_element(ElementType.HEADING, txt, level=int(name[1]), page_number=1))
            elif name in ("ul", "ol"):
                self._list(child, list_depth + 1, ordered=name == "ol")
            elif name == "table":
                self._table(child)
            elif name == "pre":
                code = child.get_text()
                lang = ""
                code_tag = child.find("code")
                if code_tag is not None:
                    for cls in code_tag.get("class", []):
                        if cls.startswith(("language-", "lang-")):
                            lang = cls.split("-", 1)[1]
                self._add(
                    text_element(
                        ElementType.CODE,
                        code,
                        markdown=f"```{lang}\n{code.strip(chr(10))}\n```",
                        page_number=1,
                    )
                )
            elif name == "blockquote" and not self._has_block_child(child, exclude={"p"}):
                paras = child.find_all("p") or [child]
                txt = "\n".join(self._inline_text_nodes([p]) for p in paras)
                self._add(text_element(ElementType.QUOTE, txt, page_number=1))
            elif name == "hr":
                continue
            elif name in ("dt",):
                txt = self._inline_text_nodes([child])
                self._add(
                    text_element(
                        ElementType.PARAGRAPH,
                        txt,
                        markdown=f"**{normalize_text(txt)}**",
                        page_number=1,
                    )
                )
            elif name == "figcaption":
                txt = self._inline_text_nodes([child])
                self._add(
                    text_element(
                        ElementType.PARAGRAPH,
                        txt,
                        markdown=f"*{normalize_text(txt)}*",
                        page_number=1,
                    )
                )
            elif name == "p" and not self._has_block_child(child):
                md = self._inline_md_nodes([child])
                txt = self._inline_text_nodes([child])
                self._add(
                    text_element(
                        ElementType.PARAGRAPH, txt, markdown=normalize_text(md), page_number=1
                    )
                )
            else:
                self._walk(child, list_depth)
        flush()

    @staticmethod
    def _has_block_child(tag, exclude: frozenset | set = frozenset()) -> bool:
        from bs4 import Tag

        return any(
            isinstance(d, Tag) and d.name in _BLOCK_TAGS and d.name not in exclude
            for d in tag.descendants
        )

    # -------------------------------------------------------------------- inline
    _BR = "\x00BR\x00"

    def _raw_text(self, nodes) -> str:
        from bs4 import NavigableString, Tag

        out = []
        for n in nodes:
            if isinstance(n, NavigableString):
                out.append(str(n))
            elif isinstance(n, Tag):
                out.append(self._BR if n.name == "br" else self._raw_text(list(n.children)))
        return "".join(out)

    def _inline_text_nodes(self, nodes) -> str:
        # source newlines are just whitespace in HTML; only <br> creates a line break
        return _INLINE_WS.sub(" ", self._raw_text(nodes)).replace(self._BR, "\n")

    def _inline_md_nodes(self, nodes) -> str:
        from bs4 import NavigableString, Tag

        out: list[str] = []
        for n in nodes:
            if isinstance(n, NavigableString):
                out.append(_INLINE_WS.sub(" ", str(n)))
                continue
            if not isinstance(n, Tag):
                continue
            name = n.name
            if name == "br":
                out.append("  \n")
                continue
            inner = self._inline_md_nodes(list(n.children))
            core = inner.strip()
            if not core:
                out.append(inner)
                continue
            if name in ("strong", "b"):
                out.append(f" **{core}** ")
            elif name in ("em", "i"):
                out.append(f" *{core}* ")
            elif name == "code":
                out.append(f" `{core}` ")
            elif (
                name == "a"
                and self.config.html_keep_links
                and n.get("href", "").startswith(("http", "/", "mailto"))
            ):
                out.append(f" [{core}]({n['href']}) ")
            elif name in ("sup",):
                out.append(f"^{core}")
            else:
                out.append(inner)
        md = "".join(out)
        md = re.sub(r" +([.,;:!?)])", r"\1", md)
        return re.sub(r"[ \t]+", " ", md)

    # -------------------------------------------------------------------- blocks
    def _image(self, img) -> None:
        alt = (img.get("alt") or "").strip()
        if alt:
            self._add(
                text_element(
                    ElementType.IMAGE,
                    alt,
                    markdown=f"[Image: {alt}]",
                    page_number=1,
                    metadata={"src": img.get("src")},
                )
            )

    def _list(self, lst, depth: int, ordered: bool) -> None:
        from bs4 import Tag

        idx = int(lst.get("start", 1)) if ordered and str(lst.get("start", "1")).isdigit() else 1
        for li in lst.find_all("li", recursive=False):
            nested = [c for c in li.children if isinstance(c, Tag) and c.name in ("ul", "ol")]
            own = [c for c in li.children if not (isinstance(c, Tag) and c.name in ("ul", "ol"))]
            txt = normalize_text(self._inline_text_nodes(own)).replace("\n", " ")
            md = normalize_text(self._inline_md_nodes(own)).replace("\n", " ")
            if txt:
                marker = f"{idx}." if ordered else "-"
                self._add(
                    text_element(
                        ElementType.LIST_ITEM,
                        txt,
                        markdown=f"{'  ' * depth}{marker} {md}",
                        level=depth,
                        page_number=1,
                        metadata={"ordered": ordered},
                    )
                )
            idx += 1
            for sub in nested:
                self._list(sub, depth + 1, ordered=sub.name == "ol")

    def _table(self, table) -> None:
        rows: list[list[str]] = []
        header: Optional[list[str]] = None
        caption = table.find("caption")
        cap_txt = normalize_text(caption.get_text(" ")) if caption else None
        for tr in table.find_all("tr"):
            if tr.find_parent("table") is not table:
                continue  # nested table
            cells = tr.find_all(["th", "td"], recursive=False)
            vals: list[str] = []
            for c in cells:
                v = normalize_text(c.get_text(" ")).replace("\n", " ")  # table_to_markdown escapes
                span = int(c.get("colspan", 1)) if str(c.get("colspan", "1")).isdigit() else 1
                vals.extend([v] + [""] * (min(span, 50) - 1))
            if not any(vals):
                continue
            is_head = all(c.name == "th" for c in cells) or tr.find_parent("thead") is not None
            if header is None and not rows and is_head:
                header = vals
            else:
                rows.append(vals)
        if not rows and not header:
            return
        if header is None and rows:
            header, rows = rows[0], rows[1:]
        tbl = Table(header=header, rows=rows, caption=cap_txt, page_number=1)
        md = (f"*{cap_txt}*\n\n" if cap_txt else "") + tbl.markdown
        self._add(
            DocumentElement(
                type=ElementType.TABLE,
                text=table_to_text(header, rows),
                markdown=md,
                table=tbl,
                page_number=1,
            )
        )

    # ------------------------------------------------------------------ metadata
    @staticmethod
    def _fill_metadata(soup, md: DocumentMetadata) -> None:
        def meta(*names: str) -> Optional[str]:
            for n in names:
                tag = soup.find("meta", attrs={"name": n}) or soup.find(
                    "meta", attrs={"property": n}
                )
                if tag and tag.get("content"):
                    return tag["content"].strip()
            return None

        md.mime_type = "text/html"
        title = soup.title.string.strip() if soup.title and soup.title.string else None
        md.title = md.title or title or meta("og:title")
        md.author = md.author or meta("author", "article:author")
        md.subject = meta("description", "og:description")
        kw = meta("keywords")
        md.keywords = [k.strip() for k in (kw or "").split(",") if k.strip()]
        html = soup.find("html")
        md.language = (html.get("lang") if html else None) or meta("language", "og:locale")
        md.page_count = 1
        canonical = soup.find("link", rel="canonical")
        if canonical and canonical.get("href"):
            md.extra["canonical_url"] = canonical["href"]
        published = meta("article:published_time", "date")
        if published:
            md.extra["published"] = published
