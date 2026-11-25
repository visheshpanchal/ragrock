import asyncio
import json
import math

import pytest

from ragrock import DocumentExtractor
from ragrock.evaluation import (
    EvalOptions,
    Evaluator,
    JsonlReporter,
    Labeled,
    LogReporter,
    MemoryReporter,
    Reporter,
    RunEvaluator,
    Stat,
    Trace,
    capture,
    evaluator,
    increment,
    is_recording,
    load_run,
    record,
    replay,
)
from ragrock.evaluation.evaluator import is_sampled
from ragrock.evaluation.options import resolve
from ragrock.pipeline import Pipeline
from ragrock.stage import (
    AsyncExtractStage,
    AsyncStage,
    CleanStage,
    DetectStage,
    ExtractionJob,
    ExtractStage,
    Failed,
    LoadStage,
    ParallelExtractStage,
    ParallelStage,
    SyncStage,
)

HTML = b"<html><head><title>T</title></head><body><h1>Intro</h1><p>Hello   world.</p></body></html>"


# --------------------------------------------------------------------- stages
# Module level: ParallelStage instances are pickled to worker processes.
class SyncAdd(SyncStage):
    def process(self, x):
        record("seen", x)
        increment("calls")
        increment("calls")
        capture("raw", [x])
        return x + 1


class AsyncDouble(AsyncStage):
    async def process(self, x):
        await asyncio.sleep(0)
        record("recording", is_recording())
        capture("doubled", x * 2)
        return x * 2


class ParSquare(ParallelStage):
    def process(self, x):
        record("child", x)
        capture("sq", x * x)
        return x * x

    def metrics(self, item, out):  # runs in the parent
        return {"parent": out}


class Boom(SyncStage):
    def process(self, x):
        if x == 2:
            raise ValueError("bad")
        return x


class BadMetrics(SyncStage):
    def process(self, x):
        return x

    def metrics(self, item, out):
        raise RuntimeError("metric broke")


class Hit(Evaluator):
    requires = {"AsyncDouble": ["doubled"]}

    def evaluate(self, item, trace):
        return {
            "hit": item == trace.labels.get("want"),
            "doubled": trace.captured("AsyncDouble", "doubled"),
        }


class AsyncJudge(Evaluator):
    name = "judge"

    def __init__(self):
        self.events = []

    async def setup(self):
        self.events.append("setup")

    async def teardown(self):
        self.events.append("teardown")

    async def evaluate(self, item, trace):
        await asyncio.sleep(0)
        return 0.5


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    monkeypatch.delenv("RAGROCK_EVAL", raising=False)
    monkeypatch.delenv("RAGROCK_EVAL_SAMPLE", raising=False)


def pipe(*stages, **kw):
    kw.setdefault("reporters", [])
    return Pipeline(*stages, **kw)


# ----------------------------------------------------------------- off (default)
def test_off_by_default_has_no_trace_and_unwraps_labeled():
    p = pipe(SyncAdd())
    out = p.collect_sync([Labeled(1, {"a": 1}), 2], with_trace=True)
    assert out == [(2, None), (3, None)]
    assert p.last_summary is None


def test_record_outside_a_pipeline_is_a_noop():
    record("x", 1)
    capture("y", 2)
    increment("z")
    assert not is_recording()
    assert SyncAdd().process(1) == 2


# ----------------------------------------------------------------- recording
def test_stats_mode_records_sync_async_parallel_but_drops_capture():
    p = pipe(SyncAdd(), AsyncDouble(), ParSquare(workers=2), processes=2)
    out = p.collect_sync([1, 2], evaluation="stats", with_trace=True)
    assert sorted(x for x, _ in out) == [16, 36]
    trace = next(t for x, t in out if x == 16)
    assert trace.metric("SyncAdd", "seen") == 1
    assert trace.metric("SyncAdd", "calls") == 2
    assert trace.metric("AsyncDouble", "recording") is True
    assert trace.metric("ParSquare", "child") == 4  # recorded in the worker process
    assert trace.metric("ParSquare", "parent") == 16  # from metrics() in the parent
    assert all(not r.capture for r in trace.stages.values())
    assert list(trace.stages) == ["SyncAdd", "AsyncDouble", "ParSquare"]
    assert trace.stages["ParSquare"].kind == "ParallelStage"
    assert trace.duration > 0


