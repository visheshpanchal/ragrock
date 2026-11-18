"""Parallel stages: run CPU-heavy pure-Python work in worker processes.

    LoadStage (SyncStage)          read bytes
    DetectStage (SyncStage)        detect file type + build metadata
    ExtractStage (SyncStage)       parse HTML in threads
    MinHashStage (ParallelStage)   near-duplicate signatures, one process per CPU

The pipeline runs twice, once with MinHash in threads and once in processes,
to show the difference. Threads cannot run Python code in parallel (GIL);
processes can.

Use ParallelStage for pure-Python CPU work (hashing, tokenising, regex-heavy
cleaning). Do NOT use it for libraries that already use every core or release
the GIL (PyMuPDF with ``pymupdf-layout``, onnxruntime, numpy/BLAS): extra
processes only fight over the same cores. Use SyncStage threads for those.

Rules for a ParallelStage:

* define the class at module top level (it is pickled to the worker)
* keep its attributes picklable (no open files, sockets or most API clients)
* don't use ``hash()``: it is salted per process; use ``zlib`` / ``hashlib``
* guard the entry point with ``if __name__ == "__main__":``

Run:
    python examples/parallel_pipeline.py
"""

from __future__ import annotations

import asyncio
import os
import random
import time
import zlib

from ragrock import DocumentExtractor
from ragrock.pipeline import Pipeline
from ragrock.stage import (
    DetectStage,
    ExtractionJob,
    ExtractStage,
    Failed,
    LoadStage,
    ParallelStage,
    SyncStage,
)

N_DOCS = 24
WORDS_PER_DOC = 4000
VOCAB = "retrieval augmented generation vector index chunk embed rerank query answer".split()


class _MinHash:
    """MinHash signature of word 5-shingles.

    Args:
        num_perm: Signature length; higher is more accurate and slower.
        shingle: Words per shingle.
        **kwargs: Passed to :class:`~ragrock.stage.Stage`.
    """

    def __init__(self, num_perm: int = 128, shingle: int = 5, **kwargs):
        super().__init__(**kwargs)
        self.num_perm = num_perm
        self.shingle = shingle

    def process(self, job: ExtractionJob) -> tuple[str, list[int]]:
        words = job.document.text.lower().split()
        shingles = {
            " ".join(words[i : i + self.shingle]).encode()
            for i in range(len(words) - self.shingle + 1)
        }
        sig = [min(zlib.crc32(s, seed) for s in shingles) for seed in range(1, self.num_perm + 1)]
        return job.file_name, sig


class MinHashStage(_MinHash, ParallelStage):
    """MinHash in worker processes."""


class ThreadMinHashStage(_MinHash, SyncStage):
    """Same work in threads, for comparison."""


def make_docs() -> list[ExtractionJob]:
    """Random HTML docs; every 4th one is a lightly edited copy of the previous doc."""
    rng = random.Random(0)
    jobs, prev = [], []
    for i in range(N_DOCS):
        if i % 4 == 3:
            words = [w if rng.random() > 0.03 else rng.choice(VOCAB) for w in prev]
        else:
            words = [rng.choice(VOCAB) + str(rng.randint(0, 50)) for _ in range(WORDS_PER_DOC)]
        prev = words
        html = f"<html><body><h1>Doc {i}</h1><p>{' '.join(words)}</p></body></html>"
        jobs.append(ExtractionJob(html.encode(), i, file_name=f"doc_{i:02d}.html"))
    return jobs


def similarity(a: list[int], b: list[int]) -> float:
    return sum(x == y for x, y in zip(a, b)) / len(a)


async def run(minhash_stage) -> tuple[float, dict[str, list[int]]]:
    extractor = DocumentExtractor()
    pipe = Pipeline(
        LoadStage(),
        DetectStage(extractor.registry),
        ExtractStage(extractor.registry, workers=4),
        minhash_stage,
    )
    t0 = time.perf_counter()
    sigs = {}
    async for out in pipe.run(make_docs()):
        if isinstance(out, Failed):
            print(f"FAILED in {out.stage}: {out.error!r}")
        else:
            sigs[out[0]] = out[1]
    elapsed = time.perf_counter() - t0
    print(f"{type(minhash_stage).__name__:<20} {len(sigs)} docs in {elapsed:.2f}s")
    return elapsed, sigs


async def main() -> None:
    workers = os.cpu_count() or 4
    print(f"{N_DOCS} docs x {WORDS_PER_DOC} words, {workers} workers\n")
    threads, _ = await run(ThreadMinHashStage(workers=workers))
    procs, sigs = await run(MinHashStage(workers=workers))
    print(f"\nprocesses are {threads / procs:.1f}x faster than threads\n")

    names = sorted(sigs)
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            if (sim := similarity(sigs[a], sigs[b])) > 0.5:
                print(f"near-duplicate: {a} ~ {b}  ({sim:.0%})")


if __name__ == "__main__":  # required: worker processes re-import this module
    asyncio.run(main())
