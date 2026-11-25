Evaluation and metrics
======================

Evaluation is built into the :class:`~ragrock.pipeline.Pipeline`, and it is
**off by default**. When you switch it on, the same stages, unchanged, also
produce:

* **per-stage stats** for every item: duration, status, and any numbers the
  stage records;
* **evaluator scores** for every item, computed after the last stage;
* one **run summary** with aggregates, handed to *reporters* that you choose.

Nothing in your stage code depends on whether evaluation is on. That lets a
production run collect cheap stats while a CI or notebook run of the *same*
pipeline also scores retrieval or answer quality.

.. mermaid::

   flowchart LR
       SRC[/"source<br/>(items or Labeled)"/] --> F["feeder<br/>wraps item + Trace"]
       F --> S1["stage A"] --> S2["stage B"] --> S3["stage C"]
       S3 --> EV["EvaluationStage<br/>(only if evaluate=True)"]
       EV --> OUT[/"run() yields items"/]
       EV -. "trace" .-> SES["EvalSession<br/>aggregate + reporters"]
       SES --> R1["LogReporter"] & R2["JsonlReporter"] & R3["your Reporter<br/>(dashboard, CSV, webhook)"]
       SES --> SUM[("pipeline.last_summary")]

The pieces
----------

.. list-table::
   :header-rows: 1
   :widths: 28 72

   * - Piece
     - Role
   * - :class:`~ragrock.metrics.Trace`
     - Everything known about **one item**: ``item_id``, ``labels`` (ground
       truth), one :class:`~ragrock.metrics.StageRecord` per stage, and the
       evaluator scores. The pipeline carries it next to the item. Stages
       never see it.
   * - :func:`~ragrock.metrics.record` / :func:`~ragrock.metrics.capture`
     - Called inside ``process()``. ``record`` stores small numbers or strings
       (always kept when tracing). ``capture`` stores heavier data such as
       retrieved ids, contexts or answers, kept only with ``mode="full"``. Both
       are no-ops when evaluation is off.
   * - :meth:`Stage.metrics() <ragrock.stage.Stage.metrics>`
     - Optional hook ``metrics(item, out) -> dict`` that runs in the main
       process after ``process()``. The built-in stages use it: Load reports
       ``bytes``, Detect ``file_type``, Extract ``pages`` / ``chars`` /
       ``words`` / ``confidence`` / ``warnings``, and Clean reports how much
       text it removed.
   * - :class:`~ragrock.evaluation.Evaluator`
     - Scores **one item** after the last stage, using ``(item, trace)``. Sync
       or async.
   * - :class:`~ragrock.evaluation.RunEvaluator`
     - Scores **the whole run** once, from the summary (and optionally every
       trace).
   * - :class:`~ragrock.evaluation.Reporter`
     - Decides what happens with traces and the summary. This is your hook for
       printing, dashboards, files, MLflow, webhooks and so on.
   * - :class:`~ragrock.evaluation.EvalOptions`
     - Decides **whether** and **how much**: mode, evaluate, sampling, tags.

Every piece can be passed to the ``Pipeline`` constructor (``evaluators=``,
``run_evaluators=``, ``reporters=``, ``evaluation=``) or added later, the same
way as :meth:`~ragrock.pipeline.Pipeline.add_stage`. Each ``add_*`` method
takes an instance, or a class plus its constructor arguments, and returns the
pipeline so calls chain:

.. code-block:: python

   pipe = Pipeline(threads=10, processes=10)
   pipe.add_stage(LoadStage).add_stage(DetectStage)
   pipe.add_evaluator(RecallAtK, k=5)                 # class + kwargs
   pipe.add_evaluator(exact_match, requires={"retrieve": ["ids"]})  # plain function
   pipe.add_run_evaluator(QualityGate(min_recall=0.8))
   pipe.add_reporter(JsonlReporter, directory="runs")  # LogReporter stays
   pipe.set_evaluation(evaluate=True, sample=0.1)     # or True / "stats" / EvalOptions
   if ci:
       pipe.add_evaluator(StrictChecker)

``add_reporter`` keeps the default :class:`~ragrock.evaluation.LogReporter`;
build the pipeline with ``reporters=[]`` to start without it.

Why the trace is not on the job
-------------------------------

You could store stats in a field on
:class:`~ragrock.stage.ExtractionJob`. It would break in three cases:

1. **Items are not always jobs.** A stage can return a dict, a list of
   chunks, or a tuple, so a field on the job would be lost after that stage.
2. **Parallel stages run in other processes.** The item is pickled to a
   worker and back, and changes made to the stage object in the child never
   reach the parent.
3. **Concurrent runs share stage objects.** Counters on the stage would mix
   up two runs.

Instead the pipeline wraps every item in a private envelope
``(payload, trace)``. Stages receive ``payload`` exactly as before, and the
pipeline adds a :class:`~ragrock.metrics.StageRecord` to ``trace`` after each
stage. Items that already failed get a ``skipped`` record in each later
stage, so the counts in the summary add up.

How ``record()`` reaches the right item
---------------------------------------

``record()`` writes to a per-item recorder held in a
:class:`~contextvars.ContextVar`. ``Stage.handle`` creates the recorder
before it calls ``_execute`` and turns it into the ``StageRecord`` afterwards.
Each stage type gets the recorder to the code that calls ``record()`` in its
own way:

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Stage type
     - How the recorder gets there
   * - ``AsyncStage``
     - Each worker is its own asyncio task, so the context variable is already
       local to the item being processed.
   * - ``SyncStage``
     - ``process`` runs through ``contextvars.copy_context().run`` in the
       thread pool, so the thread sees the same recorder.
       ``AsyncExtractStage`` does the same for sync extractors.
   * - ``ParallelStage``
     - The child process gets a fresh recorder and returns
       ``(result, metrics, capture)``. The parent merges them, so values
       recorded in another process are not lost.

