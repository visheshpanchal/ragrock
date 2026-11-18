"""``ragrock`` command line: inspect and re-score saved runs.

Examples::

    ragrock show runs/20261115T101500-ab12cd.jsonl
    ragrock eval runs/20261115T101500-ab12cd.jsonl --evaluator mypkg.evals:RecallAtK
    ragrock eval run.jsonl -e evals.py:make_ragas --min-score ragas.faithfulness=0.8

Objects are given as ``module:attribute`` (``mypkg.evals:RecallAtK``) or
``path/to/file.py:attribute``. The attribute may be:

* a class: it is instantiated with no arguments;
* an instance (``Evaluator`` / ``RunEvaluator`` / ``Reporter``): used as is;
* a function with no required arguments: a *factory*, called once; it may
  return one object or a list (use this when an evaluator needs an LLM client);
* for ``--evaluator`` only, a function ``fn(item, trace)``: used as an evaluator.

The current directory is put on ``sys.path`` first, so local packages import.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import inspect
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import __version__
from .evaluation import (
    Evaluator,
    JsonlReporter,
    Reporter,
    RunEvaluator,
    RunSummary,
    replay,
    summarize_run,
)
from .evaluation.evaluator import FunctionEvaluator

EXIT_OK = 0
EXIT_GATE_FAILED = 1
EXIT_USAGE = 2


class CLIError(Exception):
    """A user error: printed without a traceback, exit code 2."""

def import_attr(spec: str) -> Any:
    """Import ``module:attr`` or ``file.py:attr`` (``attr`` may be dotted)."""
    module_name, sep, attr = spec.rpartition(":")
    if not sep or not module_name or not attr:
        raise CLIError(f"{spec!r}: expected 'module:attribute' or 'file.py:attribute'")
    if str(Path.cwd()) not in sys.path:
        sys.path.insert(0, str(Path.cwd()))
    try:
        if module_name.endswith(".py"):
            path = Path(module_name).resolve()
            if not path.is_file():
                raise CLIError(f"{spec!r}: file {module_name} not found")
            mod_spec = importlib.util.spec_from_file_location(path.stem, path)
            module = importlib.util.module_from_spec(mod_spec)
            sys.modules[path.stem] = module  # so pickling / dataclasses can find it
            mod_spec.loader.exec_module(module)
        else:
            module = importlib.import_module(module_name)
    except CLIError:
        raise
    except Exception as e:
        raise CLIError(f"{spec!r}: cannot import {module_name}: {e!r}") from e
    obj = module
    for part in attr.split("."):
        try:
            obj = getattr(obj, part)
        except AttributeError:
            raise CLIError(f"{spec!r}: {module_name} has no attribute {attr!r}") from None
    return obj


def _required_params(fn) -> int:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return 0
    return sum(
        p.default is p.empty and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
        for p in sig.parameters.values()
    )


def build(spec: str, kind: type, allow_function: bool = False) -> list:
    """Turn one ``--evaluator`` / ``--run-evaluator`` / ``--reporter`` spec into objects."""
    obj = import_attr(spec)
    if isinstance(obj, type):
        if not issubclass(obj, kind):
            raise CLIError(f"{spec!r}: {obj.__name__} is not a {kind.__name__} subclass")
        try:
            obj = obj()
        except TypeError as e:
            raise CLIError(
                f"{spec!r}: {obj.__name__}() needs arguments ({e}); "
                "point to an instance or a no-argument factory function instead"
            ) from e
    elif not isinstance(obj, kind) and callable(obj):
        if _required_params(obj) == 0:
            obj = obj()  # factory
        elif allow_function:
            return [FunctionEvaluator(obj)]
        else:
            raise CLIError(f"{spec!r}: expected a {kind.__name__} or a no-argument factory")
    objs = list(obj) if isinstance(obj, (list, tuple)) else [obj]
    for o in objs:
        if not isinstance(o, kind):
            raise CLIError(f"{spec!r}: got {type(o).__name__}, expected {kind.__name__}")
    return objs


def parse_tags(items: Sequence[str]) -> dict[str, str]:
    tags = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise CLIError(f"--tag {item!r}: expected key=value")
        tags[key] = value
    return tags


def parse_gates(items: Sequence[str]) -> list[tuple[str, str, float]]:
    """``evaluator.metric=0.8`` -> ``(evaluator, metric, 0.8)``."""
    gates = []
    for item in items:
        name, sep, value = item.rpartition("=")
        evaluator, dot, metric = name.rpartition(".")
        if not sep or not dot or not evaluator or not metric:
            raise CLIError(f"--min-score {item!r}: expected evaluator.metric=number")
        try:
            gates.append((evaluator, metric, float(value)))
        except ValueError:
            raise CLIError(f"--min-score {item!r}: {value!r} is not a number") from None
    return gates


def check_gates(summary: RunSummary, gates) -> list[str]:
    """Messages for every gate that failed (missing scores fail too)."""
    failures = []
    for evaluator, metric, minimum in gates:
        got = summary.score(evaluator, metric)
        if got is None:
            failures.append(f"{evaluator}.{metric}: no score (known: {_known_scores(summary)})")
        elif got < minimum:
            failures.append(f"{evaluator}.{metric}: {got:.4g} < {minimum:g}")
    return failures


def _known_scores(summary: RunSummary) -> str:
    names = [f"{e}.{m}" for e, ms in summary.scores.items() for m in ms]
    return ", ".join(names) or "none"


# ------------------------------------------------------------------ commands
def _output(summary: RunSummary, as_json: bool) -> None:
    if as_json:
        print(json.dumps(summary.to_dict(), indent=2, default=str))
    else:
        print(summary.table())
        if summary.extra:
            print(f"extra: {json.dumps(summary.extra, default=str)}")
    sys.stdout.flush()  # keep the summary above the stderr messages


def _file(path: str) -> Path:
    p = Path(path)
    if not p.is_file():
        raise CLIError(f"{path}: no such file")
    return p


def cmd_show(args: argparse.Namespace) -> int:
    summary = summarize_run(_file(args.path))
    _output(summary, args.json)
    return EXIT_OK


def cmd_eval(args: argparse.Namespace) -> int:
    path = _file(args.path)
    evaluators = [e for spec in args.evaluator for e in build(spec, Evaluator, True)]
    run_evaluators = [e for spec in args.run_evaluator for e in build(spec, RunEvaluator)]
    reporters = [r for spec in args.reporter for r in build(spec, Reporter)]
    if not evaluators and not run_evaluators:
        raise CLIError("give at least one --evaluator or --run-evaluator")
    saver = None
    if args.out:
        out = Path(args.out)
        saver = JsonlReporter(path=out) if out.suffix == ".jsonl" else JsonlReporter(out)
        reporters.append(saver)
    gates = parse_gates(args.min_score)
    if not 0.0 <= args.sample <= 1.0:
        raise CLIError("--sample must be between 0 and 1")
    if args.workers < 1:
        raise CLIError("--workers must be >= 1")
    summary = replay(
        path,
        evaluators,
        run_evaluators,
        reporters,
        sample=args.sample,
        workers=args.workers,
        run_id=args.run_id,
        tags=parse_tags(args.tag),
    )
    _output(summary, args.json)
    if saver is not None:
        print(f"saved {saver.path}", file=sys.stderr)
    failures = check_gates(summary, gates)
    for f in failures:
        print(f"FAILED {f}", file=sys.stderr)
    if gates and not failures:
        print(f"all {len(gates)} score gate(s) passed", file=sys.stderr)
    return EXIT_GATE_FAILED if failures else EXIT_OK


# ------------------------------------------------------------------ parser
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ragrock",
        description="Inspect and re-score runs saved by ragrock.evaluation.JsonlReporter.",
    )
    parser.add_argument("--version", action="version", version=f"ragrock {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")

    show = sub.add_parser("show", help="print the summary of a saved run")
    show.add_argument("path", help="run file (.jsonl)")
    show.add_argument("--json", action="store_true", help="print the summary as JSON")
    show.set_defaults(func=cmd_show)

    ev = sub.add_parser(
        "eval",
        help="run evaluators over a saved run (the pipeline is not re-run)",
        description=(
            "Re-score the traces of a saved run. Objects are 'module:attr' or "
            "'file.py:attr': a class (instantiated with no arguments), an instance, "
            "or a no-argument factory function. Exit code 1 if a --min-score gate fails."
        ),
    )
    ev.add_argument("path", help="run file (.jsonl) written with mode='full'")
    ev.add_argument(
        "-e",
        "--evaluator",
        action="append",
        default=[],
        metavar="SPEC",
        help="item evaluator, or fn(item, trace); repeatable",
    )
    ev.add_argument(
        "-r",
        "--run-evaluator",
        action="append",
        default=[],
        metavar="SPEC",
        help="run evaluator; repeatable",
    )
    ev.add_argument(
        "--reporter",
        action="append",
        default=[],
        metavar="SPEC",
        help="reporter for the new run (dashboard, webhook...); repeatable",
    )
    ev.add_argument(
        "-o", "--out", metavar="PATH", help="save the re-scored run: a .jsonl file or a directory"
    )
    ev.add_argument(
        "--min-score",
        action="append",
        default=[],
        metavar="EVALUATOR.METRIC=N",
        help="fail (exit 1) if the mean score is below N; repeatable",
    )
    ev.add_argument("--sample", type=float, default=1.0, help="fraction of items (default 1)")
    ev.add_argument("--workers", type=int, default=8, help="items scored at once (default 8)")
    ev.add_argument("--run-id", help="id of the new run")
    ev.add_argument(
        "--tag", action="append", default=[], metavar="KEY=VALUE", help="tag the new run"
    )
    ev.add_argument("--json", action="store_true", help="print the summary as JSON")
    ev.set_defaults(func=cmd_eval)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except CLIError as e:
        print(f"ragrock: error: {e}", file=sys.stderr)
        return EXIT_USAGE
    except (OSError, json.JSONDecodeError, KeyError) as e:
        print(f"ragrock: error: cannot read {args.path}: {e!r}", file=sys.stderr)
        return EXIT_USAGE


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
