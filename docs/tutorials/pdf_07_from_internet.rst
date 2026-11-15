7. PDFs from the internet: async and parallel
=============================================

This tutorial downloads research papers from arXiv, extracts them, chunks
them and embeds the chunks, with every stage running in the place that fits
its work:

.. mermaid::

   flowchart LR
       URL[/"PDF URLs"/] --> F
       subgraph loop1["event loop"]
           F["FetchPDFStage<br/>AsyncStage · 8 in flight"]
       end
       subgraph threads["thread pool"]
           D["DetectStage"]
           E["ExtractStage<br/>4 workers"]
           C["CleanStage"]
       end
       subgraph procs["process pool"]
           K["ChunkStage<br/>ParallelStage · 4 workers"]
       end
       subgraph loop2["event loop"]
           M["EmbedStage<br/>AsyncStage · 4 in flight"]
       end
       F --> D --> E --> C --> K --> M --> IDX[("VectorIndex")]
       IDX --> Q[/"search(query)"/]

.. list-table::
   :header-rows: 1
   :widths: 20 18 62

   * - Stage
     - Type
     - Why this type
   * - ``FetchPDFStage``
     - ``AsyncStage``
     - Downloading is waiting on the network. Eight concurrent requests cost
       eight coroutines, not eight threads.
   * - ``ExtractStage``
     - ``SyncStage``
     - PyMuPDF does its work in C and releases the GIL, so threads run in
       parallel without pickling the PDF bytes to another process.
   * - ``ChunkStage``
     - ``ParallelStage``
     - Pure-Python string work over thousands of elements: CPU-bound and
       held back by the GIL in threads.
   * - ``EmbedStage``
     - ``AsyncStage``
     - Embedding APIs are network calls; batches are sent concurrently.

The full script is ``examples/pdf_url_pipeline.py``. It needs ``httpx``:

.. code-block:: bash

   pip install httpx
   python examples/pdf_url_pipeline.py
   python examples/pdf_url_pipeline.py https://arxiv.org/pdf/1706.03762   # your own URLs

Step 1: fetch asynchronously
----------------------------

.. literalinclude:: ../../examples/pdf_url_pipeline.py
   :pyobject: FetchPDFStage

Things to notice:

* **One client per run.** ``setup()`` creates the ``httpx.AsyncClient`` and
  ``teardown()`` closes it, so all requests share one connection pool.
  ``teardown()`` runs even if the pipeline crashes.
* **Fail fast, per item.** A 404, a timeout or an HTML error page raises
  inside ``process()``. The stage turns it into a
  :class:`~ragrock.stage.Failed` and the other downloads carry on.
* **Fill the job like** ``LoadStage`` **would.** Setting ``data``, ``label``
  and a ``file_name`` ending in ``.pdf`` is all the next stages need. URLs
  such as ``/pdf/2005.11401`` have no extension, which is why the name is
  set explicitly. (Detection would also find the ``%PDF`` header by itself.)
* ``extra_metadata`` ends up in ``doc.metadata.extra``, so every chunk can
  point back to its URL.

Step 2: extract in threads
--------------------------

No custom code: the built-in stages, configured for born-digital papers.

.. literalinclude:: ../../examples/pdf_url_pipeline.py
   :start-after: # arXiv papers are born-digital
   :end-before: index = VectorIndex()
   :dedent: 4

``PDFStrategy.NATIVE`` skips OCR. For scanned sources, drop it and the
``AUTO`` strategy will OCR the pages that need it (see
:doc:`pdf_02_strategies`).

.. tip::

   To extract in processes instead, replace ``ExtractStage`` with
   ``ParallelExtractStage(extractor.registry, workers=4)``. For a side-by-side
   timing of both on the same PDFs, see
   :doc:`pdf_05_batch` ("Threads versus processes for PDFs").

Step 3: chunk in worker processes
---------------------------------

.. literalinclude:: ../../examples/pdf_url_pipeline.py
   :pyobject: ChunkStage

