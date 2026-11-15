5. Extracting many PDFs
=======================

``extract()`` handles one file. For many files, :class:`~ragrock.extractor.DocumentExtractor`
streams them through a :class:`~ragrock.pipeline.Pipeline` for you, so
loading, detection and extraction of different files overlap.

A list of files
---------------

.. code-block:: python

   from pathlib import Path
   from ragrock import DocumentExtractor

   extractor = DocumentExtractor()
   paths = sorted(Path("reports").glob("*.pdf"))

   docs = extractor.extract_many(paths, max_workers=4)

* ``max_workers`` is how many documents are loaded and extracted at once.
* Results come back **in input order**, even though they finish out of order.
* Sources can be any mix of paths, ``bytes`` and file objects.

Under the hood this builds the stages from
:meth:`~ragrock.extractor.DocumentExtractor.stages` and runs them:

.. mermaid::

   flowchart LR
       P[/"paths"/] --> J["ExtractionJob(src, index)"]
       J --> L["LoadStage<br/>workers=max_workers"] --> D["DetectStage"] --> E["ExtractStage<br/>workers=max_workers"]
       E --> C["CleanStage<br/>(if configured)"] --> S["sort by index"] --> R[/"list of Document"/]

A whole folder
--------------

.. code-block:: python

   docs = extractor.extract_directory("reports", recursive=True, max_workers=8)

Every file whose extension the registry knows (``.pdf``, ``.docx``,
``.html``, ``.xml``, plus any you registered) is extracted, in path order.
Other files are ignored.

Errors
------

By default a file that fails is logged at ERROR and left out
(``skip_errors=True``), so ``len(docs)`` can be less than ``len(paths)``.
Use the source label to find out which ones made it:

.. code-block:: python

   docs = extractor.extract_many(paths)
   done = {d.metadata.source for d in docs}
   missing = [p for p in paths if str(Path(p).resolve()) not in done]

To stop at the first failure instead:

.. code-block:: python

   docs = extractor.extract_many(paths, skip_errors=False)   # raises the first error

Turn on logging to see failures as they happen:

.. code-block:: python

   from ragrock import setup_logging
   setup_logging("INFO")

From async code
---------------

Inside an ``async def`` (FastAPI, an async worker), use the async version so
you don't block the event loop:

.. code-block:: python

   docs = await extractor.aextract_many(paths, max_workers=4)

``extract_many()`` also works inside a running loop, such as Jupyter: it runs
the pipeline on a background thread.

Threads or processes?
---------------------

``parallel=True`` swaps :class:`~ragrock.stage.ExtractStage` for
:class:`~ragrock.stage.ParallelExtractStage`, which extracts in worker
processes:

.. code-block:: python

   if __name__ == "__main__":
       docs = extractor.extract_many(paths, max_workers=8, parallel=True)

For **PDFs, threads are usually about as fast**: PyMuPDF and Tesseract do
most of their work outside the GIL, so threads already use every core, and
processes add the cost of pickling each file's bytes and document.
``parallel=True`` pays off most for pure-Python formats (large HTML or XML,
custom extractors). Measure both on your own data.

.. note::

   With ``parallel=True`` everything the extractor holds is pickled to the
   workers: the config, any LLM client and any registered extract functions.
   Guard your script with ``if __name__ == "__main__":``.

Example: threads versus processes for PDFs
------------------------------------------

``examples/pdf_parallel_extract.py`` runs the same PDFs through two
pipelines that differ in one stage: :class:`~ragrock.stage.ExtractStage`
(thread pool) and then :class:`~ragrock.stage.ParallelExtractStage` (process
pool). Both are driven from async code, and both end with an
:class:`~ragrock.stage.AsyncStage`.

.. mermaid::

   flowchart LR
       S[/"PDF bytes or paths"/] --> L["LoadStage<br/>threads"] --> D["DetectStage<br/>thread"]
       D --> X{"run 1 or run 2"}
       X -- "run 1" --> T["ExtractStage<br/>thread pool"]
       X -- "run 2" --> P["ParallelExtractStage<br/>process pool"]
       T & P --> A["SummaryStage<br/>AsyncStage, event loop"] --> R[/"timings + report"/]

.. code-block:: bash

   python examples/pdf_parallel_extract.py              # 12 generated PDFs, 10 pages each
   python examples/pdf_parallel_extract.py reports/*.pdf

The pipeline
~~~~~~~~~~~~

.. literalinclude:: ../../examples/pdf_parallel_extract.py
   :pyobject: run

* ``async for out in pipe.run(jobs)`` drives the pipeline from async code.
  From sync code use ``for out in pipe.run_sync(jobs)``.
* ``threads`` is sized for every sync stage at once: load (4) + detect (1) +
  extract (8). See the warning below for what happens otherwise.
* ``processes`` matches the extract workers. The process pool is only
  created in run 2, because only then is a ``ParallelStage`` present.

Swapping the extract stage
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. literalinclude:: ../../examples/pdf_parallel_extract.py
   :pyobject: main

Both stages take the same arguments because they share their code through
``_ExtractMixin`` and only differ in where ``process()`` runs (see
:ref:`mixins`). The registry, its config and every registered extractor are
pickled to the worker processes in run 2.

The async last stage
~~~~~~~~~~~~~~~~~~~~

.. literalinclude:: ../../examples/pdf_parallel_extract.py
   :pyobject: SummaryStage

It runs on the event loop in the main process, after either extract stage.
In a real pipeline this is where async embedding or vector-DB writes go.

Output
~~~~~~

One run on the machine these docs were written on::

   12 PDFs, 8 extract workers

   ExtractStage           12 PDFs in 11.48s
   stage         type            workers    ok   err   busy s
   LoadStage     SyncStage             4    12     0     0.00
   DetectStage   SyncStage             1    12     0     0.01
   ExtractStage  SyncStage             8    12     0    77.86
   SummaryStage  AsyncStage            1    12     0     0.00

   ParallelExtractStage   12 PDFs in 10.84s
   stage                 type            workers    ok   err   busy s
   LoadStage             SyncStage             4    12     0     0.01
   DetectStage           SyncStage             1    12     0     0.05
   ParallelExtractStage  ParallelStage         8    12     0    75.03
   SummaryStage          AsyncStage            1    12     0     0.00

   processes were 1.1x faster on this machine

The two runs are within about 10% of each other. That is typical for PDFs:
threads already run PyMuPDF in parallel, so processes gain little. Results
depend on your files and CPU. Table detection and OCR change the balance,
so run it on your own PDFs before choosing.

.. warning::

   **Size the thread pool for all sync stages together.** An earlier version
   of this script used ``threads=8`` with ``ExtractStage(workers=8)``. The
   eight extract workers took every thread, and the report showed
   ``DetectStage`` with **26 s** busy for work that takes 0.01 s. It was
   waiting for a free thread. When a cheap stage shows a large ``busy s``,
   check ``threads`` first.

Next: :doc:`pdf_06_custom_pipeline`.
