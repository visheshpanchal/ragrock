Sync, async and parallel stages
===============================

All stages share the same API (``process()``, ``workers``, hooks). They
differ in **where** ``process()`` runs. Each stage type implements
``_execute()`` differently, and that one method is the whole difference:

.. code-block:: python

   class SyncStage(Stage):
       async def _execute(self, item, ctx):
           return await ctx.loop.run_in_executor(ctx.threads, self.process, item)

   class AsyncStage(Stage):
       async def _execute(self, item, ctx):
           return await self.process(item)

   class ParallelStage(Stage):
       async def _execute(self, item, ctx):
           return await ctx.loop.run_in_executor(ctx.processes, self.process, item)

The pipeline itself always runs on one asyncio event loop. Workers are
coroutines; when a sync or parallel worker hands an item to a pool, it
``await``\ s the result, which frees the loop to run every other stage in the
meantime.

.. mermaid::

   flowchart TB
       subgraph proc["Main process"]
           subgraph loop["Event loop thread"]
               Q[["queues"]]
               AW["AsyncStage workers<br/>await process(item)<br/>directly on the loop"]
               SW["SyncStage workers<br/>(coroutines)"]
               PW["ParallelStage workers<br/>(coroutines)"]
           end
           subgraph tp["ThreadPoolExecutor (threads=16)"]
               T1["thread"]
               T2["thread"]
               T3["thread"]
           end
       end
       subgraph pp["ProcessPoolExecutor (processes=CPU count)"]
           P1["worker process"]
           P2["worker process"]
       end
       SW -- "run_in_executor" --> T1 & T2 & T3
       PW -- "pickle stage + item" --> P1 & P2
       P1 & P2 -- "pickle result" --> PW

Choosing a stage type
---------------------

.. list-table::
   :header-rows: 1
   :widths: 16 22 30 32

   * - Type
     - ``process()`` runs in
     - Use for
     - Avoid
   * - :class:`~ragrock.stage.SyncStage`
     - a thread of the shared pool
     - blocking I/O (``requests``, file I/O, sync DB drivers) and C libraries
       that release the GIL (PyMuPDF, numpy, onnxruntime)
     - long pure-Python CPU loops (the GIL serialises them)
   * - :class:`~ragrock.stage.AsyncStage`
     - the event loop itself
     - ``async`` clients: ``httpx.AsyncClient``, ``aiohttp``, async LLM and
       vector-DB SDKs
     - **any** blocking call: it freezes every stage in the pipeline
   * - :class:`~ragrock.stage.ParallelStage`
     - a separate worker process
     - pure-Python CPU work: hashing, tokenising, regex-heavy cleaning,
       parsing large HTML / XML
     - unpicklable state (open files, sockets, most API clients), tiny
       items where pickling costs more than the work

.. mermaid::

   flowchart TD
       Q1{"Is the work<br/>an async API?"} -- yes --> A["AsyncStage"]
       Q1 -- no --> Q2{"Mostly waiting<br/>(network, disk)?"}
       Q2 -- yes --> S["SyncStage"]
       Q2 -- no --> Q3{"CPU-bound in<br/>pure Python?"}
       Q3 -- no --> S2["SyncStage<br/>(C library releases the GIL)"]
       Q3 -- yes --> Q4{"Stage and items<br/>picklable?"}
       Q4 -- yes --> P["ParallelStage"]
       Q4 -- no --> S3["SyncStage<br/>(or make them picklable)"]

.. _workers-threads-processes:

Workers, threads and processes
------------------------------

Three numbers control how much runs at once. They are set in two places:

.. code-block:: python

   Pipeline(
       ExtractStage(registry, workers=2),  # on the stage: "I want 2 at a time"
       ChunkStage(workers=3),              # on the stage: "I want 3 at a time"
       threads=2,                          # on the pipeline: threads for ALL SyncStages
       processes=2,                        # on the pipeline: processes for ALL ParallelStages
   )

