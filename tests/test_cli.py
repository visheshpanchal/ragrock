import json
import os
import subprocess
import sys
import uuid

import pytest

from ragrock import cli
from ragrock.evaluation import (
    EvalOptions,
    Evaluator,
    JsonlReporter,
    Labeled,
    capture,
    record,
    summarize_run,
)
from ragrock.pipeline import Pipeline
from ragrock.stage import SyncStage

EVALS = """
from ragrock.evaluation import Evaluator, RunEvaluator, Reporter

class RecallAtK(Evaluator):
    requires = {"Retrieve": ["retrieved_ids"]}

    def evaluate(self, item, trace):
        got = set(trace.captured("Retrieve", "retrieved_ids"))
        want = set(trace.labels["relevant"])
        return {"recall": len(got & want) / len(want)}

def hit(item, trace):
    return {"hit": trace.captured("Retrieve", "retrieved_ids")[0] in trace.labels["relevant"]}

class NeedsArgs(Evaluator):
    def __init__(self, threshold):
        self.threshold = threshold

    def evaluate(self, item, trace):
        return 1

def make_needs():
    return [NeedsArgs(0.5), NeedsArgs(0.7)]

needs_instance = NeedsArgs(0.1)

class Count(RunEvaluator):
    def evaluate(self, summary, traces):
        return {"items": summary.items}

SEEN = []

class Collect(Reporter):
    def on_summary(self, summary):
        SEEN.append(summary.run_id)

def make_number():
    return 42

not_callable = 42

def two_args(a, b):
    return a
"""


class Retrieve(SyncStage):
    def process(self, q):
        ids = {"q1": ["a", "b"], "q2": ["c"], "q3": ["x"]}[q]
        record("k", len(ids))
        capture("retrieved_ids", ids)
        return q


@pytest.fixture
def run_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "evals.py").write_text(EVALS)
    labels = {"q1": ["a"], "q2": ["c", "d"], "q3": ["y"]}
    Pipeline(Retrieve(), reporters=[JsonlReporter(tmp_path / "runs")]).collect_sync(
        [Labeled(q, {"relevant": r}, id=q) for q, r in labels.items()],
        EvalOptions(mode="full", run_id="base", tags={"model": "m1"}),
    )
    return tmp_path / "runs" / "base.jsonl"


def run(*argv):
    return cli.main([str(a) for a in argv])


