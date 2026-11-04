"""PDF extraction: native text layer -> Tesseract OCR -> vision LLM, decided per page.

Confidence semantics
--------------------
* NATIVE pages: 1.0 (text comes straight from the PDF text layer).
* OCR pages:    character-weighted mean of Tesseract word confidences (0-1).
* LLM pages:    model's self-reported confidence, penalised for ``[illegible]`` marks.
                Agreement with the OCR text (if any) is stored in ``page.metadata``.
"""

from __future__ import annotations

import io
import re
import statistics
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from ..config import LLMMode, PDFStrategy
from ..llm import DEFAULT_PROMPT, LLMResult
from ..models import (
    BoundingBox,
    Document,
    DocumentElement,
    DocumentMetadata,
    ElementType,
    ExtractionMethod,
    ExtractionStats,
    PageResult,
    Table,
)
from ..utils import (
    detect_list_item,
    normalize_text,
    table_to_text,
    text_similarity,
    weighted_confidence,
)
from .base import BaseExtractor, logger, make_page, markdown_to_elements, text_element

_PAGE_NUM_RE = re.compile(r"^(page\s*)?\d{1,4}(\s*(of|/)\s*\d{1,4})?$", re.I)
_MARGIN = 0.08  # top/bottom fraction of the page considered header/footer zone