.. list-table::
   :header-rows: 1
   :widths: 18 18 64

   * - Setting
     - Set on
     - Meaning
   * - ``workers``
     - each stage
     - How many items **this stage** tries to handle at once. It is a
       request, not a guarantee.
   * - ``threads``
     - the pipeline
     - Size of one :class:`~concurrent.futures.ThreadPoolExecutor` in the main
       process. A hard ceiling **shared by every** :class:`~ragrock.stage.SyncStage`.
       Default 16.
   * - ``processes``
     - the pipeline
     - Size of one :class:`~concurrent.futures.ProcessPoolExecutor`. A hard
       ceiling **shared by every** :class:`~ragrock.stage.ParallelStage`.
       Default: CPU count. Created only if the pipeline has a
       ``ParallelStage``; otherwise this value does nothing.

So the real concurrency of a stage is:

.. list-table::
   :header-rows: 1
   :widths: 20 30 50

   * - Stage type
     - Items running at once
     - Where they run
   * - ``AsyncStage``
     - ``workers``
     - Coroutines on the **one** event-loop thread. No pool, so ``threads``
       and ``processes`` do not limit it.
   * - ``SyncStage``
     - ``min(workers, threads)``
     - Threads of the shared thread pool, minus any threads other sync
       stages are using.
   * - ``ParallelStage``
     - ``min(workers, processes)``
     - Worker processes of the shared process pool, minus any other parallel
       stages are using. Each process handles **one item at a time**.

``threads`` and ``processes`` are two separate pools side by side. The worker
processes do **not** get their own thread pool, and raising ``threads`` never
speeds up a ``ParallelStage`` (nor ``processes`` a ``SyncStage``). If a
stage's ``workers`` is larger than its pool, the extra workers take an item
from the queue and wait for a free thread or process.

.. mermaid::

   flowchart LR
       subgraph main["Main process"]
           subgraph el["Event loop (1 thread)"]
               AS["AsyncStage<br/>workers=5<br/>5 coroutines"]
           end
           subgraph tp["Thread pool: threads=2"]
               T1["thread 1"]
               T2["thread 2"]
           end
       end
       subgraph pp["Process pool: processes=2"]
           P1["process 1<br/>one item at a time"]
           P2["process 2<br/>one item at a time"]
       end
       DS["DetectStage<br/>workers=1"] --> T1 & T2
       ES["ExtractStage<br/>workers=2"] --> T1 & T2
       CS["ChunkStage<br/>workers=2"] --> P1 & P2

Example: five PDFs with ``threads=2, processes=2``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Take ``pdf1`` … ``pdf5`` and a pipeline that uses all three stage types:

.. code-block:: python

   pipe = Pipeline(
       FetchStage(workers=5),              # AsyncStage    -> event loop
       DetectStage(registry),              # SyncStage     -> thread pool (fast)
       ExtractStage(registry, workers=2),  # SyncStage     -> thread pool
       ChunkStage(workers=2),              # ParallelStage -> process pool
       EmbedStage(workers=5),              # AsyncStage    -> event loop
       threads=2,
       processes=2,
   )
   pipe.collect_sync([pdf1, pdf2, pdf3, pdf4, pdf5])

To keep the numbers simple, assume each PDF takes 1 s to fetch, almost 0 s
to detect, 2 s to extract, 1 s to chunk and 1 s to embed:

.. mermaid::

   gantt
       title Five PDFs, threads=2, processes=2 (seconds)
       dateFormat X
       axisFormat %s
       section Event loop
       fetch pdf1-pdf5 (all at once) :0, 1
       embed pdf1, pdf2              :4, 5
       embed pdf3, pdf4              :6, 7
       embed pdf5                    :8, 9
       section Thread 1
       extract pdf1 :1, 3
       extract pdf3 :3, 5
       extract pdf5 :5, 7
       section Thread 2
       extract pdf2 :1, 3
       extract pdf4 :3, 5
       section Process 1
       chunk pdf1 :3, 4
       chunk pdf3 :5, 6
       chunk pdf5 :7, 8
       section Process 2
       chunk pdf2 :3, 4
       chunk pdf4 :5, 6

