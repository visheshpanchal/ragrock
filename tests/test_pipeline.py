import asyncio
import os

import pytest

from ragrock.pipeline import Pipeline
from ragrock.stage import AsyncStage, Failed, ParallelStage, Stage, SyncStage


# --------------------------------------------------------------------- stages
class AddOne(SyncStage):
    def process(self, item):
        return item + 1


class Double(AsyncStage):
    running = 0
    peak = 0

    def __init__(self, delay=0.0, **kw):
        super().__init__(**kw)
        self.delay = delay

    async def process(self, item):
        cls = type(self)
        cls.running += 1
        cls.peak = max(cls.peak, cls.running)
        try:
            await asyncio.sleep(self.delay)
        finally:
            cls.running -= 1
        return item * 2


class Pid(ParallelStage):
    def process(self, item):
        return item, os.getpid()


class Boom(SyncStage):
    def process(self, item):
        if item == 2:
            raise ValueError("bad item")
        return item


class Lifecycle(AsyncStage):
    def __init__(self, fail_setup=False, **kw):
        super().__init__(**kw)
        self.fail_setup = fail_setup
        self.events = []

    async def setup(self):
        self.events.append("setup")
        if self.fail_setup:
            raise RuntimeError("setup failed")

    async def teardown(self):
        self.events.append("teardown")

    async def process(self, item):
        return item


class Custom(Stage):
    async def _execute(self, item, ctx):
        return self.process(item)

    def process(self, item):
        return -item


@pytest.fixture(autouse=True)
def _reset():
    Double.running = Double.peak = 0


def run(pipe, source):
    return asyncio.run(pipe.collect(source))


# ---------------------------------------------------------------------- tests
def test_validation():
    with pytest.raises(ValueError, match="at least one stage"):
        run(Pipeline(), [1])
    with pytest.raises(TypeError, match="not a Stage"):
        Pipeline(lambda x: x)
    with pytest.raises(TypeError, match="not a Stage"):
        Pipeline().add_stage(int)
    with pytest.raises(TypeError, match="only allowed when passing a Stage class"):
        Pipeline().add_stage(AddOne(), workers=2)
    with pytest.raises(ValueError, match="workers"):
        AddOne(workers=-1)


def test_add_stage_instances_and_classes():
    pipe = Pipeline(threads=4, processes=2)
    assert pipe.add_stage(AddOne()) is pipe  # chainable
    pipe.add_stage(Double, delay=0.0, name="dbl", workers=2)
    assert [s.name for s in pipe.stages] == ["AddOne", "dbl"]
    assert pipe.stages[1].workers == 2
    assert sorted(run(pipe, range(5))) == [2, 4, 6, 8, 10]


def test_add_stage_after_constructor_stages():
    pipe = Pipeline(AddOne())
    pipe.add_stage(AddOne).add_stage(Double())
    assert run(pipe, range(3)) == [4, 6, 8]


@pytest.mark.parametrize("double", [True, False])
def test_conditional_pipeline(double):
    pipe = Pipeline(threads=2).add_stage(AddOne)
    if double:
        pipe.add_stage(Double)
    assert run(pipe, [1, 2]) == ([4, 6] if double else [2, 3])


def test_report_empty_pipeline():
    assert "stage" in Pipeline().report()


def test_sync_and_async_stages_in_order():
    assert run(Pipeline(AddOne(), Double()), range(5)) == [2, 4, 6, 8, 10]


def test_async_source():
    async def gen():
        for i in range(3):
            yield i

    assert run(Pipeline(AddOne()), gen()) == [1, 2, 3]


def test_workers_run_concurrently():
    out = run(Pipeline(Double(delay=0.02, workers=4)), range(8))
    assert sorted(out) == [0, 2, 4, 6, 8, 10, 12, 14]
    assert Double.peak == 4


def test_parallel_stage_uses_processes():
    out = run(Pipeline(Pid(workers=2), processes=2), range(4))
    assert [x for x, _ in sorted(out)] == [0, 1, 2, 3]
    assert all(pid != os.getpid() for _, pid in out)


