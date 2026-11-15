1. Your first PDF extraction
============================

Extract one PDF and look at everything ragrock gives back.

Extract
-------

.. code-block:: python

   from ragrock import DocumentExtractor

   extractor = DocumentExtractor()
   doc = extractor.extract("sample.pdf")

``extract()`` runs ``LoadStage → DetectStage → ExtractStage`` on one file,
with no threads or queues (see :doc:`/architecture/stages`). The result is a
:class:`~ragrock.models.Document`.

Other kinds of input work the same way:

.. code-block:: python

   data = open("sample.pdf", "rb").read()
   doc = extractor.extract(data)                          # bytes: type is sniffed from %PDF

   with open("sample.pdf", "rb") as fh:
       doc = extractor.extract(fh)                        # file object: name taken from fh.name

   doc = extractor.extract(data, file_name="q3-report.pdf")   # name for metadata
   doc = extractor.extract(data, file_type="pdf")             # skip detection entirely
   doc = extractor.extract("sample.pdf", extra_metadata={"tenant": "acme"})

``extra_metadata`` is copied into ``doc.metadata.extra``, which is a handy
place for IDs and tags you want to carry into your vector store.

The whole document
------------------

.. code-block:: python

   doc.markdown          # Markdown: headings, lists, tables
   doc.text              # plain text, same content
   doc.content("text")   # same as doc.text; content() defaults to markdown
   doc.char_count, doc.word_count
   doc.confidence        # 0-1, character-weighted over pages
   doc.methods_used      # e.g. [ExtractionMethod.NATIVE, ExtractionMethod.OCR]
   doc.warnings          # anything that went wrong but did not stop extraction

Metadata
--------

.. code-block:: python

   md = doc.metadata
   md.source             # absolute path, or "<bytes>"
   md.file_name, md.file_type, md.mime_type
   md.size_bytes, md.sha256          # sha256 is useful for de-duplication
   md.title, md.author, md.subject, md.keywords
   md.created_at, md.modified_at     # parsed from the PDF's D:YYYYMMDD... dates
   md.page_count
   md.extra["toc"]       # the PDF outline, if it has one: [{"level", "title", "page"}, ...]
   md.extra["producer"]  # also "creator", "format", "encrypted"

Pages
-----

Each PDF page becomes a :class:`~ragrock.models.PageResult`, and each page
records **how** it was read:

.. code-block:: python

   for page in doc.pages:
       print(
           page.page_number,
           page.method.value,       # "native", "ocr" or "llm"
           f"{page.confidence:.2f}",
           page.word_count,
           page.methods_tried,      # everything that was attempted, in order
           page.warnings,
       )

   page.metadata["image_coverage"]   # fraction of the page covered by images

``doc.pages_below(0.8)`` returns the pages under a confidence threshold, which
is the quickest way to find pages worth a human look.

Elements: the unit you chunk
----------------------------

``doc.elements`` lists every heading, paragraph, list item, table and code
block in reading order, across all pages:

.. code-block:: python

   from ragrock import ElementType

   for el in doc.elements:
       print(el.type.value, el.level, el.page_number, el.markdown[:60])

   headings = [e for e in doc.elements if e.type == ElementType.HEADING]
   el.bbox          # BoundingBox(x0, y0, x1, y1) in PDF points
   el.method, el.confidence

Headings are inferred from font size and boldness (the most common size is
body text; larger sizes become levels 1 to 4). Short blocks of at most three
lines qualify, and blocks where half or more of the words are numbers are
skipped, so table rows and figures don't turn into headings. Repeated
headers, footers and page numbers in the top and bottom 8% of the page are
removed.

For ``sample.pdf`` the elements are::

   heading    1  Introduction
   paragraph     Retrieval-augmented generation grounds a language model ...
   heading    1  Retrieval
   paragraph     Retrieval-augmented generation grounds a language model ...

Tables
------

Ruled tables are detected per page:

.. code-block:: python

   for table in doc.tables:
       print(table.page_number, table.header)
       for row in table.rows:
           print(row)
       print(table.markdown)

Each table also appears in ``doc.elements`` as an element of type
``TABLE``, at its position in the reading order.

Statistics
----------

.. code-block:: python

   doc.stats.pages_native, doc.stats.pages_ocr, doc.stats.pages_llm
   doc.stats.llm_calls, doc.stats.llm_input_tokens, doc.stats.llm_output_tokens
   doc.stats.duration_seconds

Saving the result
-----------------

Every model is a Pydantic model, so serialising is one call:

.. code-block:: python

   from pathlib import Path
   from ragrock import Document

   Path("sample.md").write_text(doc.markdown)
   Path("sample.json").write_text(doc.model_dump_json(indent=2))

   same = Document.model_validate_json(Path("sample.json").read_text())

When things fail
----------------

``extract()`` raises directly:

.. code-block:: python

   from ragrock import UnsupportedFileType

   try:
       extractor.extract(b"just some bytes")
   except UnsupportedFileType as e:
       print(e)            # cannot detect file type for <bytes>

An encrypted PDF without a password raises :class:`ValueError`; see
:doc:`pdf_02_strategies`.

Next: :doc:`pdf_02_strategies`.
