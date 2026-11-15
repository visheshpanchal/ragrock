8. Adding a new file format
===========================

ragrock ships with PDF, DOCX, HTML and XML. This tutorial adds **EPUB**
e-books end to end: the extractor, detection, registration, use in
pipelines, tests, and how to make it built-in. A shorter function-based
example (CSV) follows at the end.

The full script is ``examples/epub_extractor.py``:

.. code-block:: bash

   python examples/epub_extractor.py              # uses a generated sample book
   python examples/epub_extractor.py book.epub    # your own

What we are building
--------------------

.. mermaid::

   flowchart LR
       B[/"book.epub"/] --> DS["DetectStage"]
       DS -- "is_epub() detector<br/>or .epub extension" --> T["type = 'epub'"]
       T --> ES["ExtractStage"] --> X["EPUBExtractor.extract()"]
       subgraph X2["inside EPUBExtractor"]
           Z["open zip"] --> C["META-INF/container.xml<br/>→ content.opf"]
           C --> M["metadata<br/>dc:title, dc:creator, ..."]
           C --> S["spine: chapter order"]
           S --> H["HTMLExtractor<br/>per chapter"]
           H --> P["one PageResult<br/>per chapter"]
       end
       X --> X2
       P --> BD["build_document()"] --> D[("Document")]

An EPUB is a zip archive. Its first entry is an uncompressed file called
``mimetype`` containing ``application/epub+zip``. ``META-INF/container.xml``
points to a package file (``.opf``) that lists the book's metadata, every
file in the book (the *manifest*), and the reading order (the *spine*).
Chapters are XHTML, which ragrock's HTML extractor already handles.

Step 1: write the extractor
---------------------------

Subclass :class:`~ragrock.extractors.base.BaseExtractor` and implement
``extract(data, metadata) -> Document``:

.. literalinclude:: ../../examples/epub_extractor.py
   :pyobject: EPUBExtractor

How it maps onto the extractor contract:

``data``
   The whole ``.epub`` file as bytes. We open it with :mod:`zipfile` straight
   from memory, so it works the same for paths, uploads and downloads.
``metadata``
   Already holds the source, file name, size and SHA-256 from
   :class:`~ragrock.stage.DetectStage`. ``_fill_metadata`` adds title,
   author, language, subjects and the identifier from the OPF's Dublin Core
   fields. Note the ``md.title or ...`` pattern: never overwrite something
   the caller set.
Reusing an existing extractor
   Each chapter is passed to :class:`~ragrock.extractors.html.HTMLExtractor`,
   which turns headings, lists, tables and code into elements. We re-number
   those elements with ``model_copy(update={"page_number": n})`` so each
   chapter becomes its own page.
Pages
   :func:`~ragrock.extractors.base.make_page` renders elements into a
   :class:`~ragrock.models.PageResult`. ``page.metadata`` records which file
   the chapter came from, useful for citations.
Building the document
   :meth:`~ragrock.extractors.base.BaseExtractor.build_document` joins pages,
   collects elements and tables, and computes confidence. Warnings from
   chapters are carried over with their file name.
Safety
   XML is parsed with ``defusedxml`` (as the built-in XML extractor does),
   which blocks entity-expansion and external-entity attacks from hostile
   files.

.. important::

   **Keep per-call state in local variables, not on** ``self``. The registry
   holds one instance of your extractor, and ``ExtractStage(workers=4)`` calls
   it from four threads at once. That is why ``EPUBExtractor`` creates its
   ``HTMLExtractor`` inside ``extract()`` rather than in ``__init__``.

Step 2: detect the format
-------------------------

A detector is a function ``(data, file_name) -> bool``. It lets the registry
recognise EPUB bytes even when there is no file name (an upload, a
download, a database blob):

.. literalinclude:: ../../examples/epub_extractor.py
   :pyobject: is_epub

Keep detectors **cheap**: they run for every file before extension
matching, so look at the first few hundred bytes only. And keep them
**specific**: ``data[:2] == b"PK"`` alone would also claim DOCX, XLSX and
every other zip.

Step 3: register it
-------------------

.. code-block:: python

   from ragrock import DocumentExtractor

   extractor = DocumentExtractor()
   extractor.register(
       "epub",                    # the new type's key
       EPUBExtractor,             # class: built with the extractor's config
       extensions=[".epub"],      # name-based detection
       detector=is_epub,          # content-based detection
   )

   doc = extractor.extract("book.epub")
   doc.metadata.file_type        # 'epub'
   doc.metadata.title, doc.metadata.author
   for page in doc.pages:        # one per chapter
       print(page.page_number, page.metadata["href"], page.word_count)

What registration changed:

.. mermaid::

   flowchart LR
       subgraph before["Before"]
           B1["detectors: none"]
           B2["extensions: none"]
           B3["extractors: pdf, docx, html, xml"]
       end
       subgraph after["After register('epub', ...)"]
           A1["detectors: (0, 'epub', is_epub)"]
           A2["extensions: .epub → epub"]
           A3["extractors: pdf, docx, html, xml, <b>epub</b>"]
       end
       before --> after

* ``extractor.registry.types`` now includes ``"epub"``.
* ``extractor.registry.extensions`` includes ``".epub"``, so
  ``extract_directory()`` picks up e-books automatically.
* Raw bytes are recognised through the detector:
  ``extractor.extract(epub_bytes)`` works with no file name.

``register()`` accepts the extractor in three forms; pick by need:

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - Form
     - Use when
   * - class: ``EPUBExtractor``
     - The extractor only needs the shared ``ExtractionConfig``.
   * - instance: ``EPUBExtractor(cfg, max_chapters=50)``
     - It takes extra constructor arguments.
   * - function: ``extract_csv``
     - It is short and needs no config; it is wrapped in a
       :class:`~ragrock.extractors.registry.FunctionExtractor`.

