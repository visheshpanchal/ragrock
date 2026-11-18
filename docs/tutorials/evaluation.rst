9. Evaluating a pipeline
========================

This tutorial adds stats and quality scores to a pipeline without changing
how it runs. You will:

* record metrics in sync, async and parallel stages;
* write evaluators for extraction and retrieval, and plug in ragas;
* switch evaluation on per run, from code or the environment;
* send the summary wherever you want: log, CSV, HTML dashboard, webhook;
* re-score a saved run without running the pipeline again.

Every snippet comes from the ``examples/evaluation_*.py`` scripts. They use a
small in-memory HTML corpus (``examples/evaluation_corpus.py``) with ground
truth, so they run offline and give the same numbers every time.

.. code-block:: bash

   python examples/evaluation_01_sync_pipeline.py       # sync stages, extraction quality
   python examples/evaluation_02_async_retrieval.py     # async stages, recall@k / MRR / judge
   python examples/evaluation_03_parallel_replay.py     # parallel stages, JSONL + replay
   python examples/evaluation_04_custom_reporters.py    # CSV, HTML, webhook, custom summary
   python examples/evaluation_05_ragas.py               # ragas metrics (pip install ragas)

See :doc:`/architecture/evaluation` for how it works inside.

Step 1: record metrics in a stage
---------------------------------

Call :func:`~ragrock.metrics.record` for small values and
:func:`~ragrock.metrics.capture` for heavier data that evaluators will read:

.. literalinclude:: ../../examples/evaluation_01_sync_pipeline.py
   :pyobject: ChunkStage

* Both calls do nothing when evaluation is off, so leave them in.
* ``record`` values are aggregated in the summary: numbers get mean, min and
  max, bools become rates, and strings are counted.
* ``capture`` values are kept only with ``mode="full"``, which keeps the
  cheaper ``stats`` mode light.
* The built-in stages already report ``bytes``, ``file_type``, ``pages``,
  ``chars``, ``words``, ``confidence``, ``warnings`` and how much text
  cleaning removed.

To report numbers without touching ``process()``, override
:meth:`Stage.metrics() <ragrock.stage.Stage.metrics>`. It receives the input
and output and always runs in the main process:

.. code-block:: python

   class EmbedStage(AsyncStage):
       async def process(self, chunks):
           return await self.client.embed(chunks)

       def metrics(self, chunks, vectors):
           return {"chunks": len(chunks), "dims": len(vectors[0]) if vectors else 0}

In a :class:`~ragrock.stage.ParallelStage`, ``record()`` runs in a worker
process. Its values travel back with the result, so you write the same code
for all three stage types:

.. literalinclude:: ../../examples/evaluation_03_parallel_replay.py
   :pyobject: KeywordStage

Step 2: write an evaluator
--------------------------

An :class:`~ragrock.evaluation.Evaluator` runs once per item, after the last
stage. It gets the final item and its :class:`~ragrock.metrics.Trace`, which
holds every stage's metrics and captures plus the ground truth:

.. literalinclude:: ../../examples/evaluation_01_sync_pipeline.py
   :pyobject: ExtractionQuality

* ``requires`` lists the stage keys the evaluator reads. A typo in a stage
  name raises when the run starts. An item that is missing a key is skipped
  and counted, so one bad item doesn't crash the run.
* Return a dict of scores, a single number, or ``None`` to skip the item.
* Ground truth arrives through :class:`~ragrock.metrics.Labeled`. The stages
  still receive the plain job:

.. literalinclude:: ../../examples/evaluation_01_sync_pipeline.py
   :pyobject: jobs

For small checks, a decorated function works too:

.. literalinclude:: ../../examples/evaluation_04_custom_reporters.py
   :pyobject: enough_words

Step 3: switch it on
--------------------

.. literalinclude:: ../../examples/evaluation_01_sync_pipeline.py
   :pyobject: main

The same ``pipe`` runs three ways:

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Call
     - Result
   * - ``collect_sync(jobs)``
     - Off, unless ``RAGROCK_EVAL`` is set. No overhead.
   * - ``collect_sync(jobs, evaluation="stats")``
     - Per-stage numbers in ``pipe.last_summary``.
   * - ``collect_sync(jobs, EvalOptions(evaluate=True))``
     - Stats, captures and evaluator scores.

``with_trace=True`` yields ``(item, trace)`` pairs, so you can inspect each
item's scores as it arrives. To set a default for every run, pass
``Pipeline(..., evaluation=...)``. Leave both out and set
``RAGROCK_EVAL=1`` to evaluate in CI without changing any code.
``RAGROCK_EVAL_SAMPLE=0.1`` evaluates only 10% of items (the same items on
every run).

