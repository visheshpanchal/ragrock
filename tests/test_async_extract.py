"""AsyncExtractStage, AsyncBaseExtractor and async function extractors."""

import asyncio
import threading
import time

import pytest

from ragrock import Document, DocumentExtractor, DocumentMetadata, UnsupportedFileType
from ragrock.extractors import AsyncBaseExtractor
from ragrock.extractors.registry import (
    AsyncFunctionExtractor,
    ExtractorRegistry,
    FunctionExtractor,
)
from ragrock.pipeline import Pipeline
from ragrock.stage import (
    AsyncExtractStage,
    DetectStage,
    ExtractionJob,
    ExtractStage,
    Failed,
    LoadStage,
    ParallelExtractStage,
    is_async_extractor,
)

HTML = b"<html><head><title>T</title></head><body><h1>Hello</h1><p>World</p></body></html>"


def _doc(metadata: DocumentMetadata, text: str) -> Document:
    return Document(text=text, markdown=text, metadata=metadata, confidence=1.0)


# Top level so ParallelExtractStage can pickle them.
async def async_upper(data: bytes, metadata: DocumentMetadata) -> Document:
    await asyncio.sleep(0)
    return _doc(metadata, data.decode().upper())


def sync_lower(data: bytes, metadata: DocumentMetadata) -> Document:
    return _doc(metadata, data.decode().lower())


class SleepyRemote(AsyncBaseExtractor):
    """Stands in for a remote OCR / LLM service: waits, records where it ran."""

    delay = 0.2

    def __init__(self, config=None):
        super().__init__(config)
        self.threads: list[str] = []

    async def aextract(self, data, metadata):
        self.threads.append(threading.current_thread().name)
        await asyncio.sleep(self.delay)
        return _doc(metadata, f"remote:{data.decode()}")


def _pipe(registry, **stage_kwargs):
    return Pipeline(
        LoadStage(),
        DetectStage(registry),
        AsyncExtractStage(registry, **stage_kwargs),
        threads=4,
    )


def _jobs(*sources, file_type=None):
    return [ExtractionJob(s, i, file_type=file_type) for i, s in enumerate(sources)]


# ------------------------------------------------------------------ registry
class TestRegistry:
    def test_async_function_is_wrapped(self):
        reg = ExtractorRegistry()
        reg.register("up", async_upper)
        reg.register("low", sync_lower)
        assert isinstance(reg["up"], AsyncFunctionExtractor)
        assert isinstance(reg["low"], FunctionExtractor)

    def test_is_async_extractor(self):
        reg = ExtractorRegistry.default()
        reg.register("up", async_upper)
        reg.register("remote", SleepyRemote)
        assert is_async_extractor(reg["up"])
        assert is_async_extractor(reg["remote"])
        assert not is_async_extractor(reg["pdf"])
        assert not is_async_extractor(reg["html"])
        assert not is_async_extractor(object())

    def test_duck_typed_aextract_counts(self):
        class Duck:
            async def aextract(self, data, metadata): ...

        assert is_async_extractor(Duck())