def test_full_mode_keeps_capture_including_from_processes():
    p = pipe(SyncAdd(), ParSquare(workers=1), processes=1)
    [(_, trace)] = p.collect_sync([3], evaluation="full", with_trace=True)
    assert trace.captured("SyncAdd", "raw") == [3]
    assert trace.captured("ParSquare", "sq") == 16
    assert trace.captured("missing", "x", "dflt") == "dflt"
    assert trace.metric("missing", "x") is None


def test_failed_item_records_failure_and_skips_later_stages():
    p = pipe(Boom(), SyncAdd())
    out = p.collect_sync([1, 2], evaluation="stats", with_trace=True)
    failed, trace = out[1]
    assert isinstance(failed, Failed)
    assert trace.failed
    assert trace.stages["Boom"].status == "failed"
    assert "ValueError('bad')" in trace.stages["Boom"].error
    assert trace.stages["SyncAdd"].status == "skipped"
    s = p.last_summary
    assert (s.items, s.failed) == (2, 1)
    assert (s.stages["Boom"].ok, s.stages["Boom"].failed) == (1, 1)
    assert (s.stages["SyncAdd"].ok, s.stages["SyncAdd"].skipped) == (1, 1)


def test_broken_metrics_hook_does_not_fail_item(caplog):
    [(x, trace)] = pipe(BadMetrics()).collect_sync([1], evaluation="stats", with_trace=True)
    assert x == 1 and trace.stages["BadMetrics"].ok
    assert "metrics() failed" in caplog.text


def test_duplicate_stage_names_rejected_only_when_tracing():
    p = pipe(SyncAdd(), SyncAdd())
    assert p.collect_sync([1]) == [3]
    with pytest.raises(ValueError, match="unique"):
        p.collect_sync([1], evaluation="stats")


def test_labeled_id_and_default_ids():
    out = pipe(SyncAdd()).collect_sync(
        [Labeled(1, {"k": 1}, id="q1"), 5], evaluation="stats", with_trace=True
    )
    assert [t.item_id for _, t in out] == ["q1", "1"]
    assert out[0][1].labels == {"k": 1}


def test_async_source_and_async_api():
    async def gen():
        for i in range(3):
            yield Labeled(i, {"want": 2})

    async def main():
        p = pipe(AsyncDouble(), evaluators=[Hit()])
        out = await p.collect(gen(), EvalOptions(evaluate=True))
        return out, p.last_summary

    out, summary = asyncio.run(main())
    assert sorted(out) == [0, 2, 4]  # workers may emit out of input order
    assert summary.score("Hit", "hit") == pytest.approx(1 / 3)


# ----------------------------------------------------------------- extraction
def test_builtin_extraction_stages_report_metrics():
    ex = DocumentExtractor()
    p = pipe(
        LoadStage(),
        DetectStage(ex.registry),
        ExtractStage(ex.registry),
        CleanStage(),
    )
    [(job, trace)] = p.collect_sync(
        [ExtractionJob(HTML, file_name="a.html")], evaluation="stats", with_trace=True
    )
    assert trace.metric("LoadStage", "bytes") == len(HTML)
    assert trace.metric("DetectStage", "file_type") == "html"
    assert trace.metric("ExtractStage", "words") >= 3
    assert 0 <= trace.metric("ExtractStage", "confidence") <= 1
    assert trace.metric("CleanStage", "chars_after") <= trace.metric("CleanStage", "chars_before")
    assert p.last_summary.stages["DetectStage"].metrics["file_type"].values == {"html": 1}


@pytest.mark.parametrize("cls", [AsyncExtractStage, ParallelExtractStage])
def test_async_and_parallel_extract_stages_report_metrics(cls):
    ex = DocumentExtractor()
    p = pipe(LoadStage(), DetectStage(ex.registry), cls(ex.registry, workers=1), processes=1)
    [(_, trace)] = p.collect_sync(
        [ExtractionJob(HTML, file_name="a.html")], evaluation="stats", with_trace=True
    )
    assert trace.metric(cls.__name__, "file_type") == "html"


def test_record_inside_sync_extractor_under_async_stage():
    def extract(data, metadata):
        record("inside", True)  # runs in a thread started by AsyncExtractStage
        from ragrock.models import Document

        return Document(metadata=metadata, markdown="x", text="x", confidence=1.0)

    ex = DocumentExtractor()
    ex.registry.register("txt", extract, extensions=[".txt"])
    p = pipe(LoadStage(), DetectStage(ex.registry), AsyncExtractStage(ex.registry))
    [(_, trace)] = p.collect_sync(
        [ExtractionJob(b"hi", file_name="a.txt")], evaluation="stats", with_trace=True
    )
    assert trace.metric("AsyncExtractStage", "inside") is True


