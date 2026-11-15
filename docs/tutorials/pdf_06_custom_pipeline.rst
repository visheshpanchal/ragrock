6. Building your own pipeline
=============================

``extract_many()`` stops at a list of documents. A RAG ingest job keeps
going: chunk, embed, write to a store. Putting those steps in the **same
pipeline** means document 1 is being written while document 20 is still
being extracted.

We will build:

.. mermaid::

   flowchart LR
       L["LoadStage"] --> D["DetectStage"] --> E["ExtractStage"] --> C["CleanStage"]
       C --> K["ChunkStage<br/>(SyncStage)"] --> W["JsonlWriter<br/>(SyncStage, 1 worker)"]
       W --> OUT[/"chunk counts"/]

Start from the built-in stages
------------------------------

:meth:`~ragrock.extractor.DocumentExtractor.stages` returns the standard
extraction stages, configured from the extractor (registry, cleaner, worker
count). Append your own after them:

.. code-block:: python

   from ragrock import DocumentExtractor
   from ragrock.pipeline import Pipeline
   from ragrock.stage import CleanStage

   extractor = DocumentExtractor(clean=CleanStage())
   stages = extractor.stages(max_workers=4)
   # [LoadStage(workers=4), DetectStage, ExtractStage(workers=4), CleanStage]

A chunking stage
----------------

A stage receives whatever the previous stage returned; here an
:class:`~ragrock.stage.ExtractionJob` with ``job.document`` set. It can return
something else entirely, here a list of chunk dicts:

.. code-block:: python

   from ragrock import ElementType
   from ragrock.stage import ExtractionJob, SyncStage

   class ChunkStage(SyncStage):
       """Group elements under their heading, at most `max_words` per chunk."""

       def __init__(self, max_words: int = 300, **kwargs):
           super().__init__(**kwargs)
           self.max_words = max_words

       def process(self, job: ExtractionJob) -> list[dict]:
           doc = job.document
           chunks, buf, pages, heading = [], [], set(), ""

           def flush():
               if buf:
                   chunks.append({
                       "doc_id": doc.id,
                       "source": doc.metadata.source,
                       "title": doc.metadata.title,
                       "heading": heading,
                       "pages": sorted(pages),
                       "text": "\n\n".join(buf),
                   })
               buf.clear()
               pages.clear()

           for el in doc.elements:
               if el.type == ElementType.HEADING:
                   flush()
                   heading = el.text
                   continue
               if sum(len(b.split()) for b in buf) + len(el.text.split()) > self.max_words:
                   flush()
               buf.append(el.markdown)
               pages.add(el.page_number)
           flush()
           return chunks

Each chunk keeps its page numbers, so answers can cite pages.

A writer stage with setup and teardown
--------------------------------------

Use ``setup()`` / ``teardown()`` for resources that live for the whole run.
One worker keeps writes to the file in order and free of races:

.. code-block:: python

   import json

   class JsonlWriter(SyncStage):
       def __init__(self, path: str, **kwargs):
           super().__init__(workers=1, **kwargs)
           self.path = path

       async def setup(self):
           self.fh = open(self.path, "w", encoding="utf-8")

       async def teardown(self):
           self.fh.close()

       def process(self, chunks: list[dict]) -> int:
           for c in chunks:
               self.fh.write(json.dumps(c, ensure_ascii=False) + "\n")
           return len(chunks)

``teardown()`` runs even if the pipeline crashes, so the file is always
closed.

Run it
------

.. code-block:: python

   from pathlib import Path
   from ragrock.stage import ExtractionJob, Failed

   pipe = Pipeline(
       *extractor.stages(max_workers=4),
       ChunkStage(max_words=300, workers=2),
       JsonlWriter("chunks.jsonl"),
       threads=12,
   )

   jobs = (ExtractionJob(p, i) for i, p in enumerate(Path("reports").glob("*.pdf")))

   total = 0
   for out in pipe.run_sync(jobs):
       if isinstance(out, Failed):
           print(f"{out.item.source}: failed in {out.stage}: {out.error!r}")
       else:
           total += out
   print(f"{total} chunks written")
   print(pipe.report())

Notes on this code:

* Jobs are created from a **generator**. The pipeline pulls items as queues
  free up, so a folder of 100,000 PDFs never sits in memory at once.
* ``threads=12`` is the shared pool for all sync stages:
  4 (load) + 1 (detect) + 4 (extract) + 1 (clean) + 2 (chunk) + 1 (write) = 13
  potential workers, so 12 is a sensible cap.
* A failure in any stage arrives as a :class:`~ragrock.stage.Failed` that says
  which stage failed and carries the original job.

The async version
-----------------

The same pipeline from async code, for example inside a FastAPI background
task:

.. code-block:: python

   async def ingest(paths):
       async for out in pipe.run(ExtractionJob(p, i) for i, p in enumerate(paths)):
           ...

   chunks_per_doc = await pipe.collect(jobs)        # or collect everything at once

Replacing a built-in stage
--------------------------

Each built-in stage reads and writes plain job fields (see
:doc:`/architecture/stages`), so a custom one can take its place. To load
PDFs from a database instead of disk, replace ``LoadStage``:

.. code-block:: python

   import sqlite3
   from ragrock.stage import DetectStage, ExtractStage

   class DBLoadStage(SyncStage):
       def __init__(self, conn_factory, **kwargs):
           super().__init__(**kwargs)
           self.conn_factory = conn_factory

       async def setup(self):
           self.conn = self.conn_factory()

       async def teardown(self):
           self.conn.close()

       def process(self, job):
           row = self.conn.execute(
               "select name, body from files where id = ?", (job.source,)
           ).fetchone()
           job.file_name, job.data = row[0], row[1]
           job.label = f"db://files/{job.source}"
           return job

   pipe = Pipeline(
       DBLoadStage(lambda: sqlite3.connect("files.db", check_same_thread=False)),
       DetectStage(extractor.registry),
       ExtractStage(extractor.registry, workers=4),
       ChunkStage(),
   )
   ids = [r[0] for r in sqlite3.connect("files.db").execute("select id from files")]
   pipe.collect_sync(ExtractionJob(i, n) for n, i in enumerate(ids))

Custom error handling
---------------------

Override :meth:`~ragrock.stage.Stage.on_error` to change what a failure
produces. For example, keep documents whose chunking fails, as a single
chunk:

.. code-block:: python

   class SafeChunkStage(ChunkStage):
       def on_error(self, job, exc):
           return [{"doc_id": job.document.id, "text": job.document.text, "error": repr(exc)}]

Watching it run
---------------

.. code-block:: python

   from ragrock import setup_logging

   setup_logging("INFO")    # pipeline start/finish, stage report
   setup_logging("DEBUG")   # + per-document details, stage setup/teardown
   setup_logging("TRACE")   # + every item through every stage

   setup_logging("INFO", sink="ingest.log", rotation="10 MB", retention=5)

Next: :doc:`pdf_07_from_internet` adds async and parallel stages to this
design.