def test_show(run_file, capsys):
    assert run("show", run_file) == 0
    out = capsys.readouterr().out
    assert "run base" in out and "Retrieve.k: mean=1.333" in out

    assert run("show", run_file, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["info"]["tags"] == {"model": "m1"}
    assert data["items"] == 3


def test_eval_with_all_kinds_of_specs(run_file, tmp_path, capsys):
    code = run(
        "eval", run_file,
        "-e", "evals.py:RecallAtK",          # class, from a file path
        "-e", "evals.py:hit",                # fn(item, trace)
        "-e", "evals.py:make_needs",         # factory returning a list
        "-e", "evals.py:needs_instance",     # instance
        "-r", "evals.py:Count",
        "--reporter", "evals.py:Collect",
        "--tag", "model=m2", "--run-id", "rescored",
        "-o", tmp_path / "out",
        "--min-score", "RecallAtK.recall=0.4",
    )  # fmt: skip
    cap = capsys.readouterr()
    assert code == 0, cap.err
    assert "RecallAtK.recall: mean=0.5" in cap.out
    assert "hit.hit: mean=0.6667" in cap.out
    assert "NeedsArgs.NeedsArgs: mean=1" in cap.out
    assert "run Count: {'items': 3}" in cap.out
    assert "all 1 score gate(s) passed" in cap.err
    assert sys.modules["evals"].SEEN == ["rescored"]

    saved = tmp_path / "out" / "rescored.jsonl"
    assert f"saved {saved}" in cap.err
    s = summarize_run(saved)
    assert s.info.tags == {"model": "m2", "replay_of": "base"}
    assert s.score("RecallAtK", "recall") == 0.5
    assert s.run_scores == {"Count": {"items": 3}}


def test_eval_importable_module_and_jsonl_out(run_file, tmp_path, capsys):
    name = f"evals_{uuid.uuid4().hex[:8]}"  # fresh module name: import_module caches
    (tmp_path / f"{name}.py").write_text(EVALS)
    out = tmp_path / "x" / "new.jsonl"
    assert run("eval", run_file, "-e", f"{name}:RecallAtK", "-o", out, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["scores"]["RecallAtK"]["recall"]["mean"] == 0.5
    assert out.exists()


def test_gate_failures_exit_1(run_file, capsys):
    code = run(
        "eval", run_file, "-e", "evals.py:RecallAtK",
        "--min-score", "RecallAtK.recall=0.9", "--min-score", "nope.x=1",
    )  # fmt: skip
    err = capsys.readouterr().err
    assert code == 1
    assert "FAILED RecallAtK.recall: 0.5 < 0.9" in err
    assert "FAILED nope.x: no score (known: RecallAtK.recall)" in err


def test_sample_zero_evaluates_nothing(run_file, capsys):
    assert run("eval", run_file, "-e", "evals.py:hit", "--sample", "0") == 0
    assert "0 evaluated" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["-e", "evals.py:NeedsArgs"], "needs arguments"),
        (["-e", "nomodule_xyz:X"], "cannot import nomodule_xyz"),
        (["-e", "evals.py:Missing"], "has no attribute 'Missing'"),
        (["-e", "nofile.py:X"], "file nofile.py not found"),
        (["-e", "no-colon"], "expected 'module:attribute'"),
        (["-e", "evals.py:Count"], "is not a Evaluator subclass"),
        (["-e", "evals.py:make_number"], "got int, expected Evaluator"),
        (["-e", "evals.py:not_callable"], "got int, expected Evaluator"),
        (["-r", "evals.py:two_args"], "expected a RunEvaluator or a no-argument factory"),
        ([], "at least one --evaluator"),
        (["-e", "evals.py:hit", "--tag", "bad"], "expected key=value"),
        (["-e", "evals.py:hit", "--min-score", "recall=1"], "expected evaluator.metric=number"),
        (["-e", "evals.py:hit", "--min-score", "a.b=high"], "is not a number"),
        (["-e", "evals.py:hit", "--sample", "2"], "--sample"),
        (["-e", "evals.py:hit", "--workers", "0"], "--workers"),
    ],
)
def test_usage_errors_exit_2(run_file, capsys, argv, message):
    assert run("eval", run_file, *argv) == 2
    err = capsys.readouterr().err
    assert err.startswith("ragrock: error:") and message in err


def test_missing_and_broken_files(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert run("show", tmp_path / "nope.jsonl") == 2
    assert "no such file" in capsys.readouterr().err
    bad = tmp_path / "bad.jsonl"
    bad.write_text("{not json\n")
    assert run("show", bad) == 2
    assert "cannot read" in capsys.readouterr().err


def test_show_incomplete_run(tmp_path, capsys):
    path = tmp_path / "crashed.jsonl"
    trace = {"item_id": "a", "stages": {"S": {"stage": "S", "kind": "SyncStage"}}}
    path.write_text(json.dumps({"type": "trace", **trace}) + "\n")
    s = summarize_run(path)
    assert s.run_id == "crashed" and s.items == 1 and s.extra == {"incomplete": True}
    assert run("show", path) == 0
    assert 'extra: {"incomplete": true}' in capsys.readouterr().out


def test_import_attr_dotted_and_sys_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != str(tmp_path)])
    name = f"pkg_{uuid.uuid4().hex[:8]}"
    (tmp_path / f"{name}.py").write_text("class A:\n    class B:\n        x = 1\n")
    assert cli.import_attr(f"{name}:A.B").x == 1
    assert sys.path[0] == str(tmp_path)


def test_factory_and_uninspectable_callables(monkeypatch):
    class E(Evaluator):
        def evaluate(self, item, trace):
            return 1

    monkeypatch.setattr(cli, "import_attr", lambda spec: lambda: E())
    assert isinstance(cli.build("x:y", Evaluator)[0], E)
    # Some C callables have no signature; treat them as no-argument factories.
    assert cli._required_params(type.__call__) in (0, 1)
    assert cli._required_params(object()) == 0


def test_version_and_help(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--version"])
    assert e.value.code == 0 and "ragrock" in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        cli.main([])
    assert e.value.code == 2


def test_python_dash_m(run_file):
    src = str(cli.__file__).rsplit("/ragrock/", 1)[0]
    proc = subprocess.run(
        [sys.executable, "-m", "ragrock", "show", str(run_file)],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": src},
    )
    assert proc.returncode == 0, proc.stderr
    assert "run base" in proc.stdout