# ----------------------------------------------------------------- evaluators
def test_evaluators_sync_async_function_and_number_results():
    judge = AsyncJudge()

    @evaluator(requires={"AsyncDouble": ["recording"]})
    def even(item, trace):
        return {"even": item % 4 == 0}

    async def plain(item, trace):
        return None  # skip this item

    p = pipe(AsyncDouble(), evaluators=[Hit(), judge, even, plain])
    out = p.collect_sync(
        [Labeled(i, {"want": 2}) for i in range(4)], evaluation=True, with_trace=True
    )
    out.sort(key=lambda pair: pair[0])  # workers may emit out of input order
    assert [x for x, _ in out] == [0, 2, 4, 6]
    t = out[1][1]
    assert t.evaluations["Hit"] == {"hit": True, "doubled": 2}
    assert t.evaluations["judge"] == {"judge": 0.5}
    assert t.evaluations["even"] == {"even": False}
    assert "plain" not in t.evaluations
    assert judge.events == ["setup", "teardown"]
    s = p.last_summary
    assert s.evaluated == 4
    assert s.score("even", "even") == 0.5
    assert s.score("nope", "x") is None


def test_evaluate_flag_without_evaluate_does_not_score():
    p = pipe(AsyncDouble(), evaluators=[Hit()])
    [(_, t)] = p.collect_sync([1], evaluation="full", with_trace=True)
    assert t.evaluations == {}


def test_failed_items_skipped_unless_on_failed():
    @evaluator(on_failed=True)
    def counts_failures(item, trace):
        return {"failed": isinstance(item, Failed)}

    @evaluator
    def normal(item, trace):
        return 1

    p = pipe(Boom(), evaluators=[counts_failures, normal])
    out = p.collect_sync([1, 2], evaluation=True, with_trace=True)
    assert out[1][1].evaluations == {"counts_failures": {"failed": True}}
    assert set(out[0][1].evaluations) == {"counts_failures", "normal"}


def test_evaluator_errors_and_missing_keys_are_recorded(caplog):
    @evaluator
    def broken(item, trace):
        raise RuntimeError("judge down")

    @evaluator
    def bad_type(item, trace):
        return "nope"

    @evaluator(requires={"SyncAdd": ["not_there"]})
    def needs_key(item, trace):
        return 1

    p = pipe(SyncAdd(), evaluators=[broken, bad_type, needs_key])
    [(x, t)] = p.collect_sync([1], evaluation=True, with_trace=True)
    assert x == 2
    assert "judge down" in t.eval_errors["broken"]
    assert "TypeError" in t.eval_errors["bad_type"]
    assert "missing SyncAdd.not_there" in t.eval_errors["needs_key"]
    assert p.last_summary.eval_errors == {"broken": 1, "bad_type": 1, "needs_key": 1}
    assert "evaluator broken failed" in caplog.text
    assert "failed or skipped" in p.last_summary.table()


def test_requires_unknown_stage_raises_at_start():
    p = pipe(SyncAdd(), evaluators=[Hit()])
    with pytest.raises(ValueError, match="AsyncDouble"):
        p.collect_sync([1], evaluation=True)
    assert p.collect_sync([1], evaluation="stats") == [2]  # fine without evaluate


def test_plain_callable_and_bad_evaluator():
    def score(item, trace):
        return {"v": item}

    p = pipe(SyncAdd(), evaluators=[score])
    p.collect_sync([1], evaluation=True)
    assert p.last_summary.score("score", "v") == 2
    with pytest.raises(TypeError):
        Pipeline(SyncAdd(), evaluators=[42])


def test_sampling_is_deterministic():
    ids = [str(i) for i in range(1000)]
    picked = [i for i in ids if is_sampled(i, 0.2)]
    assert 150 < len(picked) < 250
    assert picked == [i for i in ids if is_sampled(i, 0.2)]
    assert not is_sampled("x", 0) and is_sampled("x", 1)

    p = pipe(SyncAdd(), evaluators=[lambda item, trace: 1])
    out = p.collect_sync(range(200), EvalOptions(evaluate=True, sample=0.5), with_trace=True)
    n = sum(t.sampled for _, t in out)
    assert 0 < n < 200
    assert p.last_summary.evaluated == n


# ----------------------------------------------------------------- run evaluators
class MeanLatency(RunEvaluator):
    needs_traces = True

    def evaluate(self, summary, traces):
        return {"n": len(traces), "items": summary.items}