Step 4: retrieval metrics with async stages
-------------------------------------------

In example 2 the items are queries. The retriever captures what it returned:

.. literalinclude:: ../../examples/evaluation_02_async_retrieval.py
   :pyobject: RetrieveStage

The evaluators compare that output with the labels:

.. literalinclude:: ../../examples/evaluation_02_async_retrieval.py
   :pyobject: RecallAtK

.. literalinclude:: ../../examples/evaluation_02_async_retrieval.py
   :pyobject: FaithfulnessJudge

The async judge is where an LLM call goes. Evaluators of one item run
concurrently, and ``EvalOptions(workers=8)`` evaluates up to eight items at
the same time.

A :class:`~ragrock.evaluation.RunEvaluator` scores the whole run, for
example as a quality gate in CI:

.. literalinclude:: ../../examples/evaluation_02_async_retrieval.py
   :pyobject: QualityGate

Step 5: third-party metrics (ragas)
-----------------------------------

ragas is not a ragrock dependency. You write a short adapter that maps a
trace to ragas fields and passes each metric only the arguments its
``ascore()`` accepts:

.. literalinclude:: ../../examples/evaluation_05_ragas.py
   :pyobject: RagasEvaluator

.. literalinclude:: ../../examples/evaluation_05_ragas.py
   :pyobject: rag_fields

Any ragas metric fits in this adapter, and other libraries (DeepEval,
TruLens, your own judge) work the same way. Use non-LLM metrics as they are.
LLM metrics such as ``Faithfulness`` need an LLM from
``ragas.llms.llm_factory``.

Step 6: your own summary
------------------------

The summary goes to **reporters**. With ``reporters=None`` the pipeline uses
:class:`~ragrock.evaluation.LogReporter`, which logs the table through
ragrock's logger. Logging is opt-in (see :doc:`/reference/logging`), so call
``setup_logging()`` to see it. Whatever the reporters do, the summary is also
stored in ``pipe.last_summary``.

Subclass :class:`~ragrock.evaluation.Reporter` and override any hook. Each hook
can be sync or ``async``:

.. literalinclude:: ../../examples/evaluation_04_custom_reporters.py
   :pyobject: HtmlDashboard

.. literalinclude:: ../../examples/evaluation_04_custom_reporters.py
   :pyobject: WebhookReporter

Reporters run in the order you list them, and each one can add data to
``summary.extra`` for the reporters after it:

.. literalinclude:: ../../examples/evaluation_04_custom_reporters.py
   :pyobject: BudgetReporter

* A reporter that raises is logged and skipped. It never breaks the run.
* ``close()`` is always called, even after a crash or an early ``break``.
* ``summary.to_dict()`` is ready for JSON.
* Built-in reporters: ``LogReporter``, ``MemoryReporter`` (for tests and
  notebooks) and ``JsonlReporter`` (for files and replay).

Step 7: save now, evaluate later
--------------------------------

Run with ``mode="full"`` and a :class:`~ragrock.evaluation.JsonlReporter`:

.. literalinclude:: ../../examples/evaluation_03_parallel_replay.py
   :pyobject: run_pipeline

Then score the saved traces with evaluators that did not exist when the
pipeline ran:

.. literalinclude:: ../../examples/evaluation_03_parallel_replay.py
   :pyobject: main

The pipeline does not run again: no fetching, no OCR, no LLM extraction.
During replay evaluators get ``item=None``, so they read everything from the
trace (``capture()`` data and labels).

The same from a terminal, without writing a script. Put the evaluators in a
module (here ``evals.py`` in the current directory):

.. code-block:: bash

   ragrock show runs/baseline.jsonl                 # what was recorded
   ragrock eval runs/baseline.jsonl \
       -e evals:RecallAtK -e evals:make_ragas \
       --min-score RecallAtK.recall=0.8 \
       --tag judge=ragas -o runs/

If a gate fails, ``ragrock eval`` exits with code 1, so a CI job can fail on
a quality drop. An evaluator that needs arguments, such as an LLM client,
can't be built from the command line by itself, so point ``-e`` at a
no-argument factory function that returns it. All options are in
:doc:`/reference/cli`.

Checklist
---------

* Give stages unique names when evaluation is on. Traces are keyed by stage
  name, and duplicate names raise ``ValueError``.
* Use ``record()`` for numbers you want averaged and ``capture()`` for data
  evaluators need.
* Keep captured values JSON-serialisable if you use ``JsonlReporter``.
* Add ``tags`` (model, chunk size, retriever) so you can tell runs apart.