# ------------------------------------------------------------- the stage
class TestAsyncExtractStage:
    def test_kind_and_workers(self):
        stage = AsyncExtractStage(ExtractorRegistry.default(), workers=8)
        assert stage.kind == "AsyncStage"
        assert stage.workers == 8

    def test_builtin_sync_extractor(self):
        reg = ExtractorRegistry.default()
        [out] = _pipe(reg).collect_sync(_jobs(HTML))
        assert not isinstance(out, Failed)
        assert "Hello" in out.document.markdown
        assert out.document.metadata.title == "T"
        assert out.data == b""  # raw bytes released, like ExtractStage

    def test_sync_extractor_runs_in_pipeline_thread_pool(self):
        seen: list[str] = []

        def record(data, metadata):
            seen.append(threading.current_thread().name)
            return _doc(metadata, "x")

        reg = ExtractorRegistry()
        reg.register("rec", record)
        out = _pipe(reg).collect_sync(_jobs(b"a", b"b", file_type="rec"))
        assert all(not isinstance(o, Failed) for o in out)
        # ThreadPoolExecutor names its threads ThreadPoolExecutor-N_M; the loop
        # thread used by run_sync() is "ragrock-pipeline".
        assert seen and all(name.startswith("ThreadPoolExecutor") for name in seen)

    def test_sync_extractor_does_not_block_the_loop(self):
        def slow(data, metadata):
            time.sleep(0.3)
            return _doc(metadata, "slow")

        reg = ExtractorRegistry()
        reg.register("slow", slow)
        t0 = time.perf_counter()
        out = _pipe(reg, workers=4).collect_sync(_jobs(*[b"x"] * 4, file_type="slow"))
        elapsed = time.perf_counter() - t0
        assert len(out) == 4 and all(not isinstance(o, Failed) for o in out)
        assert elapsed < 0.9  # serial would be 1.2s

    def test_async_extractor_runs_on_the_event_loop(self):
        reg = ExtractorRegistry()
        reg.register("remote", SleepyRemote)
        out = _pipe(reg, workers=2).collect_sync(_jobs(b"a", b"b", file_type="remote"))
        assert sorted(o.document.text for o in out) == ["remote:a", "remote:b"]
        assert reg["remote"].threads == ["ragrock-pipeline", "ragrock-pipeline"]

    def test_async_extractor_concurrency_without_threads(self):
        reg = ExtractorRegistry()
        reg.register("remote", SleepyRemote)
        n = 20
        pipe = Pipeline(
            LoadStage(workers=4),
            DetectStage(reg),
            AsyncExtractStage(reg, workers=n),
            threads=4,  # far fewer threads than documents in flight
        )
        t0 = time.perf_counter()
        out = pipe.collect_sync(_jobs(*[b"x"] * n, file_type="remote"))
        elapsed = time.perf_counter() - t0
        assert len(out) == n and all(not isinstance(o, Failed) for o in out)
        assert elapsed < SleepyRemote.delay * 4  # serial: 4s; 4 threads: 1s

    def test_mixed_registry_in_one_run(self):
        reg = ExtractorRegistry.default()
        reg.register("up", async_upper, extensions=[".up"])
        jobs = [
            ExtractionJob(HTML, 0, file_name="page.html"),
            ExtractionJob(b"shout", 1, file_name="x.up"),
        ]
        out = sorted(_pipe(reg, workers=2).collect_sync(jobs), key=lambda j: j.index)
        assert "Hello" in out[0].document.markdown
        assert out[1].document.text == "SHOUT"

    def test_extractor_error_becomes_failed(self):
        async def boom(data, metadata):
            raise RuntimeError("service down")

        reg = ExtractorRegistry()
        reg.register("boom", boom)
        [out] = _pipe(reg).collect_sync(_jobs(b"x", file_type="boom"))
        assert isinstance(out, Failed)
        assert out.stage == "AsyncExtractStage"
        assert "service down" in str(out.error)

    def test_unregistered_type_becomes_failed(self):
        reg = ExtractorRegistry()
        [out] = _pipe(reg).collect_sync(_jobs(b"x", file_type="nope"))
        assert isinstance(out, Failed)
        assert isinstance(out.error, UnsupportedFileType)

    def test_async_run(self):
        reg = ExtractorRegistry.default()
        reg.register("up", async_upper)

        async def main():
            return [o async for o in _pipe(reg).run(_jobs(b"hi", file_type="up"))]

        [out] = asyncio.run(main())
        assert out.document.text == "HI"

    def test_process_outside_a_pipeline(self):
        reg = ExtractorRegistry.default()
        reg.register("up", async_upper)
        stage = AsyncExtractStage(reg)
        load, detect = LoadStage(), DetectStage(reg)

        def prepare(job):
            return detect.process(load.process(job))

        async def main():
            a = await stage.process(prepare(ExtractionJob(HTML, 0, file_name="p.html")))
            b = await stage.process(prepare(ExtractionJob(b"hi", 1, file_type="up")))
            return a, b

        a, b = asyncio.run(main())
        assert "Hello" in a.document.markdown
        assert b.document.text == "HI"

    def test_metrics(self):
        reg = ExtractorRegistry()
        reg.register("up", async_upper)
        stage = AsyncExtractStage(reg)
        Pipeline(stage).collect_sync(
            DetectStage(reg).process(j) for j in _jobs(b"a", b"b", file_type="up")
        )
        assert (stage.processed, stage.errors) == (2, 0)


# --------------------------------------- async extractors in the other paths
class TestAsyncExtractorEverywhere:
    def test_document_extractor_extract(self):
        ex = DocumentExtractor()
        ex.register("up", async_upper)
        assert ex.extract(b"hi", file_type="up").text == "HI"

    def test_extract_inside_a_running_loop(self):
        ex = DocumentExtractor()
        ex.register("up", async_upper)

        async def main():
            return ex.extract(b"hi", file_type="up")  # sync call while a loop runs

        assert asyncio.run(main()).text == "HI"

    def test_thread_extract_stage(self):
        reg = ExtractorRegistry()
        reg.register("remote", SleepyRemote)
        pipe = Pipeline(DetectStage(reg), ExtractStage(reg, workers=2))
        out = pipe.collect_sync(
            ExtractionJob(b"a", i, file_type="remote", data=b"a") for i in range(2)
        )
        assert [o.document.text for o in out] == ["remote:a", "remote:a"]

    def test_parallel_extract_stage(self):
        reg = ExtractorRegistry()
        reg.register("up", async_upper)
        pipe = Pipeline(DetectStage(reg), ParallelExtractStage(reg, workers=2), processes=2)
        out = pipe.collect_sync(
            ExtractionJob(b"hi", i, file_type="up", data=b"hi") for i in range(2)
        )
        assert [o.document.text for o in out] == ["HI", "HI"]

    def test_extract_many_and_directory(self, tmp_path):
        (tmp_path / "a.up").write_bytes(b"abc")
        (tmp_path / "b.html").write_bytes(HTML)
        ex = DocumentExtractor()
        ex.register("up", async_upper, extensions=[".up"])
        docs = ex.extract_directory(tmp_path, max_workers=2)
        assert docs[0].text == "ABC"
        assert "Hello" in docs[1].markdown


@pytest.mark.parametrize("stage_cls", [ExtractStage, AsyncExtractStage])
def test_same_output_as_extract_stage(stage_cls):
    reg = ExtractorRegistry.default()
    pipe = Pipeline(LoadStage(), DetectStage(reg), stage_cls(reg), threads=4)
    [out] = pipe.collect_sync([ExtractionJob(HTML, 0, file_name="p.html")])
    assert out.document.markdown == "# Hello\n\nWorld"