def _parse_pdf_date(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    m = re.match(
        r"D?:?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?([Zz+\-])?(\d{2})?'?(\d{2})?", value
    )
    if not m:
        return None
    y, mo, d, h, mi, s = (
        int(g) if g else dflt for g, dflt in zip(m.groups()[:6], (0, 1, 1, 0, 0, 0))
    )
    tz = timezone.utc
    if m.group(7) in ("+", "-") and m.group(8):
        off = timedelta(hours=int(m.group(8)), minutes=int(m.group(9) or 0))
        tz = timezone(off if m.group(7) == "+" else -off)
    try:
        return datetime(y, mo, d, h, mi, s, tzinfo=tz)
    except ValueError:
        return None


def _margin_key(text: str) -> str:
    return re.sub(r"\d+", "#", text.lower().strip())


class PDFExtractor(BaseExtractor):
    # ================================================================== public
    def extract(self, data: bytes, metadata: DocumentMetadata) -> Document:
        import pymupdf

        t0 = time.perf_counter()
        cfg = self.config
        pdf = pymupdf.open(stream=data, filetype="pdf")
        encrypted = bool(pdf.is_encrypted)  # is_encrypted turns False once authenticated
        if pdf.needs_pass and not pdf.authenticate(cfg.pdf_password or ""):
            raise ValueError("PDF is encrypted; set ExtractionConfig.pdf_password")

        self._fill_metadata(pdf, metadata, encrypted)
        warnings: list[str] = []
        stats = ExtractionStats()

        llm_mode = cfg.llm.mode
        if cfg.pdf_strategy == PDFStrategy.LLM:
            llm_mode = LLMMode.ALWAYS
        elif cfg.pdf_strategy in (PDFStrategy.NATIVE, PDFStrategy.OCR_ONLY):
            llm_mode = LLMMode.OFF

        self._ocr_ok, ocr_err = self._check_ocr()
        if not self._ocr_ok and cfg.pdf_strategy != PDFStrategy.NATIVE:
            warnings.append(
                f"OCR unavailable ({ocr_err}); scanned pages fall back to LLM or stay empty"
            )

        body_size, heading_levels = self._font_stats(pdf) if cfg.detect_headings else (None, {})
        repeated = self._repeated_margin_lines(pdf) if cfg.remove_headers_footers else set()

        pages: list[PageResult] = []
        llm_candidates: list[int] = []
        for page in pdf:
            pr, scanned = self._process_page(page, body_size, heading_levels, repeated)
            pages.append(pr)
            if self._wants_llm(llm_mode, pr, scanned):
                llm_candidates.append(page.number)

        if cfg.remove_headers_footers:
            self._strip_ocr_margins(pages)

        if llm_candidates:
            self._run_llm(pdf, pages, llm_candidates, stats, warnings)

        for p in pages:
            if p.method == ExtractionMethod.NATIVE:
                stats.pages_native += 1
            elif p.method == ExtractionMethod.OCR:
                stats.pages_ocr += 1
            else:
                stats.pages_llm += 1
        pdf.close()

        doc = self.build_document(metadata, pages, warnings)
        stats.duration_seconds = round(time.perf_counter() - t0, 3)
        doc.stats = stats
        return doc

    # ================================================================ per page
    def _process_page(self, page, body_size, heading_levels, repeated) -> tuple[PageResult, bool]:
        """Return (best non-LLM page result, page_looks_scanned)."""
        cfg = self.config
        pno = page.number + 1
        dims = dict(width=round(page.rect.width, 2), height=round(page.rect.height, 2))

        native: Optional[PageResult] = None
        scanned = False
        if cfg.pdf_strategy in (PDFStrategy.AUTO, PDFStrategy.NATIVE, PDFStrategy.LLM):
            elems = self._native_elements(page, body_size, heading_levels, repeated)
            native = make_page(
                pno,
                elems,
                ExtractionMethod.NATIVE,
                1.0,
                methods_tried=[ExtractionMethod.NATIVE],
                **dims,
            )
            if cfg.pdf_strategy == PDFStrategy.NATIVE:
                return native, False
            coverage = self._image_coverage(page)
            native.metadata["image_coverage"] = round(coverage, 3)
            scanned = (
                len(native.text) < cfg.min_native_chars_per_page
                or coverage > cfg.ocr_if_image_coverage_above
            )
            if not scanned:
                return native, False
        else:  # OCR / OCR_ONLY
            scanned = True

        tried = list(native.methods_tried) if native else []
        if not self._ocr_ok:
            base = native or make_page(pno, [], ExtractionMethod.NATIVE, 0.0, **dims)
            if not base.text:
                base.confidence = 0.0
                base.warnings.append("no text layer and OCR unavailable")
            return base, True

        try:
            ocr = self._ocr_page(page)
        except Exception as exc:  # noqa: BLE001
            logger.exception("OCR failed on page %s", pno)
            base = native or make_page(pno, [], ExtractionMethod.NATIVE, 0.0, **dims)
            base.warnings.append(f"OCR failed: {exc}")
            return base, True

        ocr.methods_tried = tried + [ExtractionMethod.OCR]
        ocr.width, ocr.height = dims["width"], dims["height"]
        # Page had a usable text layer but was image-heavy: keep native unless OCR finds clearly more.
        if native and len(native.text) >= cfg.min_native_chars_per_page:
            if len(ocr.text) <= 1.2 * len(native.text):
                native.methods_tried = ocr.methods_tried
                native.metadata["ocr_confidence"] = ocr.confidence
                return native, False
        if native:
            ocr.metadata.update(native.metadata)
        return ocr, True

    def _wants_llm(self, mode: LLMMode, pr: PageResult, scanned: bool) -> bool:
        if mode == LLMMode.OFF:
            return False
        if mode == LLMMode.ALWAYS:
            return True
        if mode == LLMMode.ALWAYS_FOR_SCANNED:
            return scanned
        # FALLBACK: only scanned pages that OCR could not read well
        if not scanned:
            return False
        if not pr.text.strip():
            return True
        return (
            pr.method == ExtractionMethod.OCR
            and pr.confidence < self.config.llm.confidence_threshold
        )

    # ============================================================ native text
    def _native_elements(self, page, body_size, heading_levels, repeated) -> list[DocumentElement]:
        import pymupdf

        cfg = self.config
        pno = page.number + 1
        h = page.rect.height

        tables: list[tuple[Any, DocumentElement]] = []
        if cfg.extract_tables:
            try:
                for t in page.find_tables().tables:
                    rows = [[normalize_text(c or "") for c in r] for r in t.extract()]
                    rows = [r for r in rows if any(r)]
                    if len(rows) < 2 or max(len(r) for r in rows) < 2:
                        continue
                    tbl = Table(header=rows[0], rows=rows[1:], page_number=pno)
                    rect = pymupdf.Rect(t.bbox)
                    tables.append(
                        (
                            rect,
                            DocumentElement(
                                type=ElementType.TABLE,
                                text=table_to_text(tbl.header, tbl.rows),
                                markdown=tbl.markdown,
                                table=tbl,
                                page_number=pno,
                                bbox=BoundingBox(x0=rect.x0, y0=rect.y0, x1=rect.x1, y1=rect.y1),
                            ),
                        )
                    )
            except Exception as exc:  # noqa: BLE001
                logger.debug("table detection failed on page %s: %s", pno, exc)

        def in_table(rect) -> bool:
            area = rect.get_area() or 1.0
            return any((rect & tr).get_area() / area > 0.5 for tr, _ in tables)

        items: list[tuple[float, DocumentElement]] = []
        blocks = page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]
        for b in blocks:
            if b.get("type") != 0:
                continue
            brect = pymupdf.Rect(b["bbox"])
            if tables and in_table(brect):
                continue
            lines = []
            for ln in b["lines"]:
                spans = [s for s in ln["spans"] if s["text"].strip()]
                if not spans:
                    continue
                text = "".join(s["text"] for s in ln["spans"]).strip()
                y0, y1 = ln["bbox"][1], ln["bbox"][3]
                in_margin = cfg.remove_headers_footers and (
                    y1 < h * _MARGIN or y0 > h * (1 - _MARGIN)
                )
                if in_margin and (_margin_key(text) in repeated or _PAGE_NUM_RE.match(text)):
                    continue
                sizes = Counter()
                for s in spans:
                    sizes[round(s["size"] * 2) / 2] += len(s["text"])
                bold = all((s["flags"] & 16) or "bold" in s["font"].lower() for s in spans)
                lines.append((text, sizes.most_common(1)[0][0], bold, round((y0 + y1) / 2)))
            if not lines:
                continue
            items.extend(
                (brect.y0, el)
                for el in self._block_to_elements(lines, brect, pno, body_size, heading_levels)
            )

        # Insert tables at their vertical position, keeping text block order otherwise.
        result: list[DocumentElement] = []
        pending = sorted(tables, key=lambda t: t[0].y0)
        for y0, el in items:
            while pending and pending[0][0].y0 <= y0:
                result.append(pending.pop(0)[1])
            result.append(el)
        result.extend(t[1] for t in pending)
        return result

    def _block_to_elements(
        self, lines, rect, pno, body_size, heading_levels
    ) -> list[DocumentElement]:
        bbox = BoundingBox(x0=rect.x0, y0=rect.y0, x1=rect.x1, y1=rect.y1)
        common = dict(page_number=pno, bbox=bbox, method=ExtractionMethod.NATIVE, confidence=1.0)
        full = normalize_text("\n".join(ln[0] for ln in lines)).replace("\n", " ")
        # several lines on the same baseline = cells of an unruled table row, never a heading
        side_by_side = len({ln[3] for ln in lines}) < len(lines)

        # ---- heading?
        if (
            self.config.detect_headings
            and body_size
            and not side_by_side
            and len(full) <= 200
            and len(lines) <= 3
        ):
            size = Counter(ln[1] for ln in lines).most_common(1)[0][0]
            level = heading_levels.get(size)
            all_bold = all(ln[2] for ln in lines)
            if (
                level is None
                and all_bold
                and len(full) <= 120
                and not full.endswith((".", ":", ";", ","))
            ):
                if abs(size - body_size) <= 0.5 and not detect_list_item(full)[0]:
                    level = min(len(set(heading_levels.values())) + 1, 6)
            tokens = full.split()
            mostly_numeric = sum(
                bool(re.fullmatch(r"[\d.,%$()\-]+", t)) for t in tokens
            ) * 2 >= len(tokens)
            if level is not None and re.search(r"[A-Za-z]", full) and not mostly_numeric:
                el = text_element(ElementType.HEADING, full, level=level, **common)
                return [el] if el else []

        # ---- split into list items / paragraphs
        out: list[DocumentElement] = []
        buf: list[str] = []
        buf_is_list = False

        def flush() -> None:
            nonlocal buf
            if not buf:
                return
            text = normalize_text("\n".join(buf)).replace("\n", " ")
            if buf_is_list:
                is_l, ordered, stripped = detect_list_item(text)
                md = stripped if ordered else f"- {stripped}"
                el = text_element(
                    ElementType.LIST_ITEM,
                    stripped,
                    markdown=md,
                    level=0,
                    metadata={"ordered": ordered},
                    **common,
                )
            else:
                el = text_element(ElementType.PARAGRAPH, text, **common)
            if el:
                out.append(el)
            buf = []

        for text, *_ in lines:
            is_list, ordered, _ = detect_list_item(text)
            if is_list:
                flush()
                buf_is_list = True
            buf.append(text)
        flush()
        return out

    # ============================================================ doc-level stats
    @staticmethod
    def _font_stats(pdf, sample_pages: int = 50) -> tuple[Optional[float], dict[float, int]]:
        sizes: Counter = Counter()
        for page in pdf.pages(0, min(sample_pages, pdf.page_count)):
            for b in page.get_text("dict")["blocks"]:
                for ln in b.get("lines", []):
                    for s in ln["spans"]:
                        n = len(s["text"].strip())
                        if n:
                            sizes[round(s["size"] * 2) / 2] += n
        if not sizes:
            return None, {}
        body = sizes.most_common(1)[0][0]
        total = sum(sizes.values())
        bigger = sorted(
            (s for s, n in sizes.items() if s >= body * 1.15 and n <= total * 0.3),
            reverse=True,
        )[:4]
        return body, {s: i + 1 for i, s in enumerate(bigger)}

    @staticmethod
    def _repeated_margin_lines(pdf) -> set[str]:
        n = pdf.page_count
        if n < 3:
            return set()
        counts: Counter = Counter()
        for page in pdf:
            h = page.rect.height
            seen = set()
            for b in page.get_text("dict")["blocks"]:
                for ln in b.get("lines", []):
                    y0, y1 = ln["bbox"][1], ln["bbox"][3]
                    if y1 < h * _MARGIN or y0 > h * (1 - _MARGIN):
                        t = "".join(s["text"] for s in ln["spans"]).strip()
                        if t:
                            seen.add(_margin_key(t))
            counts.update(seen)
        return {k for k, c in counts.items() if c >= max(3, 0.5 * n)}

    @staticmethod
    def _image_coverage(page) -> float:
        import pymupdf

        area = page.rect.get_area() or 1.0
        covered = 0.0
        for info in page.get_image_info():
            r = pymupdf.Rect(info["bbox"]) & page.rect
            covered += r.get_area()
        return min(1.0, covered / area)

    # ===================================================================== OCR
    def _check_ocr(self) -> tuple[bool, str]:
        try:
            import pytesseract

            if self.config.ocr.tesseract_cmd:
                pytesseract.pytesseract.tesseract_cmd = self.config.ocr.tesseract_cmd
            pytesseract.get_tesseract_version()
            return True, ""
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)

    def _ocr_page(self, page) -> PageResult:
        import pytesseract
        from PIL import Image, ImageOps

        oc = self.config.ocr
        pno = page.number + 1
        pix = page.get_pixmap(dpi=oc.dpi)
        img = Image.open(io.BytesIO(pix.tobytes("png")))
        if oc.preprocess:
            img = ImageOps.autocontrast(ImageOps.grayscale(img))

        d = pytesseract.image_to_data(
            img,
            lang=oc.languages,
            config=f"--oem {oc.oem} --psm {oc.psm}",
            output_type=pytesseract.Output.DICT,
        )
        scale = 72.0 / oc.dpi
        paras: dict[tuple[int, int], dict[int, list[dict]]] = defaultdict(lambda: defaultdict(list))
        heights: list[float] = []
        low_words = 0
        for i, word in enumerate(d["text"]):
            word = (word or "").strip()
            conf = float(d["conf"][i])
            if not word or conf < 0:
                continue
            c = conf / 100.0
            if c < oc.min_word_confidence:
                continue
            if c < oc.low_word_confidence:
                low_words += 1
            heights.append(d["height"][i])
            paras[(d["block_num"][i], d["par_num"][i])][d["line_num"][i]].append(
                dict(
                    text=word,
                    conf=c,
                    l=d["left"][i],
                    t=d["top"][i],
                    w=d["width"][i],
                    h=d["height"][i],
                )
            )

        med_h = statistics.median(heights) if heights else 0
        elements: list[DocumentElement] = []
        for (_, _), lines in paras.items():
            words = [w for ln in lines.values() for w in ln]
            conf = weighted_confidence((w["conf"], len(w["text"])) for w in words)
            x0 = min(w["l"] for w in words) * scale
            y0 = min(w["t"] for w in words) * scale
            x1 = max(w["l"] + w["w"] for w in words) * scale
            y1 = max(w["t"] + w["h"] for w in words) * scale
            common = dict(
                page_number=pno,
                bbox=BoundingBox(x0=x0, y0=y0, x1=x1, y1=y1),
                method=ExtractionMethod.OCR,
                confidence=conf,
                metadata={
                    "word_count": len(words),
                    "min_word_confidence": round(min(w["conf"] for w in words), 4),
                },
            )
            # list detection line by line
            buf: list[str] = []
            buf_list = False

            def flush() -> None:
                nonlocal buf
                if not buf:
                    return
                t = normalize_text("\n".join(buf)).replace("\n", " ")
                if buf_list:
                    _, ordered, stripped = detect_list_item(t)
                    el = text_element(
                        ElementType.LIST_ITEM,
                        stripped,
                        markdown=stripped if ordered else f"- {stripped}",
                        level=0,
                        **common,
                    )
                else:
                    el = text_element(ElementType.PARAGRAPH, t, **common)
                if el:
                    elements.append(el)
                buf = []

            for _, ln_words in sorted(lines.items()):
                lt = " ".join(w["text"] for w in ln_words)
                ln_h = statistics.mean(w["h"] for w in ln_words)
                if (
                    self.config.detect_headings
                    and med_h
                    and ln_h >= 1.35 * med_h
                    and len(lt) <= 80
                    and re.search(r"[A-Za-z]", lt)
                ):
                    flush()
                    buf_list = False
                    el = text_element(
                        ElementType.HEADING, lt, level=1 if ln_h >= 2.0 * med_h else 2, **common
                    )
                    if el:
                        elements.append(el)
                    continue
                if detect_list_item(lt)[0]:
                    flush()
                    buf_list = True
                buf.append(lt)
            flush()

        page_conf = (
            weighted_confidence((e.confidence, len(e.text)) for e in elements) if elements else 0.0
        )
        return make_page(
            pno,
            elements,
            ExtractionMethod.OCR,
            page_conf,
            low_confidence_words=low_words,
            metadata={"ocr_dpi": oc.dpi, "ocr_languages": oc.languages},
        )

    @staticmethod
    def _strip_ocr_margins(pages: list[PageResult]) -> None:
        ocr_pages = [p for p in pages if p.method == ExtractionMethod.OCR and p.height]

        def margin_els(p: PageResult):
            for e in p.elements:
                if e.bbox and (
                    e.bbox.y1 < p.height * _MARGIN or e.bbox.y0 > p.height * (1 - _MARGIN)
                ):
                    yield e

        counts: Counter = Counter()
        for p in ocr_pages:
            counts.update({_margin_key(e.text) for e in margin_els(p)})
        n = len(pages)
        repeated = {k for k, c in counts.items() if n >= 3 and c >= max(3, 0.5 * n)}
        for p in ocr_pages:
            drop = {
                id(e)
                for e in margin_els(p)
                if _PAGE_NUM_RE.match(e.text) or _margin_key(e.text) in repeated
            }
            if drop:
                kept = [e for e in p.elements if id(e) not in drop]
                rebuilt = make_page(p.page_number, kept, p.method, p.confidence)
                p.elements, p.text, p.markdown, p.word_count = (
                    kept,
                    rebuilt.text,
                    rebuilt.markdown,
                    rebuilt.word_count,
                )
                p.metadata["removed_margin_lines"] = len(drop)

    # ===================================================================== LLM
    def _run_llm(
        self,
        pdf,
        pages: list[PageResult],
        candidates: list[int],
        stats: ExtractionStats,
        warnings: list[str],
    ) -> None:
        lc = self.config.llm
        client = lc.client
        if client is None:
            warnings.append(
                f"{len(candidates)} page(s) qualified for LLM extraction but no LLM client is configured"
            )
            return
        if lc.max_pages is not None and len(candidates) > lc.max_pages:
            skipped = candidates[lc.max_pages :]
            candidates = candidates[: lc.max_pages]
            warnings.append(
                f"LLM page budget reached; pages {[i + 1 for i in skipped]} not sent to LLM"
            )

        prompt = lc.prompt or DEFAULT_PROMPT
        batch_size = lc.max_workers * 2
        with ThreadPoolExecutor(max_workers=lc.max_workers) as pool:
            for start in range(0, len(candidates), batch_size):
                batch = candidates[start : start + batch_size]
                # Render in the main thread: PyMuPDF is not thread-safe.
                images = {i: pdf[i].get_pixmap(dpi=lc.dpi).tobytes("png") for i in batch}
                futures = {i: pool.submit(client.transcribe, images[i], prompt) for i in batch}
                for i, fut in futures.items():
                    stats.llm_calls += 1
                    try:
                        res: LLMResult = fut.result()
                    except Exception as exc:  # noqa: BLE001
                        logger.exception("LLM extraction failed on page %s", i + 1)
                        pages[i].warnings.append(f"LLM failed: {exc}")
                        pages[i].methods_tried.append(ExtractionMethod.LLM)
                        continue
                    stats.llm_input_tokens += res.input_tokens
                    stats.llm_output_tokens += res.output_tokens
                    pages[i] = self._merge_llm(pages[i], res)

    def _merge_llm(self, old: PageResult, res: LLMResult) -> PageResult:
        lc = self.config.llm
        tried = old.methods_tried + [ExtractionMethod.LLM]
        if not res.markdown.strip():
            old.methods_tried = tried
            old.warnings.append("LLM returned empty output; kept previous result")
            return old

        warns: list[str] = []
        conf = res.confidence
        if conf is None:
            conf = 0.8
            warns.append("LLM did not report confidence; assumed 0.80")

        elements = markdown_to_elements(res.markdown, old.page_number, ExtractionMethod.LLM, conf)
        new = make_page(
            old.page_number,
            elements,
            ExtractionMethod.LLM,
            conf,
            width=old.width,
            height=old.height,
            methods_tried=tried,
            warnings=warns,
            metadata={
                **old.metadata,
                "llm_model": res.model,
                "previous_method": old.method.value,
                "previous_confidence": old.confidence,
            },
        )
        if old.text.strip():
            new.metadata["agreement_with_previous"] = round(text_similarity(old.text, new.text), 4)

        reject = None
        if conf < lc.min_llm_confidence:
            reject = f"LLM confidence {conf:.2f} < min_llm_confidence {lc.min_llm_confidence:.2f}"
        elif lc.selection == "highest_confidence" and old.text.strip() and conf < old.confidence:
            reject = f"LLM confidence {conf:.2f} < {old.method.value} {old.confidence:.2f}"
        if reject and old.text.strip():
            old.methods_tried = tried
            old.metadata["llm_confidence"] = conf
            old.warnings.append(f"{reject}; kept {old.method.value} result")
            return old
        if reject:
            new.warnings.append(f"{reject}; used anyway (no other text available)")
        return new

    # ================================================================ metadata
    @staticmethod
    def _fill_metadata(pdf, md: DocumentMetadata, encrypted: bool = False) -> None:
        meta = pdf.metadata or {}
        md.page_count = pdf.page_count
        md.mime_type = "application/pdf"
        md.title = md.title or (meta.get("title") or None)
        md.author = md.author or (meta.get("author") or None)
        md.subject = meta.get("subject") or None
        kw = meta.get("keywords") or ""
        md.keywords = [k.strip() for k in re.split(r"[;,]", kw) if k.strip()]
        md.created_at = _parse_pdf_date(meta.get("creationDate"))
        md.modified_at = _parse_pdf_date(meta.get("modDate"))
        md.extra.update(
            {
                k: v
                for k, v in {
                    "producer": meta.get("producer"),
                    "creator": meta.get("creator"),
                    "format": meta.get("format"),
                    "encrypted": encrypted,
                }.items()
                if v
            }
        )
        try:
            toc = pdf.get_toc()
            if toc:
                md.extra["toc"] = [{"level": lv, "title": t, "page": p} for lv, t, p in toc]
        except Exception:  # noqa: BLE001
            pass
