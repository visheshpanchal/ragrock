"""Custom reporters: you decide what happens with the traces and the final summary.

A :class:`~ragrock.evaluation.Reporter` has four optional hooks:

    on_start(info)        run is starting (run_id, stages, tags, fingerprint)
    on_trace(trace)       one item finished (stats + evaluator scores)
    on_summary(summary)   run finished: the aggregated RunSummary
    close()               always called, even after a crash

Hooks may be sync or ``async``. They run in a background task so a slow
dashboard never blocks the stages. A reporter that raises is logged and
skipped; the run keeps going.

This example ships four reporters that you would adapt:

    CsvReporter        one CSV row per item (open it in a spreadsheet)
    HtmlDashboard      a static HTML page with the summary tables
    WebhookReporter    async push to an HTTP endpoint (simulated)
    BudgetReporter     adds its own numbers to ``summary.extra``

Run:
    python examples/evaluation_04_custom_reporters.py
"""

from __future__ import annotations

import asyncio
import csv
import html
import json
import tempfile
from pathlib import Path

from evaluation_corpus import EXTRACTION_LABELS, PAGES, html_page

from ragrock import DocumentExtractor
from ragrock.evaluation import EvalOptions, Labeled, Reporter, evaluator
from ragrock.pipeline import Pipeline
from ragrock.stage import ExtractionJob


class CsvReporter(Reporter):
    """One row per item: id, status, duration, every metric and score, flattened."""

    def __init__(self, path: Path):
        self.path = path
        self.rows: list[dict] = []

    def on_trace(self, trace):
        row = {"item_id": trace.item_id, "failed": trace.failed, "seconds": trace.duration}
        for stage, rec in trace.stages.items():
            row.update({f"{stage}.{k}": v for k, v in rec.metrics.items()})
        for ev, scores in trace.evaluations.items():
            row.update({f"{ev}.{k}": v for k, v in scores.items()})
        self.rows.append(row)

    def on_summary(self, summary):
        fields = sorted({k for r in self.rows for k in r}, key=lambda k: (k != "item_id", k))
        with self.path.open("w", newline="") as fh:
            w = csv.DictWriter(fh, fields)
            w.writeheader()
            w.writerows(self.rows)


class HtmlDashboard(Reporter):
    """Writes a self-contained HTML page. Replace with Streamlit, Grafana, etc."""

    def __init__(self, path: Path):
        self.path = path

    def on_summary(self, summary):
        stage_rows = "".join(
            f"<tr><td>{html.escape(s.name)}</td><td>{s.kind}</td><td>{s.ok}</td>"
            f"<td>{s.failed}</td><td>{s.mean_time * 1000:.2f}</td><td>{s.p95 * 1000:.2f}</td></tr>"
            for s in summary.stages.values()
        )
        score_rows = "".join(
            f"<tr><td>{html.escape(ev)}.{html.escape(m)}</td><td>{st.mean:.3f}</td></tr>"
            for ev, ms in summary.scores.items()
            for m, st in ms.items()
            if st.mean is not None
        )
        self.path.write_text(
            f"<!doctype html><meta charset=utf-8><title>Run {summary.run_id}</title>"
            f"<h1>Run {summary.run_id}</h1><p>{summary.items} items, "
            f"{summary.failed} failed, {summary.duration:.2f}s, tags {summary.info.tags}</p>"
            "<h2>Stages</h2><table border=1><tr><th>stage</th><th>type</th><th>ok</th>"
            f"<th>err</th><th>mean ms</th><th>p95 ms</th></tr>{stage_rows}</table>"
            f"<h2>Scores</h2><table border=1>{score_rows}</table>"
        )


class WebhookReporter(Reporter):
    """Async push of the summary. Swap the sleep for ``httpx.AsyncClient.post``."""

    def __init__(self, url: str):
        self.url = url
        self.sent: list[dict] = []

    async def on_summary(self, summary):
        payload = summary.to_dict()  # JSON-ready
        await asyncio.sleep(0.01)  # await client.post(self.url, json=payload)
        self.sent.append(payload)
        print(f"  pushed {len(json.dumps(payload, default=str))} bytes to {self.url}")


class BudgetReporter(Reporter):
    """Adds custom numbers to the summary. Reporters run in order, so later
    reporters (and ``pipe.last_summary``) see ``summary.extra``."""

    def __init__(self, max_ms_per_doc: float):
        self.max_ms = max_ms_per_doc

    def on_summary(self, summary):
        ms = 1000 * sum(s.total_time for s in summary.stages.values()) / max(1, summary.items)
        summary.extra["ms_per_doc"] = round(ms, 2)
        summary.extra["within_budget"] = ms <= self.max_ms


@evaluator(requires={"ExtractStage": ["words"]})
def enough_words(item, trace):
    return {"ok": trace.metric("ExtractStage", "words") >= 20}


def main() -> None:
    ex = DocumentExtractor()
    out = Path(tempfile.mkdtemp(prefix="ragrock-eval-"))
    webhook = WebhookReporter("https://dashboard.example/api/runs")
    pipe = Pipeline(
        *ex.stages(max_workers=4),  # Load -> Detect -> Extract (-> Clean)
        evaluators=[enough_words],
        reporters=[
            BudgetReporter(max_ms_per_doc=50),  # first, so the others see summary.extra
            CsvReporter(out / "items.csv"),
            HtmlDashboard(out / "dashboard.html"),
            webhook,
        ],
    )
    jobs = (
        Labeled(ExtractionJob(html_page(d), i, file_name=f"{d}.html"), EXTRACTION_LABELS[d], id=d)
        for i, d in enumerate(PAGES)
    )
    pipe.collect_sync(jobs, EvalOptions(evaluate=True, tags={"env": "local"}))

    s = pipe.last_summary  # the summary is also returned here, for your own code
    print(f"  extra: {s.extra}")
    print(f"  enough_words: {s.score('enough_words', 'ok'):.2f}")
    print(f"  webhook payload keys: {sorted(webhook.sent[0])}")
    print(f"  files: {out / 'items.csv'}\n         {out / 'dashboard.html'}")


if __name__ == "__main__":
    main()
