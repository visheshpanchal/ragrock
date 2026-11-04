import asyncio
import logging

import pytest

from ragrock.pipeline import (
    AsyncPipeline,
    ParallelPipeline,
    PipelineContext,
    PipelineError,
    Stage,
    StageRecord,
    SyncPipeline,
    strict_merge,
)


# --------------------------------------------------------------------- stages
class Put(Stage):
    """Sync stage: writes ``key = fn(ctx)``."""

    def __init__(self, key, fn=lambda ctx: True, **kw):
        super().__init__(kw.pop("name", f"put:{key}"), **kw)
        self.key, self.fn = key, fn

    def process(self, ctx):
        return {self.key: self.fn(ctx)}


class APut(Stage):
    """Async stage with an optional delay; tracks how many run at once."""

    running = 0
    peak = 0

    def __init__(self, key, value=True, delay=0.0, **kw):
        super().__init__(kw.pop("name", f"aput:{key}"), **kw)
        self.key, self.value, self.delay = key, value, delay

    async def aprocess(self, ctx):
        cls = type(self)
        cls.running += 1
        cls.peak = max(cls.peak, cls.running)
        try:
            await asyncio.sleep(self.delay)
        finally:
            cls.running -= 1
        return {self.key: self.value}


class Flaky(Stage):
    def __init__(self, failures, **kw):
        super().__init__("flaky", retry_delay_s=0, **kw)
        self.failures = failures
        self.calls = 0

    def process(self, ctx):
        self.calls += 1
        if self.calls <= self.failures:
            raise RuntimeError(f"fail {self.calls}")
        return {"flaky": self.calls}


class AFlaky(Flaky):
    async def aprocess(self, ctx):
        return Flaky.process(self, ctx)


class Nothing(Stage):
    pass


class ReturnsNone(Stage):
    def process(self, ctx):
        return None


@pytest.fixture(autouse=True)
def _reset_counters():
    APut.running = APut.peak = 0


# -------------------------------------------------------------------- context
def test_context_access_and_fork():
    ctx = PipelineContext(data={"a": 1})
    ctx.records.append(StageRecord("s", "success", 0.0, 1))
    assert ctx["a"] == 1 and ctx.get("b", 2) == 2
    child = ctx.fork()
    child.data["a"] = 9
    assert ctx["a"] == 1 and child.records == []


# ---------------------------------------------------------------------- Stage
class TestStage:
    def test_default_name_and_validation(self):
        assert ReturnsNone().name == "ReturnsNone"
        with pytest.raises(ValueError, match="retries"):
            ReturnsNone(retries=-1)

    def test_invoke_records_success(self):
        ctx = PipelineContext()
        assert Put("x").invoke(ctx) == {"x": True}
        (rec,) = ctx.records
        assert (rec.name, rec.status, rec.attempts, rec.error) == ("put:x", "success", 1, None)
        assert rec.duration_s >= 0

    def test_none_result_becomes_empty(self):
        assert ReturnsNone().invoke(PipelineContext()) == {}
        assert asyncio.run(ReturnsNone().ainvoke(PipelineContext())) == {}

    def test_must_implement_something(self):
        ctx = PipelineContext()
        with pytest.raises(PipelineError, match="must implement") as info:
            Nothing().invoke(ctx)
        assert info.value.stage_name == "Nothing"
        assert isinstance(info.value.__cause__, NotImplementedError)
        assert ctx.records[0].status == "failed"

    def test_async_stage_runs_from_sync_invoke(self):
        assert APut("k", 5).invoke(PipelineContext()) == {"k": 5}

    def test_sync_stage_runs_from_ainvoke(self):
        assert asyncio.run(Put("k", lambda c: 7).ainvoke(PipelineContext())) == {"k": 7}

    @pytest.mark.parametrize("cls", [Flaky, AFlaky])
    def test_retries_until_success(self, cls):
        stage, ctx = cls(failures=2, retries=2), PipelineContext()
        result = stage.invoke(ctx) if cls is Flaky else asyncio.run(stage.ainvoke(ctx))
        assert result == {"flaky": 3}
        assert ctx.records[-1].attempts == 3 and ctx.records[-1].status == "success"

    @pytest.mark.parametrize("cls", [Flaky, AFlaky])
    def test_gives_up_after_retries(self, cls):
        stage, ctx = cls(failures=5, retries=1), PipelineContext()
        with pytest.raises(PipelineError, match="Stage 'flaky' failed: RuntimeError\\('fail 2'\\)"):
            stage.invoke(ctx) if cls is Flaky else asyncio.run(stage.ainvoke(ctx))
        assert stage.calls == 2
        assert ctx.records[-1].attempts == 2 and "fail 2" in ctx.records[-1].error

    def test_optional_failure_is_logged(self, caplog):
        ctx = PipelineContext()
        with caplog.at_level(logging.WARNING, logger="ragrock.pipeline"):
            assert Flaky(failures=1, required=False).invoke(ctx) == {}
        assert "Optional stage flaky failed" in caplog.text
        assert ctx.records[0].status == "failed"

    def test_backoff_is_exponential(self):
        s = ReturnsNone(retry_delay_s=0.5)
        assert [s._backoff(n) for n in (1, 2, 3)] == [0.5, 1.0, 2.0]

    def test_timeout(self):
        ctx = PipelineContext()
        with pytest.raises(PipelineError) as info:
            asyncio.run(APut("slow", delay=1, timeout_s=0.01).ainvoke(ctx))
        assert isinstance(info.value.__cause__, TimeoutError)