class SummaryOnly(RunEvaluator):
    name = "summary_only"

    async def evaluate(self, summary, traces):
        return traces


class BrokenRun(RunEvaluator):
    def evaluate(self, summary, traces):
        raise RuntimeError("no")


def test_run_evaluators():
    p = pipe(SyncAdd(), run_evaluators=[MeanLatency(), SummaryOnly(), BrokenRun()])
    p.collect_sync(range(3), evaluation=True)
    rs = p.last_summary.run_scores
    assert rs["MeanLatency"] == {"n": 3, "items": 3}
    assert rs["summary_only"] is None
    assert "RuntimeError" in rs["BrokenRun"]["error"]
    assert "run MeanLatency" in p.last_summary.table()


def test_run_evaluators_skipped_without_evaluate():
    p = pipe(SyncAdd(), run_evaluators=[MeanLatency()])
    p.collect_sync([1], evaluation="stats")
    assert p.last_summary.run_scores == {}


# ----------------------------------------------------------------- reporters
class Recording(Reporter):
    def __init__(self):
        self.events = []

    def on_start(self, info):
        self.events.append(("start", info.run_id))

    async def on_trace(self, trace):
        self.events.append(("trace", trace.item_id))

    def on_summary(self, summary):
        self.events.append(("summary", summary.items))

    async def close(self):
        self.events.append(("close",))


class Exploding(Reporter):
    def on_trace(self, trace):
        raise RuntimeError("dashboard down")

    def close(self):
        raise RuntimeError("close down")


def test_reporter_hook_order_and_custom_summary():
    r = Recording()
    p = pipe(SyncAdd(), reporters=[r])
    p.collect_sync([1, 2], EvalOptions(run_id="r1", tags={"model": "m"}))
    assert r.events == [
        ("start", "r1"),
        ("trace", "0"),
        ("trace", "1"),
        ("summary", 2),
        ("close",),
    ]
    assert p.last_summary.info.tags == {"model": "m"}


def test_broken_reporter_does_not_break_the_run(caplog):
    p = pipe(SyncAdd(), reporters=[Exploding()])
    assert p.collect_sync([1], evaluation="stats") == [2]
    assert "on_trace failed" in caplog.text and "close failed" in caplog.text
    assert p.last_summary.items == 1


def test_default_log_reporter(caplog):
    p = Pipeline(SyncAdd())  # reporters=None -> LogReporter
    assert isinstance(p.reporters[0], LogReporter)
    p.collect_sync([1], evaluation="stats")
    assert "evaluation summary" in caplog.text and "SyncAdd.seen" in caplog.text


def test_memory_reporter_and_summary_dict():
    mem = MemoryReporter()
    p = pipe(SyncAdd(), reporters=[mem])
    p.collect_sync([1, 2], evaluation="stats")
    assert [t.item_id for t in mem.traces] == ["0", "1"]
    assert mem.summary is p.last_summary
    d = mem.summary.to_dict()
    json.dumps(d)
    assert d["stages"]["SyncAdd"]["metrics"]["seen"]["mean"] == 1.5
    assert d["info"]["fingerprint"] == mem.info.fingerprint


def test_close_called_on_crash_and_early_stop_without_summary():
    class BadSetup(AsyncStage):
        async def setup(self):
            raise RuntimeError("setup failed")

        async def process(self, x):
            return x

    r = Recording()
    with pytest.raises(RuntimeError):
        pipe(BadSetup(), reporters=[r]).collect_sync([1], evaluation="stats")
    assert r.events[-1] == ("close",)
    assert not any(e[0] == "summary" for e in r.events)

    r = Recording()
    p = pipe(SyncAdd(), reporters=[r], queue_size=1)
    for _ in p.run_sync(range(100), evaluation="stats"):
        break
    assert r.events[-1] == ("close",) and p.last_summary is None