This is a :class:`~ragrock.stage.ParallelStage`, so for every document the
pipeline pickles the stage and the job, runs ``process()`` in a worker
process, and pickles the result back. That is why:

* the class is defined at **module top level** and holds only an ``int``;
* it uses :mod:`hashlib` rather than ``hash()``, whose string hashing is
  salted differently in each process;
* it **returns a plain dict** with only what later stages need, instead of
  the whole job with its document;
* the script's entry point is guarded with ``if __name__ == "__main__":``.

Step 4: embed asynchronously
----------------------------

.. literalinclude:: ../../examples/pdf_url_pipeline.py
   :pyobject: EmbedStage

Two levels of concurrency are at work: ``workers=4`` means four documents
are being embedded at once, and inside each document every batch is sent
concurrently with :func:`asyncio.gather`.

Because ``EmbedStage`` is an ``AsyncStage``, it runs in the main process. Its
writes to ``self.index`` are visible after the run. The same write from a
``ParallelStage`` would happen in a worker process and be lost.

The embedding call itself is a stand-in so the example runs without an API
key:

.. literalinclude:: ../../examples/pdf_url_pipeline.py
   :pyobject: embed_batch

Replace the body with your provider's **async** client. A blocking SDK call
here would freeze the whole pipeline; if your SDK is sync only, wrap it with
``await asyncio.to_thread(...)`` or make ``EmbedStage`` a ``SyncStage``.

Step 5: put it together
-----------------------

.. literalinclude:: ../../examples/pdf_url_pipeline.py
   :pyobject: main

* ``threads=8`` covers the sync stages: detect (1) + extract (4) + clean (1).
* ``processes=4`` matches ``ChunkStage(workers=4)``. The process pool is only
  created because a ``ParallelStage`` is present.
* The last URL in the list does not exist, to show a
  :class:`~ragrock.stage.Failed` result.

Output
------

One real run on a slow connection. Besides the deliberate 404, one download
timed out; both became ``Failed`` items while the other papers went through.
Results arrive in the order they finish, not the input order::

   FAILED in FetchPDFStage: https://arxiv.org/pdf/0000.00000
     HTTPStatusError("Client error '404 Not Found' for url ...")

   2005.11401.pdf
     https://arxiv.org/pdf/2005.11401: 19 pages, 51 chunks embedded
   2312.10997.pdf
     https://arxiv.org/pdf/2312.10997: 21 pages, 70 chunks embedded
   1706.03762.pdf
     https://arxiv.org/pdf/1706.03762: 15 pages, 29 chunks embedded
   FAILED in FetchPDFStage: https://arxiv.org/pdf/2004.04906
     ReadTimeout('')

   5 URLs in 84.06s

   stage          type            workers    ok   err   busy s
   FetchPDFStage  AsyncStage            8     3     2   241.65
   DetectStage    SyncStage             1     3     0     0.00
   ExtractStage   SyncStage             4     3     0     9.37
   CleanStage     SyncStage             1     3     0     0.05
   ChunkStage     ParallelStage         4     3     0     0.21
   EmbedStage     AsyncStage            4     3     0     0.16

The report shows where the time goes: downloading dominates (``busy s`` is
summed over the eight concurrent requests), extraction is second, and
chunking and embedding are cheap. On a slow network, raise the fetch
``timeout`` first; on a fast one, more ``FetchPDFStage`` workers.

Where to take it next
---------------------

* **Real embeddings**: swap ``embed_batch`` for an async embeddings client.
* **A real store**: replace ``VectorIndex`` with an async vector-DB client,
  opened in ``setup()`` and closed in ``teardown()``.
* **Politeness**: add a per-host rate limit in ``FetchPDFStage`` with an
  :class:`asyncio.Semaphore` created in ``setup()``.
* **Scanned PDFs**: use ``PDFStrategy.AUTO`` and an LLM fallback (see
  :doc:`pdf_03_llm`), and keep extraction in threads so the client does not
  need to be picklable.
