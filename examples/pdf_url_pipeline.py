"""Download PDFs from the internet, extract them, chunk them and embed the chunks.

    FetchPDFStage (AsyncStage)      download with httpx.AsyncClient, many at once
    DetectStage (SyncStage)         detect file type + build metadata
    ExtractStage (SyncStage)        PyMuPDF in threads (it releases the GIL)
    CleanStage (SyncStage)          default text cleaners
    ChunkStage (ParallelStage)      heading-aware chunking + dedup, in worker processes
    EmbedStage (AsyncStage)         async calls to an "embedding API", batched

Then a tiny in-memory vector index answers a query.

The embedding call is simulated (hashing trick + ``asyncio.sleep``) so the
example needs no API key. Replace ``embed_batch`` with your provider's async
client to make it real.

Needs httpx:
    pip install httpx

Run:
    python examples/pdf_url_pipeline.py
    python examples/pdf_url_pipeline.py https://arxiv.org/pdf/1706.03762
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
import sys
import time
import zlib
from urllib.parse import urlsplit

import httpx

from ragrock import DocumentExtractor, ElementType, ExtractionConfig, PDFStrategy
from ragrock.pipeline import Pipeline
from ragrock.stage import (
    AsyncStage,
    CleanStage,
    DetectStage,
    ExtractionJob,
    ExtractStage,
    Failed,
    ParallelStage,
)

URLS = [
    "https://arxiv.org/pdf/2005.11401",  # Retrieval-Augmented Generation (Lewis et al.)
    "https://arxiv.org/pdf/2004.04906",  # Dense Passage Retrieval
    "https://arxiv.org/pdf/1706.03762",  # Attention Is All You Need
    "https://arxiv.org/pdf/2312.10997",  # RAG survey
    "https://arxiv.org/pdf/0000.00000",  # does not exist: shows a Failed item
]

DIM = 256


# ------------------------------------------------------------- 1. fetch (async)
class FetchPDFStage(AsyncStage):
    """Download each URL on the event loop. One shared client for the whole run.

    Args:
        timeout: Per-request timeout in seconds.
        max_bytes: Refuse responses larger than this.
        **kwargs: Passed to :class:`~ragrock.stage.Stage` (``workers`` = requests in flight).
    """

    def __init__(self, timeout: float = 60, max_bytes: int = 50_000_000, **kwargs):
        super().__init__(**kwargs)
        self.timeout = timeout
        self.max_bytes = max_bytes

    async def setup(self) -> None:
        self.client = httpx.AsyncClient(
            timeout=self.timeout,
            follow_redirects=True,
            headers={"User-Agent": "ragrock-example/0.1"},
        )

    async def teardown(self) -> None:
        await self.client.aclose()

    async def process(self, job: ExtractionJob) -> ExtractionJob:
        resp = await self.client.get(job.source)
        resp.raise_for_status()
        data = resp.content
        if len(data) > self.max_bytes:
            raise ValueError(f"{len(data)} bytes is over the {self.max_bytes} limit")
        if not data.startswith(b"%PDF-"):
            raise ValueError(f"not a PDF (content-type {resp.headers.get('content-type')})")
        name = urlsplit(str(resp.url)).path.rstrip("/").rsplit("/", 1)[-1] or "download"
        job.data = data
        job.label = job.source
        job.file_name = name if name.endswith(".pdf") else f"{name}.pdf"
        job.extra_metadata = {"url": str(resp.url), "fetched_bytes": len(data)}
        return job


# --------------------------------------------------------- 2. chunk (parallel)
class ChunkStage(ParallelStage):
    """Heading-aware chunks of at most ``max_words`` words, deduplicated.

    Runs in worker processes: pure-Python string work over many elements.
    Defined at module top level and holding only ints, so it pickles.

    Returns a plain dict (picklable) instead of the job.
    """

    def __init__(self, max_words: int = 250, **kwargs):
        super().__init__(**kwargs)
        self.max_words = max_words

    def process(self, job: ExtractionJob) -> dict:
        doc = job.document
        chunks: list[dict] = []
        seen: set[str] = set()
        heading = ""
        buf: list[str] = []
        pages: set[int] = set()

        def flush() -> None:
            text = " ".join(buf).strip()
            if text:
                key = hashlib.sha1(re.sub(r"\W+", " ", text.lower()).encode()).hexdigest()
                if key not in seen:  # drop repeated boilerplate
                    seen.add(key)
                    chunks.append(
                        {
                            "id": f"{doc.id}:{len(chunks)}",
                            "source": job.label,
                            "heading": heading,
                            "pages": sorted(pages),
                            "text": f"{heading}\n{text}" if heading else text,
                        }
                    )
            buf.clear()
            pages.clear()

        for el in doc.elements:
            if el.type in (ElementType.HEADING, ElementType.TITLE):
                flush()
                heading = el.text
                continue
            words = el.text.split()
            if buf and len(" ".join(buf).split()) + len(words) > self.max_words:
                flush()
            buf.append(el.text)
            if el.page_number:
                pages.add(el.page_number)
        flush()
        return {
            "source": job.label,
            "title": doc.metadata.title or job.file_name,
            "pages": doc.metadata.page_count,
            "confidence": doc.confidence,
            "chunks": chunks,
        }


# ----------------------------------------------------------- 3. embed (async)
def hash_embed(text: str) -> list[float]:
    """Deterministic stand-in for a real embedding model (hashing trick)."""
    vec = [0.0] * DIM
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        h = zlib.crc32(word.encode())
        vec[h % DIM] += 1.0 if h & 1 else -1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


async def embed_batch(texts: list[str]) -> list[list[float]]:
    """Pretend network call. Swap for e.g. ``await client.embeddings.create(...)``."""
    await asyncio.sleep(0.05)
    return [hash_embed(t) for t in texts]


class VectorIndex:
    """Minimal in-memory cosine index."""

    def __init__(self) -> None:
        self.rows: list[tuple[list[float], dict]] = []

    def add(self, vectors: list[list[float]], chunks: list[dict]) -> None:
        self.rows.extend(zip(vectors, chunks))

    def search(self, query: str, k: int = 3) -> list[tuple[float, dict]]:
        q = hash_embed(query)
        scored = [(sum(a * b for a, b in zip(q, v)), c) for v, c in self.rows]
        return sorted(scored, key=lambda s: -s[0])[:k]


class EmbedStage(AsyncStage):
    """Embed chunks in batches and add them to the index.

    Runs on the event loop in the main process, so writing to ``self.index``
    is safe and visible after the run (unlike in a ParallelStage).
    """

    def __init__(self, index: VectorIndex, batch_size: int = 32, **kwargs):
        super().__init__(**kwargs)
        self.index = index
        self.batch_size = batch_size

    async def process(self, item: dict) -> dict:
        chunks = item["chunks"]
        batches = [chunks[i : i + self.batch_size] for i in range(0, len(chunks), self.batch_size)]
        # The batches of one document are sent concurrently too.
        results = await asyncio.gather(*(embed_batch([c["text"] for c in b]) for b in batches))
        for batch, vectors in zip(batches, results):
            self.index.add(vectors, batch)
        return {**item, "embedded": len(chunks)}


# ------------------------------------------------------------------------- run
async def main(urls: list[str]) -> None:
    # arXiv papers are born-digital: the native text layer is enough, no OCR.
    extractor = DocumentExtractor(ExtractionConfig(pdf_strategy=PDFStrategy.NATIVE))
    index = VectorIndex()
    pipe = Pipeline(
        FetchPDFStage(workers=8),
        DetectStage(extractor.registry),
        ExtractStage(extractor.registry, workers=4),
        CleanStage(),
        ChunkStage(max_words=250, workers=4),
        EmbedStage(index, workers=4),
        threads=8,
        processes=4,
    )
    jobs = (ExtractionJob(url, i) for i, url in enumerate(urls))

    t0 = time.perf_counter()
    async for out in pipe.run(jobs):
        if isinstance(out, Failed):
            print(f"FAILED in {out.stage}: {out.item.source}\n  {out.error!r}\n")
            continue
        print(f"{out['title']}")
        print(f"  {out['source']}: {out['pages']} pages, {out['embedded']} chunks embedded")
    print(f"\n{len(urls)} URLs in {time.perf_counter() - t0:.2f}s\n")
    print(pipe.report(), "\n")

    query = "How does retrieval augmented generation combine a retriever with a generator?"
    print(f"query: {query}")
    for score, chunk in index.search(query):
        snippet = chunk["text"].split("\n", 1)[-1][:70]
        print(f"  {score:.3f}  {chunk['source']}  pages {chunk['pages']}  {snippet!r}")


if __name__ == "__main__":  # required: ChunkStage starts worker processes
    asyncio.run(main(sys.argv[1:] or URLS))
