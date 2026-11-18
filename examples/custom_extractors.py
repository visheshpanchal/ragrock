"""Custom loaders, custom file types and custom cleaning.

1. ``BucketLoadStage``   custom LoadStage that fetches from a (fake) object store
2. ``extract_video``     plain function registered for a new type: ``.ts`` / ``.mp4``
3. ``XBRLExtractor``     class registered for financial XBRL, claiming ``.xml`` files
                         by content (a detector) before the generic XML extractor
4. ``CleanStage``        default cleaners + your own text and document functions

Run:
    python examples/custom_extractors.py
"""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from typing import Optional

import defusedxml.ElementTree as ET

from ragrock import Document, DocumentExtractor, DocumentMetadata, ElementType
from ragrock.extractors.base import BaseExtractor, make_page, text_element
from ragrock.extractors.registry import type_key
from ragrock.models import DocumentElement, ExtractionMethod, Table
from ragrock.pipeline import Pipeline
from ragrock.stage import CleanStage, DetectStage, ExtractionJob, ExtractStage, Failed, LoadStage
from ragrock.utils import table_to_text


# --------------------------------------------------------- 1. custom loading
class BucketLoadStage(LoadStage):
    """Load ``bucket://key`` sources from a dict; anything else as a normal LoadStage.

    Swap the dict for boto3 / GCS / a database in real code.

    Args:
        bucket: Object key -> bytes.
        **kwargs: Passed to :class:`~ragrock.stage.Stage`.
    """

    def __init__(self, bucket: dict[str, bytes], **kwargs):
        super().__init__(**kwargs)
        self.bucket = bucket

    def process(self, job: ExtractionJob) -> ExtractionJob:
        src = job.source
        if isinstance(src, str) and src.startswith("bucket://"):
            key = src.removeprefix("bucket://")
            job.data, job.label, job.file_name = self.bucket[key], src, key.rsplit("/", 1)[-1]
            return job
        return super().process(job)


# ------------------------------------------------- 2. new type as a function
def extract_video(data: bytes, metadata: DocumentMetadata) -> Document:
    """MPEG transport stream (``.ts``): stream stats now, transcript later.

    Plug speech-to-text (e.g. Whisper) in where ``transcript`` is set.
    """
    packets = [data[i : i + 188] for i in range(0, len(data) - 187, 188)]
    valid = [p for p in packets if p[0] == 0x47]  # 0x47 = TS sync byte
    pids = Counter(((p[1] & 0x1F) << 8) | p[2] for p in valid)
    transcript = "[no transcript: plug in a speech-to-text model here]"
    metadata.extra.update(
        packets=len(valid), streams={f"0x{pid:04x}": n for pid, n in sorted(pids.items())}
    )
    md = f"# {metadata.file_name}\n\n{transcript}"
    return Document(text=transcript, markdown=md, metadata=metadata, confidence=0.0)



XBRLI = "{http://www.xbrl.org/2003/instance}"


def is_xbrl(data: bytes, file_name: Optional[str]) -> bool:
    """Detector: an XBRL instance declares the 2003 instance namespace near the top."""
    return b"http://www.xbrl.org/2003/instance" in data[:4096]


def _humanize(concept: str) -> str:
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", concept)


class XBRLExtractor(BaseExtractor):
    """Turn XBRL facts into a table plus one sentence per fact (good for embedding)."""

    def extract(self, data: bytes, metadata: DocumentMetadata) -> Document:
        root = ET.fromstring(data)
        periods = {c.get("id"): self._period(c) for c in root.iter(f"{XBRLI}context")}
        units = {
            u.get("id"): u.findtext(f"{XBRLI}measure", "").split(":")[-1]
            for u in root.iter(f"{XBRLI}unit")
        }
        rows, sentences = [], []
        for el in root:
            ctx = el.get("contextRef")
            if ctx is None:
                continue
            prefix_ns, concept = el.tag[1:].split("}")
            value, unit = (el.text or "").strip(), units.get(el.get("unitRef"), "")
            if concept == "EntityRegistrantName":
                metadata.title = value
            shown = f"{int(value):,}" if value.lstrip("-").isdigit() else value
            rows.append([_humanize(concept), periods.get(ctx, ctx), shown, unit])
            sentences.append(f"{_humanize(concept)} for {periods.get(ctx, ctx)}: {shown} {unit}")

        header = ["Concept", "Period", "Value", "Unit"]
        table = Table(header=header, rows=rows, caption="XBRL facts", page_number=1)
        elements = [
            text_element(ElementType.TITLE, metadata.title or "XBRL filing", level=1),
            DocumentElement(
                type=ElementType.TABLE,
                text=table_to_text(header, rows),
                markdown=table.markdown,
                table=table,
                page_number=1,
            ),
            *(text_element(ElementType.PARAGRAPH, s.strip(), page_number=1) for s in sentences),
        ]
        metadata.extra["facts"] = len(rows)
        page = make_page(1, elements, ExtractionMethod.NATIVE, 1.0)
        return self.build_document(metadata, [page])

    @staticmethod
    def _period(ctx) -> str:
        p = ctx.find(f"{XBRLI}period")
        if p is None:
            return ""
        if (instant := p.findtext(f"{XBRLI}instant")) is not None:
            return f"as of {instant}"
        return f"{p.findtext(f'{XBRLI}startDate')} to {p.findtext(f'{XBRLI}endDate')}"