The run takes about 9 s; doing everything one item after another would take
5 × 5 s = 25 s. Stage by stage:

* **Fetch and Embed (AsyncStage).** All five downloads start at once on the
  single event-loop thread, even though there are only 2 threads in the pool:
  a coroutine waiting on the network holds no thread. Only ``workers`` limits
  it. Written as a ``SyncStage`` with ``workers=5``, only 2 downloads could run
  at once, because each would need one of the 2 threads.
* **Extract (SyncStage).** Two PDFs are extracted at a time, one per thread.
  ``pdf3`` waits in the queue until ``pdf1`` frees thread 1. With
  ``workers=5`` it would still be 2 at a time: ``min(5, 2) = 2``.
* **Detect (SyncStage).** It shares the **same 2 threads** with Extract.
  While both threads are extracting, detecting the next PDF waits for a
  thread. Detection is fast, so the delay is small here, but a slow sync stage
  can starve the others. A safe rule is ``threads >= sum of every sync
  stage's workers`` (here ``1 + 2 = 3``).
* **Chunk (ParallelStage).** ``pdf1`` runs in process 1 and ``pdf2`` in
  process 2 at the same moment. Each PDF is pickled to the process and the
  result pickled back. Each process handles one PDF at a time and uses none of
  the 2 threads.

Swapping in ``ParallelExtractStage``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: python

   ParallelExtractStage(registry, workers=2),  # now in the process pool too
   ChunkStage(workers=2),

Extraction now **shares the 2 processes with chunking**, and the 2 threads are
left to ``DetectStage``. With 2 processes doing the work of two stages, the
run gets slower; raise ``processes`` (for example to 4) when you do this.
Prefer ``ParallelExtractStage`` when extraction is pure-Python CPU work that
the GIL would serialise; keep ``ExtractStage`` when the work is I/O or done in
a C library that releases the GIL (PyMuPDF for text PDFs).

.. note::

   Code *inside* a stage may start its own threads, and that is separate from
   ``threads``. For example :class:`~ragrock.extractors.pdf.PDFExtractor`
   runs vision-LLM calls on its own small pool
   (:attr:`~ragrock.config.LLMConfig.max_workers`); under
   ``ParallelExtractStage`` each worker process creates that pool inside
   itself.

SyncStage example
-----------------

Blocking code in a ``SyncStage`` is fine: it runs in a thread.

.. code-block:: python

   import urllib.request
   from ragrock.stage import SyncStage

   class FetchStage(SyncStage):
       def __init__(self, timeout: float = 20, **kwargs):
           super().__init__(**kwargs)
           self.timeout = timeout

       def process(self, job):
           with urllib.request.urlopen(job.source, timeout=self.timeout) as resp:
               job.data = resp.read()
           job.label, job.file_type = job.source, "html"
           return job

   FetchStage(workers=4)   # four downloads at once, four threads

AsyncStage example
------------------

``process`` is ``async def``. Use ``setup()`` and ``teardown()`` to open and
close a shared client, so every item reuses one connection pool.

.. code-block:: python

   import httpx
   from ragrock.stage import AsyncStage

   class AsyncFetchStage(AsyncStage):
       async def setup(self):
           self.client = httpx.AsyncClient(timeout=30, follow_redirects=True)

       async def teardown(self):
           await self.client.aclose()

       async def process(self, job):
           resp = await self.client.get(job.source)
           resp.raise_for_status()
           job.data, job.label = resp.content, job.source
           return job

   AsyncFetchStage(workers=16)   # sixteen requests in flight, zero threads

.. warning::

   Never call blocking code (``time.sleep``, ``requests.get``, a sync DB
   driver, heavy CPU work) inside an ``AsyncStage``. It runs on the event loop
   that drives **every** stage, so the whole pipeline stops until it returns.
   If you must, use ``await asyncio.to_thread(fn, ...)``, or make it a
   ``SyncStage``.

