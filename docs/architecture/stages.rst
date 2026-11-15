How a stage works
=================

A stage is one step of a pipeline. You write the work in ``process()``; the
base class handles timing, error capture and the hooks around it.

The stage contract
------------------

.. code-block:: python

   from ragrock.stage import SyncStage

   class WordCount(SyncStage):
       def __init__(self, min_words: int = 0, **kwargs):
           super().__init__(**kwargs)          # name=..., workers=...
           self.min_words = min_words

       def process(self, job):
           n = job.document.word_count
           if n < self.min_words:
               raise ValueError(f"only {n} words")
           return job

Every stage accepts two keyword arguments through ``super().__init__()``:

``name``
   Label used in logs, :class:`~ragrock.stage.Failed` records and the report.
   Defaults to the class name.
``workers``
   How many items the stage handles at once. Defaults to ``1``
   (``os.cpu_count()`` for :class:`~ragrock.stage.ParallelStage`). Must be
   ``>= 1``.

Lifecycle
---------

.. mermaid::

   stateDiagram-v2
       [*] --> Created: Stage(name, workers)
       Created --> Ready: run() starts, reset_metrics() and setup()
       Ready --> Working: item arrives
       Working --> Ready: handle() returns result or Failed
       Ready --> Draining: _STOP received
       Draining --> Closed: all workers done, teardown()
       Closed --> [*]

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Hook
     - When it runs
   * - ``__init__``
     - Once, in your code. Store configuration only; do not open
       connections here if the stage is a ``ParallelStage`` (the instance is
       pickled).
   * - ``async setup()``
     - Once per run, on the event loop, before the first item. Open HTTP
       clients, database pools, load models.
   * - ``process(item)``
     - Once per item. Sync for ``SyncStage`` / ``ParallelStage``,
       ``async def`` for ``AsyncStage``. Return the item for the next stage.
   * - ``on_error(item, exc)``
     - When ``process()`` raises. Returns the value sent downstream; default
       is ``Failed(self.name, item, exc)``.
   * - ``async teardown()``
     - Once per run after the last item, **even if the run crashed**. Close
       what ``setup()`` opened.

What ``handle()`` does
----------------------

The pipeline never calls ``process()`` directly. It calls
:meth:`~ragrock.stage.Stage.handle`, which wraps it:

.. mermaid::

   flowchart TD
       A["handle(item, ctx)"] --> T0["start timer"]
       T0 --> X["await self._execute(item, ctx)"]
       X -->|"SyncStage"| TH["thread pool runs process(item)"]
       X -->|"AsyncStage"| EV["await process(item) on the loop"]
       X -->|"ParallelStage"| PR["process pool runs process(item)"]
       TH & EV & PR --> OK{"raised?"}
       OK -- no --> P["processed += 1"] --> RET["return result"]
       OK -- yes --> ER["errors += 1<br/>log WARNING"] --> OE["return on_error(item, exc)"]
       RET & OE --> BT["busy_time += elapsed"]

``_execute()`` is the only method the three stage types implement
differently. That one method is what makes a stage sync, async or parallel;
see :doc:`concurrency`.

Changing the error policy
-------------------------

Override :meth:`~ragrock.stage.Stage.on_error` to replace the default
``Failed`` record. Whatever you return goes downstream like a normal result,
so later stages **will** call ``process()`` on it.

.. code-block:: python

   class TolerantOCR(SyncStage):
       def process(self, job):
           ...

       def on_error(self, job, exc):
           job.extra_metadata = {**(job.extra_metadata or {}), "ocr_error": repr(exc)}
           return job   # keep going without OCR instead of failing the item

The extraction job
------------------

The built-in extraction stages pass one mutable
:class:`~ragrock.stage.ExtractionJob` dataclass along. Each stage fills in
some fields and hands the same object on.

.. mermaid::

   flowchart LR
       J0["ExtractionJob<br/>source, index<br/>file_type?, file_name?<br/>extra_metadata?"]
       J0 --> LS["LoadStage"]
       LS -->|"+ data (bytes)<br/>+ label<br/>+ file_name"| DS["DetectStage"]
       DS -->|"+ metadata<br/>(type, size, sha256)"| ES["ExtractStage"]
       ES -->|"+ document<br/>data cleared"| CS["CleanStage"]
       CS -->|"document cleaned<br/>in place"| YS["your stage"]

.. list-table::
   :header-rows: 1
   :widths: 22 30 48

   * - Stage
     - Reads
     - Writes
   * - :class:`~ragrock.stage.LoadStage`
     - ``source``, ``file_name``
     - ``data``, ``label``, ``file_name`` (via :func:`~ragrock.stage.read_source`)
   * - :class:`~ragrock.stage.DetectStage`
     - ``data``, ``file_name``, ``file_type``, ``extra_metadata``
     - ``metadata`` (:class:`~ragrock.models.DocumentMetadata`)
   * - :class:`~ragrock.stage.ExtractStage`
     - ``data``, ``metadata``
     - ``document``; sets ``data = b""`` to free memory
   * - :class:`~ragrock.stage.CleanStage`
     - ``document``
     - ``document``

Because the fields are plain attributes, a custom stage can stand in for any
built-in one. A stage that downloads from S3 or a URL just needs to fill
``data`` and ``label`` (and ``file_name`` or ``file_type`` if the source has
no extension), and the rest of the chain works unchanged:

.. code-block:: python

   class BucketLoadStage(LoadStage):
       def __init__(self, bucket, **kwargs):
           super().__init__(**kwargs)
           self.bucket = bucket

       def process(self, job):
           if isinstance(job.source, str) and job.source.startswith("bucket://"):
               key = job.source.removeprefix("bucket://")
               job.data = self.bucket[key]
               job.label, job.file_name = job.source, key.rsplit("/", 1)[-1]
               return job
           return super().process(job)        # paths, bytes, file objects

The output of the last stage does not have to be a job. A stage can return
anything (a list of chunks, a path, a dict); the next stage receives exactly
that.

Running stages without a pipeline
---------------------------------

:meth:`~ragrock.extractor.DocumentExtractor.extract` processes a single file
by calling each stage's ``process()`` in a loop, with no pipeline, threads or
queues. In that mode ``setup()`` / ``teardown()`` are not called and
exceptions propagate to you directly instead of becoming
:class:`~ragrock.stage.Failed`.