def test_failed_items_pass_through_later_stages():
    pipe = Pipeline(Boom(), AddOne())
    out = run(pipe, [1, 2, 3])
    assert out[0] == 2 and out[2] == 4
    failed = out[1]
    assert isinstance(failed, Failed)
    assert (failed.stage, failed.item, str(failed.error)) == ("Boom", 2, "bad item")
    assert (pipe.stages[0].processed, pipe.stages[0].errors) == (2, 1)
    assert pipe.stages[1].processed == 2


def test_setup_and_teardown():
    stage = Lifecycle()
    assert run(Pipeline(stage), [1]) == [1]
    assert stage.events == ["setup", "teardown"]


def test_setup_error_raises_instead_of_hanging():
    with pytest.raises(RuntimeError, match="setup failed"):
        asyncio.run(asyncio.wait_for(Pipeline(Lifecycle(fail_setup=True)).collect([1]), 5))


def test_source_error_raises():
    def bad():
        yield 1
        raise OSError("source broke")

    with pytest.raises(OSError, match="source broke"):
        run(Pipeline(AddOne()), bad())


def test_early_break_cleans_up():
    async def main():
        async for x in Pipeline(AddOne(), queue_size=1).run(range(1000)):
            return x

    assert asyncio.run(main()) == 1


def test_metrics_reset_between_runs():
    pipe = Pipeline(AddOne())
    run(pipe, range(3))
    run(pipe, range(2))
    assert pipe.stages[0].processed == 2


def test_report(caplog):
    pipe = Pipeline(AddOne(), Double(name="dbl"), Custom())
    run(pipe, [1])
    out = pipe.report()
    assert "SyncStage" in out and "AsyncStage" in out and "Custom" in out and "dbl" in out
    assert out in caplog.text  # also logged at INFO


# ------------------------------------------------------------------ sync API
class TestSync:
    def test_run_sync_and_collect_sync(self):
        pipe = Pipeline(AddOne(), Double())
        assert list(pipe.run_sync(range(3))) == [2, 4, 6]
        assert pipe.collect_sync(range(2)) == [2, 4]

    def test_failed_items(self):
        out = Pipeline(Boom()).collect_sync([1, 2])
        assert out[0] == 1 and isinstance(out[1], Failed)

    def test_parallel_stage(self):
        out = Pipeline(Pid(workers=2), processes=2).collect_sync(range(3))
        assert sorted(x for x, _ in out) == [0, 1, 2]

    def test_errors_raise(self):
        with pytest.raises(RuntimeError, match="setup failed"):
            Pipeline(Lifecycle(fail_setup=True)).collect_sync([1])

        def bad():
            yield 1
            raise OSError("source broke")

        with pytest.raises(OSError, match="source broke"):
            Pipeline(AddOne()).collect_sync(bad())

    def test_early_break_stops_and_tears_down(self):
        stage = Lifecycle()
        for x in Pipeline(stage, queue_size=1).run_sync(range(10_000)):
            break
        assert x == 0 and stage.events == ["setup", "teardown"]

    def test_works_inside_running_loop(self):
        async def main():  # asyncio.run() here would fail; run_sync must not
            return Pipeline(AddOne()).collect_sync([1, 2])

        assert asyncio.run(main()) == [2, 3]


def test_report_fits_long_names():
    pipe = Pipeline(AddOne(name="a_really_long_stage_name"))
    pipe.collect_sync([1])
    row = pipe.report().splitlines()[1]
    assert row.startswith("a_really_long_stage_name  SyncStage")


def test_pipeline_logs(caplog):
    run(Pipeline(Boom()), [1, 2])
    assert "pipeline start: Boom" in caplog.text
    assert "Boom: item failed: ValueError('bad item')" in caplog.text
    assert "pipeline done: 2 items (1 failed)" in caplog.text


def test_crash_and_early_stop_are_logged(caplog):
    with pytest.raises(RuntimeError):
        Pipeline(Lifecycle(fail_setup=True)).collect_sync([1])
    assert "pipeline crashed: RuntimeError('setup failed')" in caplog.text
    for _ in Pipeline(AddOne(), queue_size=1).run_sync(range(100)):
        break
    assert "stopped early by the consumer" in caplog.text