ParallelStage example
---------------------

.. code-block:: python

   import zlib
   from ragrock.stage import ParallelStage

   class MinHashStage(ParallelStage):          # defined at module top level
       def __init__(self, num_perm: int = 128, **kwargs):
           super().__init__(**kwargs)
           self.num_perm = num_perm             # plain ints: picklable

       def process(self, job):
           words = job.document.text.lower().split()
           shingles = {" ".join(words[i:i + 5]).encode() for i in range(len(words) - 4)}
           sig = [min(zlib.crc32(s, seed) for s in shingles) for seed in range(self.num_perm)]
           return job.file_name, sig

   if __name__ == "__main__":                   # required: workers re-import this module
       ...

For every item the pipeline pickles **the stage instance and the item**,
sends them to a worker process, runs ``process()`` there and pickles the
result back. That has consequences:

* Define the class at module top level, not inside a function.
* Keep attributes picklable: no open files, sockets, locks or most SDK
  clients. Create them lazily inside ``process()`` if needed.
* Changes made to ``self`` inside ``process()`` happen in the child and are
  lost. Return everything you need. (The ``processed`` / ``errors`` /
  ``busy_time`` metrics are fine: they are updated in the parent.)
* Don't rely on ``hash()``: string hashing is salted per process. Use
  :mod:`zlib` or :mod:`hashlib`.
* Guard the entry point with ``if __name__ == "__main__":``; on macOS and
  Windows worker processes start by re-importing your main module.
* Return small results. Shipping a 50 MB ``bytes`` object back costs real
  time; :class:`~ragrock.stage.ParallelExtractStage` clears ``job.data``
  for this reason.

Threads versus processes, measured
----------------------------------

``examples/parallel_pipeline.py`` runs the same MinHash code as a
``SyncStage`` and as a ``ParallelStage``. On an 8-core machine the process
version is several times faster, because pure-Python bytecode cannot run in
two threads at once. Run it yourself:

.. code-block:: bash

   python examples/parallel_pipeline.py

The flip side: :class:`~ragrock.stage.ExtractStage` (threads) is usually the
better choice for PDFs, because PyMuPDF does its heavy work in C with the GIL
released, so threads already use every core and processes only add pickling
overhead.

.. _mixins:

The mixin pattern: one ``process()``, several stage types
---------------------------------------------------------

Often the same work should be available as a thread stage *and* a process
stage, so the caller can pick. ragrock does this with a **mixin**: a small
class that holds ``__init__`` and ``process()`` but does not inherit from
any stage. You combine it with a stage type to get a concrete stage.

This is exactly how the extract stages are built:

.. code-block:: python

   class _ExtractMixin:
       def __init__(self, extractors, **kwargs):
           super().__init__(**kwargs)        # continues to Stage.__init__
           self.extractors = extractors

       def process(self, job):
           doc = self.extractors[job.metadata.file_type].extract(job.data, job.metadata)
           job.document, job.data = doc, b""
           return job

   class ExtractStage(_ExtractMixin, SyncStage):
       """Run the extractor in a thread."""

   class ParallelExtractStage(_ExtractMixin, ParallelStage):
       """Run the extractor in a worker process."""

.. mermaid::

   classDiagram
       direction BT
       class Stage {
           <<abstract>>
           name
           workers
           process(item)*
           _execute(item, ctx)*
           handle(item, ctx)
           setup()
           teardown()
           on_error(item, exc)
       }
       class SyncStage {
           _execute() in thread pool
       }
       class ParallelStage {
           _execute() in process pool
           default_workers = CPU count
       }
       class _ExtractMixin {
           extractors
           __init__(extractors, kwargs)
           process(job)
       }
       class ExtractStage
       class ParallelExtractStage
       SyncStage --|> Stage
       ParallelStage --|> Stage
       ExtractStage --|> _ExtractMixin
       ExtractStage --|> SyncStage
       ParallelExtractStage --|> _ExtractMixin
       ParallelExtractStage --|> ParallelStage

