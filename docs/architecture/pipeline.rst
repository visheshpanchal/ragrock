Pipeline
========

A :class:`~ragrock.pipeline.Pipeline` runs a list of stages **at the same
time**. Items stream through: the first document can be indexed while the
tenth is still downloading. There is no batch step that waits for every item
to finish one stage before the next stage starts.

.. code-block:: python

   from ragrock.pipeline import Pipeline

   pipe = Pipeline(stage_a, stage_b, stage_c, queue_size=100, threads=16, processes=None)

   async for out in pipe.run(items):     # from async code
       ...
   for out in pipe.run_sync(items):      # from plain scripts, Jupyter, Flask
       ...

Stages can also be added one at a time with
:meth:`~ragrock.pipeline.Pipeline.add_stage`, which makes conditional
pipelines simple. It accepts a stage instance, or a stage class plus its
constructor arguments, and returns the pipeline so calls can be chained:

.. code-block:: python

   pipe = Pipeline(threads=10, processes=10)
   pipe.add_stage(LoadStage()).add_stage(DetectStage)
   pipe.add_stage(ExtractStage, extractors=registry, workers=4)
   if clean:
       pipe.add_stage(CleanStage)

Queues and workers
------------------

With ``N`` stages the pipeline creates ``N + 1`` bounded
:class:`asyncio.Queue` objects. A feeder task copies the input iterable into the
first queue. Each stage reads from the queue on its left and writes to the
queue on its right. The caller reads from the last queue.

.. mermaid::

   flowchart LR
       IN[/"source iterable<br/>(sync or async)"/] --> F["feeder task"]
       F --> Q0[["queue 0"]]
       Q0 --> W1a["stage A<br/>worker 1"] & W1b["stage A<br/>worker 2"]
       W1a & W1b --> Q1[["queue 1"]]
       Q1 --> W2a["stage B<br/>worker 1"]
       W2a --> Q2[["queue 2"]]
       Q2 --> W3a["stage C<br/>worker 1"] & W3b["stage C<br/>worker 2"] & W3c["stage C<br/>worker 3"]
       W3a & W3b & W3c --> Q3[["queue 3"]]
       Q3 --> OUT[/"run() / run_sync()<br/>yields results"/]

A stage with ``workers=3`` gets three worker coroutines that pull from the
same input queue. That is the only concurrency knob a stage has; *how* each
worker runs ``process()`` (thread, event loop or process) depends on the
stage type, covered in :doc:`concurrency`.

Every queue holds at most ``queue_size`` items. When a slow stage falls
behind, its input queue fills up and the stages before it block on ``put()``.
This **backpressure** keeps memory bounded even when the input is an endless
generator.

Shutdown
--------

When the source is exhausted the feeder puts a private ``_STOP`` marker on
queue 0. A worker that receives ``_STOP`` puts it back on its input queue (so
its sibling workers see it too) and exits. When all workers of a stage have
exited, the stage runs :meth:`~ragrock.stage.Stage.teardown` and puts
``_STOP`` on its output queue. The marker travels to the end of the chain and
``run()`` returns.

.. mermaid::

   sequenceDiagram
       autonumber
       participant Feed as feeder
       participant A as stage A (2 workers)
       participant B as stage B (1 worker)
       participant Caller as run()
       Feed->>A: item 1, item 2, ...
       A->>B: result 1, result 2, ...
       B->>Caller: result 1, result 2, ...
       Feed->>A: _STOP
       Note over A: worker 1 re-queues _STOP<br/>so worker 2 also stops
       A->>A: teardown()
       A->>B: _STOP
       B->>B: teardown()
       B->>Caller: _STOP
       Note over Caller: log summary, shut down executors

Error routing
-------------

Errors are values, not exceptions. If ``process()`` raises, the stage's
:meth:`~ragrock.stage.Stage.handle` method catches it, counts it and emits
:meth:`~ragrock.stage.Stage.on_error` instead, which by default is a
:class:`~ragrock.stage.Failed` record. Every later stage passes a ``Failed``
through without calling ``process()``, so one bad file never stops the run.