When evaluation is off, no recorder exists, ``record()`` returns
immediately, and ``ParallelStage`` calls ``process`` directly as before.

The evaluation stage
--------------------

With ``evaluate=True`` and at least one evaluator, the pipeline adds an
:class:`~ragrock.evaluation.EvaluationStage` as the last stage **of that
run**. The ``pipeline.stages`` list itself is not changed. The evaluation
stage:

* is an ``AsyncStage`` with ``EvalOptions.workers`` workers, so several items
  are evaluated at the same time, and all evaluators of one item run
  concurrently;
* awaits async evaluators (LLM judges, ragas) and runs sync evaluators in the
  thread pool;
* skips items that failed earlier, unless an evaluator sets
  ``on_failed = True``;
* skips an item, and records the reason, when a key listed in
  ``Evaluator.requires`` is missing. Naming an unknown stage in ``requires``
  raises ``ValueError`` before the run starts;
* never fails an item. Evaluator exceptions go to ``trace.eval_errors`` and
  the log;
* samples deterministically by ``item_id`` (``sample=0.1`` always picks the
  same 10%).

Because evaluation is an ordinary stage, it streams like the others: item 1
is being scored while item 20 is still being extracted.

Summary and reporters
---------------------

An :class:`~ragrock.evaluation.EvalSession` follows the run. For each item
that leaves the pipeline it:

1. adds the trace to an aggregator (streaming: counts, latency percentiles,
   mean/min/max per metric, value counts for strings, and the same for every
   evaluator score); traces are not kept in memory unless a run evaluator
   asks for them with ``needs_traces = True``;
2. queues the trace for the reporters' ``on_trace`` hooks. One background
   task calls the hooks in order, and sync hooks run in the thread pool, so a
   slow reporter adds backpressure instead of blocking the stages.

At the end of a normal run it runs the run evaluators, calls every reporter's
``on_summary`` and stores the :class:`~ragrock.evaluation.RunSummary` in
``pipeline.last_summary``. ``close()`` is called on every reporter in all
cases, including a crash or an early ``break``. In those cases there is no
summary and ``last_summary`` stays ``None``.

.. mermaid::

   sequenceDiagram
       participant P as Pipeline.run
       participant S as EvalSession
       participant R as Reporter(s)
       P->>S: start()
       S->>R: on_start(info)
       loop every item leaving the pipeline
           P->>S: add(trace)
           S-->>R: on_trace(trace)  (background task)
       end
       P->>S: finish()
       S->>S: run evaluators
       S->>R: on_summary(summary)
       P->>S: close()
       S->>R: close()

When it runs: options and precedence
------------------------------------

An environment variable alone is a blunt switch: it is global and invisible
in code, and it cannot express "stats in production, full evaluation in CI".
ragrock resolves the options for each run, in this order:

1. the ``evaluation=`` argument of ``run()`` / ``collect()`` / ``run_sync()``
   / ``collect_sync()``;
2. the ``evaluation=`` argument of ``Pipeline(...)``;
3. ``RAGROCK_EVAL`` (``off`` / ``stats`` / ``full`` / ``1``) and
   ``RAGROCK_EVAL_SAMPLE``;
4. off.

``True``, ``False``, ``"stats"`` and ``"full"`` are accepted as shorthands.

.. list-table::
   :header-rows: 1
   :widths: 18 82

   * - Mode
     - Cost and use
   * - ``off``
     - No traces, no overhead. The default.
   * - ``stats``
     - Per-stage durations and ``record()`` values. Cheap enough to leave on
       in production.
   * - ``full``
     - Also keeps ``capture()`` data. Needed by evaluators that read contexts
       or answers, and for replay. ``evaluate=True`` implies ``full`` unless
       you set a mode explicitly.

Evaluate later: replay
----------------------

Collecting data and evaluating it are separate steps. A ``mode="full"`` run
with a :class:`~ragrock.evaluation.JsonlReporter` stores everything evaluators
need, so you can score it later with :func:`~ragrock.evaluation.replay`,
without fetching, OCR or LLM extraction again:

.. code-block:: python

   from ragrock.evaluation import replay

   summary = replay("runs/20261115T101500-ab12cd.jsonl", evaluators=[RecallAtK(), RagasEvaluator(...)])

The same from a terminal, with an exit code you can use in CI
(see :doc:`/reference/cli`):

.. code-block:: bash

   ragrock show runs/20261115T101500-ab12cd.jsonl
   ragrock eval runs/20261115T101500-ab12cd.jsonl -e mypkg.evals:RecallAtK \
       --min-score RecallAtK.recall=0.8 -o runs/

During replay evaluators receive ``item=None`` and work from the trace alone.
That is why evaluators that need an answer or contexts should read them from
``capture()`` data. The new summary keeps the original stages and fingerprint
and gets the tag ``replay_of``, so you can compare it with the original run.

Comparing runs
--------------

:class:`~ragrock.evaluation.RunInfo` carries a ``fingerprint`` (a hash of
stage names, kinds and worker counts) and your ``tags``
(``EvalOptions(tags={"model": "...", "chunk_size": 512})``). Two runs with the
same fingerprint have the same pipeline shape, and the tags tell you what
changed between them.