Why it works
~~~~~~~~~~~~

Python looks up methods along the class's MRO (method resolution order).
For each class it searches left to right and uses the first match:

.. mermaid::

   flowchart LR
       subgraph es["ExtractStage MRO"]
           direction LR
           A1["ExtractStage"] --> B1["_ExtractMixin<br/>process(), __init__()"] --> C1["SyncStage<br/>_execute(): threads"] --> D1["Stage<br/>handle(), hooks"] --> E1["ABC"] --> F1["object"]
       end
       subgraph pes["ParallelExtractStage MRO"]
           direction LR
           A2["ParallelExtractStage"] --> B2["_ExtractMixin<br/>process(), __init__()"] --> C2["ParallelStage<br/>_execute(): processes"] --> D2["Stage<br/>handle(), hooks"] --> E2["ABC"] --> F2["object"]
       end

* ``process`` is found on ``_ExtractMixin`` first, so it fills in the
  abstract ``Stage.process``.
* ``_execute`` is not on the mixin, so it comes from ``SyncStage`` (thread
  pool) for ``ExtractStage`` and from ``ParallelStage`` (process pool) for
  ``ParallelExtractStage``.
* ``_ExtractMixin.__init__`` calls ``super().__init__(**kwargs)``. In the MRO
  the next class is the stage type, so ``name`` and ``workers`` reach
  ``Stage.__init__``.

Three rules make a mixin work:

1. **The mixin goes first** in the base list. ``class X(SyncStage, _Mixin)``
   would find the abstract ``Stage.process`` before the mixin's.
2. **The mixin calls** ``super().__init__(**kwargs)`` and forwards unknown
   keyword arguments, so ``name=`` and ``workers=`` still work.
3. **The mixin does not inherit from** ``Stage``. It only provides behaviour;
   the second base decides how it runs.

Writing your own mixin
~~~~~~~~~~~~~~~~~~~~~~

Here is a chunker that callers can run in threads or processes:

.. code-block:: python

   from ragrock.stage import ParallelStage, SyncStage

   class _ChunkMixin:
       """Split a document into overlapping word windows."""

       def __init__(self, size: int = 300, overlap: int = 50, **kwargs):
           super().__init__(**kwargs)
           self.size, self.overlap = size, overlap

       def process(self, job):
           words = job.document.text.split()
           step = self.size - self.overlap
           return [
               {"source": job.label, "n": i, "text": " ".join(words[s:s + self.size])}
               for i, s in enumerate(range(0, max(len(words) - self.overlap, 1), step))
           ]

   class ChunkStage(_ChunkMixin, SyncStage):
       """Chunk in a thread: fine for small documents."""

   class ParallelChunkStage(_ChunkMixin, ParallelStage):
       """Chunk in a worker process: for large corpora."""

   # The caller picks, nothing else changes:
   ChunkStage(size=200, workers=4)
   ParallelChunkStage(size=200)          # one worker per CPU

An async variant
~~~~~~~~~~~~~~~~

``AsyncStage`` declares ``process`` as ``async``, so a sync mixin can't
fill it directly. Wrap the mixin's method instead. Only do this when the work
is cheap; anything heavier belongs in a thread:

.. code-block:: python

   import asyncio
   from ragrock.stage import AsyncStage

   class AsyncChunkStage(_ChunkMixin, AsyncStage):
       async def process(self, job):
           # heavy? -> return await asyncio.to_thread(_ChunkMixin.process, self, job)
           return _ChunkMixin.process(self, job)

The same pattern appears in ``examples/parallel_pipeline.py``
(``_MinHash`` combined with ``SyncStage`` and ``ParallelStage`` to compare
them).

Putting the three together
--------------------------

A single pipeline can mix all three types. Each stage runs in the place that
suits its work, and they all overlap:

