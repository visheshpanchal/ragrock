"""Async stages: fetch many URLs concurrently on the event loop.

    FetchStage (AsyncStage)    non-blocking HTTP GET with asyncio streams
    DetectStage (SyncStage)    detect file type + build metadata
    ExtractStage (SyncStage)   parse the HTML in a thread
    IndexStage (AsyncStage)    async "write" into an in-memory store

Use AsyncStage for coroutine code (``httpx``, ``aiohttp``, async LLM / vector DB
clients). It runs on the event loop with no threads, so ``workers=8`` means eight
requests in flight at once. Never call blocking code inside an AsyncStage.

This example uses only the standard library (``asyncio.open_connection``) so it
needs no extra install. In real code use ``httpx.AsyncClient`` instead.

Run:
    python examples/async_pipeline.py
"""

from __future__ import annotations

import asyncio
import ssl
import time
from urllib.parse import urlsplit

from ragrock import DocumentExtractor
from ragrock.pipeline import Pipeline
from ragrock.stage import AsyncStage, DetectStage, ExtractionJob, ExtractStage, Failed

URLS = [
    "https://en.wikipedia.org/wiki/Retrieval-augmented_generation",
    "https://en.wikipedia.org/wiki/Vector_database",
    "https://en.wikipedia.org/wiki/Large_language_model",
    "https://en.wikipedia.org/wiki/Word_embedding",
    "https://en.wikipedia.org/wiki/Information_retrieval",
    "https://en.wikipedia.org/wiki/Okapi_BM25",
    "https://peps.python.org/pep-0008/",
    "https://peps.python.org/pep-0020/",
]


async def http_get(url: str, timeout: float) -> bytes:
    u = urlsplit(url)
    port = u.port or (443 if u.scheme == "https" else 80)
    ctx = ssl.create_default_context() if u.scheme == "https" else None
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(u.hostname, port, ssl=ctx), timeout
    )
    try:
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        writer.write(
            f"GET {path} HTTP/1.0\r\nHost: {u.hostname}\r\n"
            f"User-Agent: ragrock-example/0.1\r\n\r\n".encode()
        )
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(), timeout)
    finally:
        writer.close()
    head, _, body = raw.partition(b"\r\n\r\n")
    status = head.split(b"\r\n", 1)[0].decode()
    if " 200 " not in status:
        raise RuntimeError(f"{url}: {status}")
    return body


class FetchStage(AsyncStage):
    def __init__(self, timeout: float = 20, **kwargs):
        super().__init__(**kwargs)
        self.timeout = timeout

    async def process(self, job: ExtractionJob) -> ExtractionJob:
        job.data = await http_get(job.source, self.timeout)
        job.label, job.file_type = job.source, "html"
        return job


class IndexStage(AsyncStage):
    """Store documents in a dict. Stand-in for an async vector DB upsert."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.store: dict[str, str] = {}

    async def setup(self) -> None:
        print("index: connect db")

    async def teardown(self) -> None:
        print(f"index: close ({len(self.store)} docs stored)")

    async def process(self, job: ExtractionJob) -> str:
        await asyncio.sleep(0.01)
        self.store[job.label] = job.document.text
        return job.label


async def main() -> None:
    extractor = DocumentExtractor()
    index = IndexStage(workers=4)
    pipe = Pipeline(
        FetchStage(workers=8),
        DetectStage(extractor.registry),
        ExtractStage(extractor.registry, workers=4),
        index,
    )
    jobs = (ExtractionJob(url, i) for i, url in enumerate(URLS))

    t0 = time.perf_counter()
    async for out in pipe.run(jobs):
        if isinstance(out, Failed):
            print(f"FAILED in {out.stage}: {out.item.source} -> {out.error!r}")
        else:
            print(f"indexed {out}  ({len(index.store[out].split())} words)")
    print(f"\n{len(URLS)} URLs in {time.perf_counter() - t0:.2f}s\n")
    print(pipe.report())


if __name__ == "__main__":
    asyncio.run(main())