.. mermaid::

   flowchart LR
       I["item"] --> H{"process()<br/>raises?"}
       H -- no --> R["result"] --> N["next stage<br/>process(result)"]
       H -- yes --> E["on_error(item, exc)"] --> FL["Failed(stage, item, error)"]
       FL --> P["next stages<br/>pass it through"] --> C["caller checks<br/>isinstance(out, Failed)"]

Failures that are *not* about one item, such as an exception from the source
iterable or from ``setup()`` / ``teardown()``, crash the run: they are
re-raised from ``run()`` / ``run_sync()`` and all tasks are cancelled.

Ordering
--------

With one worker per stage, outputs come out in input order. With
``workers > 1`` a fast item can overtake a slow one. If you need input order,
carry an index on the item and sort at the end;
:class:`~ragrock.stage.ExtractionJob` has an ``index`` field for exactly this,
and :meth:`~ragrock.extractor.DocumentExtractor.extract_many` uses it.

Executors
---------

``run()`` creates one :class:`~concurrent.futures.ThreadPoolExecutor` of
``threads`` workers, shared by every :class:`~ragrock.stage.SyncStage`. A
:class:`~concurrent.futures.ProcessPoolExecutor` of ``processes`` workers is
created only if at least one stage is a :class:`~ragrock.stage.ParallelStage`.
Both are shut down when the run ends, including when the caller breaks out of
the loop early.

.. note::

   ``threads`` is a shared ceiling. If you have two sync stages with
   ``workers=8`` each, give the pipeline ``threads=16`` or they will wait for
   each other's threads.

``run()`` versus ``run_sync()``
-------------------------------

``run()`` is an async generator and must be consumed inside a running event
loop. ``run_sync()`` starts a background thread that runs ``asyncio.run()``
and hands results back through a thread-safe queue, so it works from plain
scripts and also from places where a loop is already running (Jupyter, a
FastAPI handler). Breaking out of a ``run_sync()`` loop stops the background
pipeline and cleans up.

.. mermaid::

   flowchart LR
       subgraph main["caller thread"]
           LOOP["for out in pipe.run_sync(items)"]
       end
       subgraph bg["background thread: asyncio.run()"]
           RUN["async for out in pipe.run(items)"]
       end
       RUN -- "queue.Queue (bounded)" --> LOOP
       LOOP -. "stop event on break" .-> RUN

``collect()`` and ``collect_sync()`` are shortcuts that return a list.

Both calls run the stages the same way, so async, sync and parallel stages
can be mixed in either mode. See :ref:`one-pipeline-any-stage`.

Metrics
-------

Each stage counts ``processed``, ``errors`` and ``busy_time`` (seconds spent
inside ``handle()``, summed over all its workers). The counters reset at the start of every run.
:meth:`~ragrock.pipeline.Pipeline.report` returns them as a text table and
logs it at INFO. For example:

.. list-table::
   :header-rows: 1
   :widths: 28 22 12 10 10 18

   * - stage
     - type
     - workers
     - ok
     - err
     - busy s
   * - FetchStage
     - AsyncStage
     - 8
     - 8
     - 0
     - 6.41
   * - DetectStage
     - SyncStage
     - 1
     - 8
     - 0
     - 0.01
   * - ExtractStage
     - SyncStage
     - 4
     - 8
     - 0
     - 3.92
   * - IndexStage
     - AsyncStage
     - 4
     - 8
     - 0
     - 0.09

A stage whose ``busy s / workers`` is close to the total run time is the
bottleneck: its workers never rest. Give it more workers or move it to a
different stage type.

``report()`` shows totals per stage for the last run. For per-item numbers,
latency percentiles, values recorded by your stages and quality scores, run
with evaluation on and read ``pipe.last_summary``. See :doc:`evaluation`.