.. code-block:: python

   pipe = Pipeline(
       AsyncFetchStage(workers=16),                 # network: event loop
       DetectStage(extractor.registry),             # trivial: one thread
       ExtractStage(extractor.registry, workers=4), # PyMuPDF: threads
       ParallelChunkStage(size=300),                # pure Python CPU: processes
       AsyncEmbedStage(workers=8),                  # async API: event loop
       threads=8,
       processes=4,
   )

.. mermaid::

   gantt
       title Items overlapping across stage types (illustrative)
       dateFormat  X
       axisFormat  %s
       section fetch (async)
       doc 1 :a1, 0, 3
       doc 2 :a2, 0, 4
       doc 3 :a3, 1, 5
       section extract (threads)
       doc 1 :b1, after a1, 3s
       doc 2 :b2, after a2, 3s
       doc 3 :b3, after a3, 2s
       section chunk (processes)
       doc 1 :c1, after b1, 2s
       doc 2 :c2, after b2, 2s
       doc 3 :c3, after b3, 2s
       section embed (async)
       doc 1 :d1, after c1, 2s
       doc 2 :d2, after c2, 2s
       doc 3 :d3, after c3, 2s

The full, runnable version of this pipeline is in
:doc:`/tutorials/pdf_07_from_internet`.

.. _one-pipeline-any-stage:

One pipeline, any mix of stages
-------------------------------

There is no separate "async pipeline" and "sync pipeline". Every
:class:`~ragrock.pipeline.Pipeline` runs on an asyncio event loop internally,
so any stage type can go in any position. "Async" only describes **how you
call** the pipeline; the stages run the same way either way:

.. list-table::
   :header-rows: 1
   :widths: 40 25 35

   * - You call
     - From
     - Event loop used
   * - ``await pipe.collect(items)`` or ``async for out in pipe.run(items)``
     - async code (``asyncio.run``, FastAPI, Jupyter)
     - your running loop
   * - ``pipe.collect_sync(items)`` or ``for out in pipe.run_sync(items)``
     - plain sync code
     - its own loop on a background ``ragrock-pipeline`` thread

In both cases a :class:`~ragrock.stage.ParallelStage` sends items to the
process pool and ``await``\ s the result, so the loop keeps running the other
stages in the meantime.

Example: all three types with ``run_sync()``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: python

   from ragrock.extractors.registry import ExtractorRegistry
   from ragrock.pipeline import Pipeline
   from ragrock.stage import CleanStage, DetectStage, ExtractionJob, Failed, ParallelExtractStage

   # AsyncFetchStage and AsyncEmbedStage: your AsyncStage subclasses,
   # defined at module top level.

   if __name__ == "__main__":          # required: worker processes re-import this module
       registry = ExtractorRegistry.default()
       pipe = Pipeline(
           AsyncFetchStage(workers=10),     # async    -> event loop
           DetectStage(registry),           # sync     -> thread pool
           ParallelExtractStage(registry),  # parallel -> process pool
           CleanStage(),                    # sync     -> thread pool
           AsyncEmbedStage(workers=10),     # async    -> event loop
           threads=4,
           processes=4,
       )
       jobs = [ExtractionJob(url, i) for i, url in enumerate(urls)]
       for out in pipe.run_sync(jobs):
           if isinstance(out, Failed):
               print("failed:", out.stage, out.error)
           else:
               print(out)

.. mermaid::

   flowchart LR
       CALLER["your for loop<br/>(caller thread)"]
       subgraph bg["ragrock-pipeline thread: asyncio.run()"]
           F["AsyncFetchStage<br/>10 coroutines"]
           E1(["await"])
           E2(["await"])
           M["AsyncEmbedStage<br/>10 coroutines"]
       end
       subgraph tp["thread pool (threads=4)"]
           D["DetectStage<br/>1 thread"]
           C["CleanStage<br/>1 thread"]
       end
       subgraph pp["process pool (processes=4)"]
           X["ParallelExtractStage<br/>up to 4 PDFs at once"]
       end
       F --> E1 --> D --> X --> C --> E2 --> M
       M -- "results, one by one" --> CALLER