def test_jsonl_reporter_and_replay(tmp_path, caplog):
    jr = JsonlReporter(tmp_path)
    p = pipe(SyncAdd(), AsyncDouble(), reporters=[jr])
    p.collect_sync(
        [Labeled(i, {"want": 4}, id=f"q{i}") for i in range(3)],
        EvalOptions(mode="full", run_id="base", tags={"model": "a"}),
    )
    assert jr.path == tmp_path / "base.jsonl"
    rows = [json.loads(line) for line in jr.path.read_text().splitlines()]
    assert [r["type"] for r in rows] == ["start", "trace", "trace", "trace", "summary"]

    info, traces = load_run(jr.path)
    assert info.run_id == "base" and len(traces) == 3

    @evaluator(requires={"AsyncDouble": ["doubled"]})
    def hit(item, trace):
        assert item is None  # replay has no live item
        return {"hit": trace.captured("AsyncDouble", "doubled") == trace.labels["want"]}

    mem = MemoryReporter()
    s = replay(jr.path, [hit, AsyncJudge()], [MeanLatency()], [mem], run_id="rescore")
    assert s.run_id == "rescore" and s.info.tags == {"model": "a", "replay_of": "base"}
    assert s.score("hit", "hit") == pytest.approx(1 / 3)
    assert s.run_scores["MeanLatency"] == {"n": 3, "items": 3}
    assert s.info.fingerprint == info.fingerprint
    assert len(mem.traces) == 3
    replay(jr.path, [hit])  # default LogReporter
    assert "evaluation summary" in caplog.text


def test_replay_file_without_start_line(tmp_path):
    t = Trace("a", stages={})
    t2 = Trace.from_dict(
        {"item_id": "b", "stages": {"S": {"stage": "S", "kind": "SyncStage", "metrics": {"m": 1}}}}
    )
    f = tmp_path / "x.jsonl"
    f.write_text("\n".join(json.dumps({"type": "trace", **x.to_dict()}) for x in (t, t2)) + "\n\n")
    s = replay(f, [lambda item, trace: 1], reporters=[], sample=0.0)
    assert s.items == 2 and s.evaluated == 0
    assert s.stages["S"].metrics["m"].mean == 1


def test_jsonl_fixed_path(tmp_path):
    jr = JsonlReporter(path=tmp_path / "sub" / "run.jsonl")
    pipe(SyncAdd(), reporters=[jr]).collect_sync([1], evaluation="stats")
    assert (tmp_path / "sub" / "run.jsonl").exists()
    jr.close()  # second close is a no-op


# ----------------------------------------------------------------- options
def test_options_validation_and_shorthands():
    with pytest.raises(ValueError):
        EvalOptions(mode="bogus")
    with pytest.raises(ValueError):
        EvalOptions(sample=2)
    with pytest.raises(ValueError):
        EvalOptions(workers=0)
    with pytest.raises(TypeError):
        EvalOptions.coerce(3.5)
    assert EvalOptions(mode="off", evaluate=True).mode == "full"
    assert EvalOptions.coerce(True) == EvalOptions(mode="full", evaluate=True)
    assert EvalOptions.coerce(False).mode == "off"
    assert EvalOptions.coerce("stats").mode == "stats"
    assert EvalOptions(run_id="x").with_run_id().run_id == "x"
    assert EvalOptions().with_run_id().run_id


@pytest.mark.parametrize(
    ("env", "mode", "evaluate"),
    [
        ({}, "off", False),
        ({"RAGROCK_EVAL": "0"}, "off", False),
        ({"RAGROCK_EVAL": "stats"}, "stats", False),
        ({"RAGROCK_EVAL": "FULL"}, "full", False),
        ({"RAGROCK_EVAL": "1"}, "full", True),
        ({"RAGROCK_EVAL": "true"}, "full", True),
    ],
)
def test_from_env(env, mode, evaluate):
    o = EvalOptions.from_env(env)
    assert (o.mode, o.evaluate) == (mode, evaluate)


def test_from_env_bad_value_and_sample():
    with pytest.raises(ValueError, match="RAGROCK_EVAL"):
        EvalOptions.from_env({"RAGROCK_EVAL": "maybe"})
    assert EvalOptions.from_env({"RAGROCK_EVAL": "1", "RAGROCK_EVAL_SAMPLE": "0.25"}).sample == 0.25


def test_priority_run_over_pipeline_over_env(monkeypatch):
    monkeypatch.setenv("RAGROCK_EVAL", "stats")
    assert resolve(None, None).mode == "stats"
    assert resolve(None, "full").mode == "full"
    assert resolve(False, "full").mode == "off"

    p = pipe(SyncAdd())  # env says stats
    p.collect_sync([1])
    assert p.last_summary is not None
    p = pipe(SyncAdd(), evaluation=False)
    p.collect_sync([1])
    assert p.last_summary is None
    p.collect_sync([1], evaluation="stats")
    assert p.last_summary is not None