Priority
~~~~~~~~

If two detectors could match the same file, the one with the higher
``priority`` runs first:

.. code-block:: python

   extractor.register("epub", EPUBExtractor, detector=is_epub, priority=10)

Step 4: use it in pipelines
---------------------------

The registry is what the stages use, so the new type works everywhere at
once: ``extract_many()``, ``extract_directory()``, ``aextract_many()`` and
your own pipelines. The example extracts in worker processes:

.. literalinclude:: ../../examples/epub_extractor.py
   :pyobject: main

``ParallelExtractStage`` pickles the registry to the workers. That works
because ``EPUBExtractor`` is a top-level class whose only attribute is the
config. An extractor holding a client, open file or lambda would need to
create it lazily inside ``extract()`` instead.

Running the example prints::

   type='epub' title='A Small RAG Handbook'
   author='Example Author' pages=2
     page 1: OEBPS/ch1.xhtml  11 words
     page 2: OEBPS/ch2.xhtml  15 words
   # Getting started

   Retrieval grounds answers in your documents.

   - Load
   - Extract
   - Chunk

   # Chunking

   Split text on headings, then by length.

   | Strategy | Size |
   |---|---|
   | fixed | 300 words |
   | heading | varies |

   <bytes>: 'A Small RAG Handbook', 26 words
   <bytes>: 'A Small RAG Handbook', 26 words

Step 5: test it
---------------

The example's ``make_epub()`` builds a valid book in memory, which makes a
fast, file-free test fixture:

.. code-block:: python

   # tests/test_epub.py
   import pytest
   from ragrock import DocumentExtractor, ElementType
   from ragrock.extractors.registry import ExtractorRegistry

   from examples.epub_extractor import EPUBExtractor, is_epub, make_epub

   @pytest.fixture
   def extractor():
       ex = DocumentExtractor()
       ex.register("epub", EPUBExtractor, extensions=[".epub"], detector=is_epub)
       return ex

   def test_detects_bytes_without_name(extractor):
       assert extractor.registry.detect(make_epub()) == "epub"

   def test_detector_ignores_other_zips():
       assert not is_epub(b"PK\x03\x04" + b"\0" * 100, "report.docx")

   def test_one_page_per_chapter(extractor):
       doc = extractor.extract(make_epub())
       assert doc.metadata.title == "A Small RAG Handbook"
       assert [p.page_number for p in doc.pages] == [1, 2]
       assert {e.page_number for e in doc.elements} == {1, 2}
       assert len(doc.tables) == 1 and doc.tables[0].page_number == 2
       assert any(e.type == ElementType.LIST_ITEM for e in doc.elements)

   def test_registry_is_picklable(extractor):
       import pickle
       pickle.loads(pickle.dumps(extractor.registry))

The last test catches the most common parallel-extraction failure before it
happens in production.

A quicker variant: a function extractor
---------------------------------------

Not every format needs a class. A function ``(data, metadata) -> Document``
is enough for simple formats. Here CSV files become one Markdown table:

.. code-block:: python

   import csv
   import io

   from ragrock import Document, DocumentMetadata, ElementType, ExtractionMethod
   from ragrock.extractors.base import make_page
   from ragrock.models import DocumentElement, Table
   from ragrock.utils import table_to_text

   def extract_csv(data: bytes, metadata: DocumentMetadata) -> Document:
       rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
       header, body = (rows[0], rows[1:]) if rows else ([], [])
       table = Table(header=header, rows=body, page_number=1)
       element = DocumentElement(
           type=ElementType.TABLE,
           text=table_to_text(header, body),
           markdown=table.markdown,
           table=table,
           page_number=1,
       )
       metadata.page_count = 1
       metadata.mime_type = "text/csv"
       page = make_page(1, [element], ExtractionMethod.NATIVE, 1.0)
       return Document(
           text=page.text, markdown=page.markdown, metadata=metadata,
           pages=[page], elements=[element], tables=[table], confidence=1.0,
       )

   extractor.register("csv", extract_csv, extensions=[".csv"])

No detector here: CSV has no reliable signature, so it is recognised by
extension, or by forcing the type with ``extract(data, file_type="csv")``.
Define the function at module top level if you want to use it with
``parallel=True``.

Replacing a built-in extractor
------------------------------

Registering an existing key replaces it. To post-process every PDF, wrap
the built-in extractor:

.. code-block:: python

   from ragrock import FileType
   from ragrock.extractors import PDFExtractor

   class TaggedPDFExtractor(PDFExtractor):
       def extract(self, data, metadata):
           doc = super().extract(data, metadata)
           doc.metadata.extra["pipeline_version"] = "2026-11"
           return doc

   extractor.register(FileType.PDF, TaggedPDFExtractor)

Making it a built-in format
---------------------------

To ship EPUB as part of ragrock itself rather than registering it in user
code:

1. Move the extractor to ``src/ragrock/extractors/epub.py`` and export it
   from ``src/ragrock/extractors/__init__.py``.
2. Add ``EPUB = "epub"`` to :class:`~ragrock.models.FileType`.
3. Add ``".epub": FileType.EPUB`` to
   :data:`~ragrock.extractors.registry.EXT_MAP`, and an EPUB check to
   :func:`~ragrock.extractors.registry.detect_type` **before** the DOCX check
   (both are zips).
4. Register it in :meth:`ExtractorRegistry.default()
   <ragrock.extractors.registry.ExtractorRegistry.default>`.
5. Move the tests to ``tests/test_epub.py`` and add a row to the format notes
   in the README.
