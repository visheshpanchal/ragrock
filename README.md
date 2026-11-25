<h1 align="center">ragrock</h1>

<h3 align="center">
An end-to-end framework for building RAG systems: from document extraction to retrieval, generation and evaluation
</h3>

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/python-3.11%2B-blue">
  <img alt="Pydantic v2" src="https://img.shields.io/badge/pydantic-v2-e92063">
  <img alt="Tests" src="https://img.shields.io/badge/tests-pytest-0a9edc">
</p>

<p align="center">
| <a href="#installation"><b>Installation</b></a>
| <a href="#quickstart"><b>Quickstart</b></a>
| <a href="#development"><b>Development</b></a> |
</p>

---

ragrock is an end-to-end framework for building retrieval-augmented generation (RAG) systems. Document extraction (PDF, DOCX, HTML and XML to clean Markdown and text) is available today; chunking, retrieval, generation and evaluation metrics are on the way.

## Installation

ragrock needs Python 3.11 or newer. Install it from PyPI:

```bash
pip install ragrock              # core
pip install "ragrock[llm]"       # + OpenRouter vision client
```

To work on ragrock itself, install it from source:

```bash
git clone https://github.com/visheshpanchal/ragrock.git
cd ragrock
pip install -e ".[dev]"
```

To OCR scanned pages you also need the Tesseract binary:

```bash
brew install tesseract                       # macOS
sudo apt install tesseract-ocr               # Debian / Ubuntu
sudo apt install tesseract-ocr-hin           # extra language packs as needed
```

Without Tesseract, digital PDFs and the other formats still work. Scanned pages go to the LLM if one is configured. Otherwise they come back empty with a warning.

## Quickstart

```python
from ragrock import DocumentExtractor

extractor = DocumentExtractor()
doc = extractor.extract("report.pdf")

doc.markdown          # whole document as Markdown
doc.text              # plain text
doc.confidence        # 0-1, character-weighted over pages
doc.metadata.title    # title, author, dates, page_count, sha256, ...

for page in doc.pages:
    print(page.page_number, page.method, page.confidence)

for el in doc.elements:  # reading order, ready for chunking
    print(el.type, el.level, el.page_number, el.markdown[:60])
```

Paths, raw `bytes` and binary file objects are all accepted:

```python
with open("policy.docx", "rb") as fh:
    doc = extractor.extract(fh.read(), file_name="policy.docx", extra_metadata={"tenant": "acme"})

docs = extractor.extract_directory("./data", recursive=True, max_workers=4)
```

More examples are in [examples/](https://github.com/visheshpanchal/ragrock/tree/main/examples).

## Evaluation

Evaluation is off by default. When you turn it on, every stage reports its
own stats and evaluators score each item after the last stage. Stage code is
the same with evaluation on or off:

```python
from ragrock.evaluation import EvalOptions, Evaluator, Labeled, capture, record

class Retrieve(AsyncStage):
    async def process(self, q):
        hits = await index.search(q["text"], k=5)
        record("top_score", hits[0].score)                 # no-op when evaluation is off
        capture("retrieved_ids", [h.id for h in hits])     # kept only in mode="full"
        return hits

class RecallAtK(Evaluator):
    requires = {"Retrieve": ["retrieved_ids"]}
    def evaluate(self, item, trace):                       # may also be async (LLM judge, ragas)
        got, want = set(trace.captured("Retrieve", "retrieved_ids")), set(trace.labels["relevant"])
        return {"recall": len(got & want) / len(want)}

pipe = Pipeline(Embed(), Retrieve(), evaluators=[RecallAtK()], reporters=[MyDashboard()])
pipe.collect_sync(queries)                                          # off (or RAGROCK_EVAL=1)
pipe.collect_sync([Labeled(q, {"relevant": [...]}) for q in queries], EvalOptions(evaluate=True))
print(pipe.last_summary.table())
```

This works the same with sync, async and parallel stages. Reporters (log,
JSONL, or your own CSV, dashboard or webhook) receive the summary, and a
saved run can be re-scored later with `replay()` or from the terminal:

```bash
ragrock show runs/base.jsonl
ragrock eval runs/base.jsonl -e mypkg.evals:RecallAtK --min-score RecallAtK.recall=0.8   # exit 1 if below
```

See
`examples/evaluation_*.py` and the *Evaluating a pipeline* tutorial.

## Format notes

| Format | Notes |
|---|---|
| **PDF** | Headings come from font size and bold text. Ruled tables become Markdown tables. Repeated headers, footers and page numbers are removed. The outline goes to `metadata.extra["toc"]`. Encrypted files need `pdf_password`. |
| **DOCX** | Paragraphs and tables stay in body order. Title and Heading styles, list numbering (ordered or bulleted), bold, italic, quote and code styles are mapped. Merged cells are handled. Embedded images are counted but not OCR'd. |
| **HTML** | Boilerplate is removed. `<main>` or `<article>` content is preferred. Nested lists, tables (`colspan`, `<thead>`, captions), code blocks with their language and `<meta>` tags are handled. |
| **XML** | Parsed with `defusedxml`. Container elements become headings, and runs of repeated record-like elements become tables. XHTML is passed to the HTML extractor. |

## Known limitations

- Tables **without drawn borders** are not detected as tables in the native or OCR paths. Their cells come out as plain text. Use `llm` mode for table-heavy scans.
- An LLM's self-reported confidence is an estimate. Check it against `page.metadata["agreement_with_previous"]`.
- DOCX embedded images are not OCR'd.

## Development

```bash
pip install -e ".[dev]"     # pytest, pytest-cov, coverage
pytest                      # runs the suite with coverage (term + htmlcov/ + coverage.xml)
pytest --no-cov -q          # faster, no coverage
open htmlcov/index.html     # browse line-by-line coverage
```

The test suite builds its PDFs, DOCX files and markup in memory, so there are no binary fixtures. OCR is faked by default. Tests marked `@pytest.mark.tesseract` run against the real Tesseract binary and are skipped when it isn't installed. The build fails if coverage drops below the `fail_under` value in `pyproject.toml`.