# ------------------------------------------------------------------ pipelines
def test_pipeline_needs_stages():
    with pytest.raises(ValueError, match="at least one stage"):
        SyncPipeline([])


@pytest.mark.parametrize("cls", [SyncPipeline, AsyncPipeline])
class TestSequential:
    def stages(self):
        return [
            Put("a", lambda c: c["seed"] + 1),
            APut("b", "async"),
            Put("c", lambda c: (c["a"], c["b"])),
        ]

    def test_run(self, cls):
        ctx = cls(self.stages()).run({"seed": 1})
        assert ctx.data == {"seed": 1, "a": 2, "b": "async", "c": (2, "async")}
        assert [r.name for r in ctx.records] == ["put:a", "aput:b", "put:c"]

    def test_arun(self, cls):
        ctx = asyncio.run(cls(self.stages()).arun({"seed": 0}))
        assert ctx["c"] == (1, "async")

    def test_inputs_are_copied(self, cls):
        inputs = {"seed": 1}
        cls([Put("seed", lambda c: 99)]).run(inputs)
        assert inputs == {"seed": 1}

    def test_required_failure_stops(self, cls):
        after = Put("after")
        with pytest.raises(PipelineError):
            cls([Flaky(failures=1), after]).run()


class TestNesting:
    def test_pipeline_as_stage_returns_only_changes(self):
        shared = object()
        inner = SyncPipeline(
            [Put("new", lambda c: 1), Put("same", lambda c: c["same"])], name="inner"
        )
        ctx = PipelineContext(data={"same": shared})
        assert inner.invoke(ctx) == {"new": 1}
        assert [r.name for r in ctx.records] == ["put:new", "put:same", "inner"]

    @pytest.mark.parametrize("inner_cls", [SyncPipeline, AsyncPipeline, ParallelPipeline])
    def test_nested_inside_async(self, inner_cls):
        inner = inner_cls([APut("x", 1), Put("y", lambda c: 2)], name="inner")
        ctx = AsyncPipeline([inner, Put("z", lambda c: c["x"] + c["y"])]).run()
        assert ctx["z"] == 3

    def test_inner_records_kept_on_failure(self):
        inner = SyncPipeline([Put("ok"), Flaky(failures=1)], name="inner")
        ctx = PipelineContext()
        with pytest.raises(PipelineError) as info:
            inner.invoke(ctx)
        assert info.value.stage_name == "inner"
        assert [(r.name, r.status) for r in ctx.records] == [
            ("put:ok", "success"),
            ("flaky", "failed"),
            ("inner", "failed"),
        ]


class TestParallel:
    def test_runs_concurrently_and_keeps_order(self):
        stages = [APut("a", 1, delay=0.05), APut("b", 2, delay=0.0), APut("c", 3, delay=0.02)]
        ctx = ParallelPipeline(stages).run({"seed": 0})
        assert ctx.data == {"seed": 0, "a": 1, "b": 2, "c": 3}
        assert APut.peak == 3
        assert sorted(r.name for r in ctx.records) == ["aput:a", "aput:b", "aput:c"]

    def test_max_concurrency(self):
        ParallelPipeline([APut(k, delay=0.01) for k in "abcd"], max_concurrency=2).run()
        assert APut.peak == 2

    def test_invalid_concurrency(self):
        with pytest.raises(ValueError, match="max_concurrency"):
            ParallelPipeline([Put("a")], max_concurrency=0)

    def test_branches_cannot_see_each_other(self):
        ctx = ParallelPipeline([Put("a", lambda c: 1), Put("b", lambda c: c.get("a"))]).run()
        assert ctx["b"] is None

    def test_duplicate_keys_rejected(self):
        with pytest.raises(ValueError, match=r"same keys: \['k'\]"):
            ParallelPipeline([Put("k", name="one"), Put("k", name="two")]).run()

    def test_custom_merge(self):
        def last_wins(results):
            out = {}
            for r in results:
                out.update(r)
            return out

        ctx = ParallelPipeline([APut("k", 1, delay=0.02), APut("k", 2)], merge=last_wins).run()
        assert ctx["k"] == 2  # stage order, not completion order

    def test_required_failure_propagates_and_records(self):
        ctx_holder = {}

        class Capture(ParallelPipeline):
            async def _arun(self, ctx):
                ctx_holder["ctx"] = ctx
                await super()._arun(ctx)

        with pytest.raises(PipelineError, match="flaky"):
            Capture([AFlaky(failures=1), APut("slow", delay=0.5)]).run()
        names = {r.name for r in ctx_holder["ctx"].records}
        assert "flaky" in names

    def test_optional_failure_is_skipped(self):
        ctx = ParallelPipeline([AFlaky(failures=1, required=False), APut("ok")]).run()
        assert ctx.data == {"ok": True}

    def test_arun(self):
        ctx = asyncio.run(ParallelPipeline([APut("a"), Put("b")]).arun())
        assert ctx.data == {"a": True, "b": True}


def test_strict_merge():
    assert strict_merge([{"a": 1}, {}, {"b": 2}]) == {"a": 1, "b": 2}
    with pytest.raises(ValueError, match=r"\['a', 'b'\]"):
        strict_merge([{"a": 1, "b": 1}, {"b": 2, "a": 2}])