# ----------------------------------------------------------------- stats
def test_stat_aggregation():
    s = Stat()
    for v in (1, True, 3.0, float("nan"), "a", "a", None, [1]):
        s.add(v)
    assert (s.count, s.mean, s.min, s.max) == (3, pytest.approx(5 / 3), 1, 3)
    assert s.values == {"a": 2}
    assert "mean=" in str(s) and repr(s).startswith("Stat(")
    e = Stat()
    assert e.mean is None and e.to_dict() == {"values": {}}
    e.add("x")
    assert str(e) == "x=1"


def test_summary_percentiles():
    p = pipe(AsyncDouble(workers=2))
    p.collect_sync(range(20), evaluation="stats")
    st = p.last_summary.stages["AsyncDouble"]
    assert st.items == 20 and st.p50 <= st.p95 <= st.max_time
    assert st.mean_time >= 0 and not math.isnan(st.mean_time)


def test_trace_roundtrip():
    t = Trace("1", {"a": 1})
    t.evaluations["e"] = {"m": 1}
    assert Trace.from_dict(json.loads(json.dumps(t.to_dict()))) == t


# ------------------------------------------------------------ builder methods
class Threshold(Evaluator):
    def __init__(self, limit):
        self.limit = limit

    def evaluate(self, item, trace):
        return {"over": item > self.limit}


class Tagged(MemoryReporter):
    def __init__(self, tag):
        super().__init__()
        self.tag = tag


def test_builder_methods_match_constructor_args():
    mem = MemoryReporter()
    p = (
        Pipeline(reporters=[])
        .add_stage(SyncAdd)
        .add_evaluator(Threshold, limit=2)
        .add_evaluator(lambda item, trace: {"even": item % 2 == 0}, name="parity")
        .add_run_evaluator(MeanLatency)
        .add_reporter(mem)
        .add_reporter(Tagged, tag="t")
        .set_evaluation(evaluate=True)
    )
    assert p.reporters[1].tag == "t"
    assert sorted(p.collect_sync([1, 2])) == [2, 3]
    evals = {t.item_id: t.evaluations for t in mem.traces}
    assert evals["0"] == {"Threshold": {"over": False}, "parity": {"even": True}}
    assert evals["1"] == {"Threshold": {"over": True}, "parity": {"even": False}}
    assert p.last_summary.run_scores["MeanLatency"] == {"n": 2, "items": 2}
    assert p.reporters[1].summary is p.last_summary


def test_add_reporter_keeps_default_log_reporter():
    p = Pipeline(SyncAdd()).add_reporter(MemoryReporter)
    assert [type(r) for r in p.reporters] == [LogReporter, MemoryReporter]
    assert Pipeline(SyncAdd(), reporters=[]).add_reporter(MemoryReporter).reporters[0]


def test_conditional_evaluators():
    for strict in (True, False):
        p = pipe(SyncAdd())
        if strict:
            p.add_evaluator(Threshold, limit=0)
        p.collect_sync([1], evaluation=True)
        assert ("Threshold" in p.last_summary.scores) is strict


def test_set_evaluation_values():
    p = pipe(SyncAdd())
    assert p.set_evaluation("stats") is p
    assert p.evaluation == EvalOptions(mode="stats")
    assert p.set_evaluation(True).evaluation.evaluate
    assert p.set_evaluation(False).evaluation.mode == "off"
    assert p.set_evaluation(sample=0.5).evaluation.sample == 0.5
    assert p.set_evaluation().evaluation is None
    with pytest.raises(TypeError, match="not both"):
        p.set_evaluation("full", sample=0.5)
    with pytest.raises(TypeError):
        p.set_evaluation(1.5)
    with pytest.raises(ValueError, match="sample"):
        p.set_evaluation(sample=2)


def test_builder_methods_validate_types():
    p = pipe(SyncAdd())
    with pytest.raises(TypeError, match="not an Evaluator"):
        p.add_evaluator(42)
    with pytest.raises(TypeError, match="not a Evaluator"):
        p.add_evaluator(int)
    with pytest.raises(TypeError, match="only allowed"):
        p.add_evaluator(Threshold(1), limit=2)
    with pytest.raises(TypeError, match="not a RunEvaluator"):
        p.add_run_evaluator(lambda s, t: 1)
    with pytest.raises(TypeError, match="only allowed"):
        p.add_run_evaluator(MeanLatency(), x=1)
    with pytest.raises(TypeError, match="not a Reporter"):
        p.add_reporter(object())
    with pytest.raises(TypeError, match="only allowed"):
        p.add_reporter(MemoryReporter(), x=1)
    with pytest.raises(TypeError, match="not a RunEvaluator"):
        Pipeline(SyncAdd(), run_evaluators=[object()])
