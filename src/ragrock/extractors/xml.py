"""Generic XML extraction.

* Parsed with ``defusedxml`` (protects against XXE / billion-laughs).
* XHTML is delegated to the HTML extractor.
* Element hierarchy becomes markdown headings; runs of record-like siblings
  (e.g. many ``<book>`` elements with leaf children) become markdown tables.
"""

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
    FileType,
    Table,
)
from ..utils import normalize_text, table_to_text
from .base import BaseExtractor, make_page, text_element


def _local(tag) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].split(":")[-1]


def _humanize(name: str) -> str:
    name = re.sub(r"[_\-.]+", " ", name)
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    return name.strip().capitalize() if name.islower() else name.strip()


class XMLExtractor(BaseExtractor):
    MAX_HEADING_DEPTH = 6
    MIN_TABLE_RECORDS = 2

    def extract(self, data: bytes, metadata: DocumentMetadata) -> Document:
        try:
            import defusedxml.ElementTree as ET
        except ImportError as exc:  # pragma: no cover
            raise ImportError("pip install defusedxml  (required for safe XML parsing)") from exc

        t0 = time.perf_counter()
        root = ET.fromstring(data)
        if _local(root.tag).lower() == "html":
            from .html import HTMLExtractor

            metadata.file_type = FileType.HTML
            doc = HTMLExtractor(self.config).extract(data, metadata)
            doc.metadata.extra["parsed_as"] = "xhtml"
            return doc

        self._fill_metadata(root, metadata)
        self._elements: list[DocumentElement] = []
        if self.config.xml_text_only:
            self._text_only(root)
        else:
            self._node(root, depth=0)

        page = make_page(
            1, self._elements, ExtractionMethod.NATIVE, 1.0, methods_tried=[ExtractionMethod.NATIVE]
        )
        doc = self.build_document(metadata, [page])
        doc.stats.pages_native = 1
        doc.stats.duration_seconds = round(time.perf_counter() - t0, 3)
        return doc

    # ------------------------------------------------------------------ helpers
    def _add(self, el: Optional[DocumentElement]) -> None:
        if el is not None:
            self._elements.append(el)

    @staticmethod
    def _attrs(el) -> dict[str, str]:
        return {_local(k): v for k, v in el.attrib.items() if "xmlns" not in k and v.strip()}

    @staticmethod
    def _is_leaf(el) -> bool:
        return len(el) == 0

    @staticmethod
    def _is_mixed(el) -> bool:
        """Inline markup inside text, e.g. <p>Hello <b>world</b>!</p>."""
        if len(el) == 0:
            return False
        has_text = bool((el.text or "").strip()) or any((c.tail or "").strip() for c in el)
        return has_text and all(len(c) == 0 for c in el)

    def _is_record(self, el) -> bool:
        return len(el) > 0 and all(len(c) == 0 for c in el) and not self._is_mixed(el)

    def _record_dict(self, el) -> dict[str, str]:
        row = {f"@{k}": v for k, v in self._attrs(el).items()}
        for c in el:
            key = _local(c.tag)
            val = normalize_text(c.text or "")
            row[key] = f"{row[key]}; {val}" if key in row and val else val
        return row

    # --------------------------------------------------------------- traversal
    def _node(self, el, depth: int) -> None:
        name = _local(el.tag)
        if not name:  # comments / processing instructions
            return
        attrs = self._attrs(el)

        if self._is_leaf(el) or self._is_mixed(el):
            txt = normalize_text("".join(el.itertext()))
            label = _humanize(name)
            attr_txt = ", ".join(f"{k}={v}" for k, v in attrs.items())
            if not txt and not attr_txt:
                return
            plain = f"{label}: {txt}" if txt else label
            if attr_txt:
                plain += f" ({attr_txt})"
            md = f"**{label}:** {txt}" if txt else f"**{label}**"
            if attr_txt:
                md += f" ({attr_txt})"
            self._add(
                text_element(
                    ElementType.PARAGRAPH,
                    plain,
                    markdown=md,
                    page_number=1,
                    metadata={"xml_tag": name, "depth": depth},
                )
            )
            return

        # container element -> heading
        ident = attrs.get("id") or attrs.get("name") or attrs.get("title")
        heading = _humanize(name) + (f" ({ident})" if ident else "")
        level = min(depth + 1, self.MAX_HEADING_DEPTH)
        self._add(
            text_element(
                ElementType.HEADING,
                heading,
                level=level,
                page_number=1,
                metadata={"xml_tag": name, "depth": depth, "attributes": attrs},
            )
        )
        rest = {k: v for k, v in attrs.items() if v != ident}
        if rest:
            self._add(
                text_element(
                    ElementType.PARAGRAPH,
                    "; ".join(f"{k}: {v}" for k, v in rest.items()),
                    page_number=1,
                )
            )
        if (el.text or "").strip():
            self._add(text_element(ElementType.PARAGRAPH, el.text, page_number=1))

        children = [c for c in el if _local(c.tag)]
        i = 0
        while i < len(children):
            c = children[i]
            # collect a run of same-tag record-like siblings -> table
            j = i
            while j < len(children) and children[j].tag == c.tag and self._is_record(children[j]):
                j += 1
            if j - i >= self.MIN_TABLE_RECORDS:
                self._records_table(children[i:j], depth + 1)
                i = j
                continue
            self._node(c, depth + 1)
            if (c.tail or "").strip():
                self._add(text_element(ElementType.PARAGRAPH, c.tail, page_number=1))
            i += 1

    def _records_table(self, records, depth: int) -> None:
        dicts = [self._record_dict(r) for r in records]
        cols: list[str] = []
        for d in dicts:
            for k in d:
                if k not in cols:
                    cols.append(k)
        header = [_humanize(c.lstrip("@")) for c in cols]
        rows = [[d.get(c, "") for c in cols] for d in dicts]
        tag = _local(records[0].tag)
        tbl = Table(header=header, rows=rows, caption=_humanize(tag), page_number=1)
        self._add(
            DocumentElement(
                type=ElementType.TABLE,
                text=table_to_text(header, rows),
                markdown=tbl.markdown,
                table=tbl,
                page_number=1,
                metadata={"xml_tag": tag, "depth": depth, "records": len(rows)},
            )
        )

    def _text_only(self, root) -> None:
        for el in root.iter():
            if not _local(el.tag):
                continue
            if self._is_leaf(el) or self._is_mixed(el):
                self._add(
                    text_element(ElementType.PARAGRAPH, "".join(el.itertext()), page_number=1)
                )

    # ----------------------------------------------------------------- metadata
    @staticmethod
    def _fill_metadata(root, md: DocumentMetadata) -> None:
        md.mime_type = "application/xml"
        md.page_count = 1
        title = root.find(".//{*}title")
        if title is None:
            title = root.find(".//title")
        if title is not None and (title.text or "").strip() and not md.title:
            md.title = normalize_text(title.text)
        md.language = root.attrib.get(
            "{http://www.w3.org/XML/1998/namespace}lang"
        ) or root.attrib.get("lang")
        md.extra["root_tag"] = _local(root.tag)
        if isinstance(root.tag, str) and root.tag.startswith("{"):
            md.extra["namespace"] = root.tag[1:].split("}", 1)[0]