# ------------------------------------------------------------ 4. cleaning
def redact_emails(text: str) -> str:
    """Text cleaner: hide email addresses."""
    return re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "[email]", text)


def drop_boilerplate(text: str) -> str:
    """Text cleaner: remove a known footer line."""
    return re.sub(r"(?im)^.*confidential - do not distribute.*$\n?", "", text).strip()


def tag_language(doc: Document) -> Document:
    """Doc cleaner: whole-document logic, e.g. tagging or filtering."""
    doc.metadata.language = doc.metadata.language or "en"
    return doc


# ------------------------------------------------------------- sample data
XBRL = b"""<?xml version="1.0" encoding="utf-8"?>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
            xmlns:us-gaap="http://fasb.org/us-gaap/2024" xmlns:dei="http://xbrl.sec.gov/dei/2024">
  <xbrli:context id="FY2024"><xbrli:period>
    <xbrli:startDate>2024-01-01</xbrli:startDate><xbrli:endDate>2024-12-31</xbrli:endDate>
  </xbrli:period></xbrli:context>
  <xbrli:context id="FY2024_end"><xbrli:period>
    <xbrli:instant>2024-12-31</xbrli:instant>
  </xbrli:period></xbrli:context>
  <xbrli:unit id="USD"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
  <dei:EntityRegistrantName contextRef="FY2024">Acme Corp</dei:EntityRegistrantName>
  <us-gaap:Revenues contextRef="FY2024" unitRef="USD" decimals="-6">125000000</us-gaap:Revenues>
  <us-gaap:NetIncomeLoss contextRef="FY2024" unitRef="USD" decimals="-6">18500000</us-gaap:NetIncomeLoss>
  <us-gaap:Assets contextRef="FY2024_end" unitRef="USD" decimals="-6">410000000</us-gaap:Assets>
</xbrli:xbrl>"""

PLAIN_XML = (
    b"<?xml version='1.0'?><notes><note>Plain XML still uses the XML extractor.</note></notes>"
)

HTML = (
    "<html><body><h1>Investor  Relations</h1><p>Contact ir@acme.com for the "
    "ﬁnal report.</p><p>Confidential - do not distribute</p></body></html>"
).encode()


def fake_ts(packets: int = 50) -> bytes:
    """MPEG-TS bytes: PAT (0x0000), video (0x0100) and audio (0x0101) packets."""
    out = bytearray()
    for i in range(packets):
        pid = 0x0000 if i % 10 == 0 else (0x0100 if i % 3 else 0x0101)
        out += bytes([0x47, (pid >> 8) & 0x1F, pid & 0xFF, 0x10]) + bytes(184)
    return bytes(out)


BUCKET = {
    "filings/acme-10k.xml": XBRL,
    "filings/notes.xml": PLAIN_XML,
    "web/ir.html": HTML,
    "media/earnings-call.ts": fake_ts(),
}


async def main() -> None:
    extractor = DocumentExtractor()
    extractor.register("video", extract_video, extensions=[".ts", ".mp4"])
    extractor.register("xbrl", XBRLExtractor, detector=is_xbrl)

    pipe = Pipeline(
        BucketLoadStage(BUCKET, workers=4),
        DetectStage(extractor.registry),
        ExtractStage(extractor.registry, workers=4),
        CleanStage(extra=[redact_emails, drop_boilerplate], doc_cleaners=[tag_language]),
    )
    jobs = [ExtractionJob(f"bucket://{key}", i) for i, key in enumerate(BUCKET)]
    jobs.append(ExtractionJob("bucket://missing.pdf", len(jobs)))

    async for out in pipe.run(jobs):
        if isinstance(out, Failed):
            print(f"FAILED in {out.stage}: {out.item.source} -> {out.error!r}\n")
            continue
        doc = out.document
        print(f"=== {out.label}  ->  type={type_key(doc.metadata.file_type)}")
        print(doc.markdown[:400])
        extra = {k: v for k, v in doc.metadata.extra.items() if k != "toc"}
        if extra:
            print(f"extra: {extra}")
        print()

    print(pipe.report())


if __name__ == "__main__":
    asyncio.run(main())