What happens when you call ``run_sync()``:

1. It starts a background thread named ``ragrock-pipeline`` and runs
   ``asyncio.run(pipe.run(jobs))`` there.
2. That event loop runs both async stages directly: up to 10 downloads and up
   to 10 embedding requests at once, with no thread each.
3. ``DetectStage`` and ``CleanStage`` share the 4 threads. Sync stages
   default to ``workers=1``, so each uses one thread.
4. ``ParallelExtractStage`` sends PDFs to the 4 worker processes. Its default
   ``workers`` is the CPU count (say 8), but ``processes=4`` caps it: at most
   4 PDFs are extracted at once.
5. Results reach your ``for`` loop one by one, as each document finishes,
   through a bounded thread-safe queue.

Checklist so it does not break:

* **Keep the** ``if __name__ == "__main__":`` **guard.** On macOS and Windows
  each worker process re-imports your script; without the guard every worker
  would start the pipeline again.
* **Define stage classes at module top level.** Only the parallel stage is
  pickled, but it carries the registry, so every extractor in it must be
  picklable. The built-in ones are; a custom extractor holding a socket, lock
  or LLM client is not.
* **Open async clients in** ``setup()``, **not** ``__init__``. Create the
  ``httpx.AsyncClient`` in ``setup()`` and close it in ``teardown()``, so it
  belongs to the pipeline's own event loop.
* **Mind the pickling cost.** Each PDF's bytes are sent to a worker process.
  For text PDFs, :class:`~ragrock.stage.ExtractStage` (threads) is often just
  as fast, because PyMuPDF releases the GIL.
* **Inside async code** (Jupyter, FastAPI), ``run_sync()`` still works because
  it uses its own thread, but ``await pipe.collect(jobs)`` is the cleaner
  choice.

Can a stage be async *and* parallel?
------------------------------------

ragrock has no ``AsyncParallelStage``, and you rarely need one. A worker
process has no event loop of its own, so ``async def process()`` cannot simply
run there. There are three options:

.. list-table::
   :header-rows: 1
   :widths: 28 42 30

   * - Option
     - How
     - When
   * - 1. Coroutine inside a ``ParallelStage``
     - ``process()`` calls ``asyncio.run(self._aprocess(job))``: a fresh event
       loop in the worker process for every item.
     - Works today. Each process still handles **one item at a time**, so you
       lose the "many items waiting on the network" benefit.
   * - 2. True async parallel stage
     - Every worker process keeps a long-lived event loop and runs many items
       concurrently (e.g. 2 processes × 20 coroutines). Needs a custom
       executor, batching, and async clients created inside each process.
     - Only when each item is **both** heavily CPU-bound **and** waits on I/O,
       at large scale. Not built in.
   * - 3. Split into two stages (recommended)
     - An ``AsyncStage`` for the I/O and a ``ParallelStage`` for the CPU work.
     - Almost always. The pipeline overlaps them, so the whole run is already
       async and parallel.

Option 1:

.. code-block:: python

   class FetchAndParse(ParallelStage):          # module top level
       def process(self, job):
           return asyncio.run(self._aprocess(job))   # new loop in the worker process

       async def _aprocess(self, job):
           ...

:class:`~ragrock.stage.ParallelExtractStage` already does this for async
extractors: :meth:`AsyncBaseExtractor.extract()
<ragrock.extractors.base.AsyncBaseExtractor.extract>` calls
``asyncio.run(aextract())`` inside the worker process.

Option 3:

.. code-block:: python

   Pipeline(
       FetchStage(workers=20),   # AsyncStage    -> network, event loop
       ChunkStage(workers=4),    # ParallelStage -> CPU, processes
       EmbedStage(workers=20),   # AsyncStage    -> network, event loop
       processes=4,
   )

For PDFs the work always splits cleanly: fetching and LLM calls are async;
extraction and chunking go to threads or processes.
