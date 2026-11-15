4. Cleaning extracted text
==========================

PDF text often carries ligatures (``ﬁ``), soft hyphens, zero-width
characters, words split across lines and runs of spaces. A
:class:`~ragrock.stage.CleanStage` fixes these after extraction.

Default cleaners
----------------

.. code-block:: python

   from ragrock import DocumentExtractor
   from ragrock.stage import CleanStage

   extractor = DocumentExtractor(clean=CleanStage())
   doc = extractor.extract("sample.pdf")

``CleanStage()`` runs :data:`~ragrock.stage.DEFAULT_CLEANERS`, in this order:

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Function
     - Effect
   * - :func:`~ragrock.stage.normalize_unicode`
     - NFKC: ``ﬁ`` → ``fi``, full-width → ASCII
   * - :func:`~ragrock.stage.remove_control_chars`
     - drops control, zero-width, BOM and soft-hyphen characters; ``\r\n`` → ``\n``
   * - :func:`~ragrock.stage.fix_hyphenation`
     - ``retrie-\nval`` → ``retrieval`` (only before a lowercase letter)
   * - :func:`~ragrock.stage.collapse_spaces`
     - runs of spaces inside a line → one space; trailing spaces removed
   * - :func:`~ragrock.stage.collapse_blank_lines`
     - three or more newlines → one blank line

Cleaners apply to ``doc.text`` and ``doc.markdown``, every page's text and
markdown, every element, and every table cell. Page word counts are updated.

Your own text cleaners
----------------------

A text cleaner is any ``str -> str`` function. Pass them as ``extra``; they
run after the defaults:

.. code-block:: python

   import re

   def redact_emails(text: str) -> str:
       return re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "[email]", text)

   def drop_confidential_footer(text: str) -> str:
       return re.sub(r"(?im)^.*confidential - do not distribute.*$\n?", "", text)

   clean = CleanStage(extra=[redact_emails, drop_confidential_footer])
   extractor = DocumentExtractor(clean=clean)

Whole-document cleaners
-----------------------

A doc cleaner receives the :class:`~ragrock.models.Document` and may change it
in place (return ``None``) or return a new one. They run last:

.. code-block:: python

   from ragrock import Document, ElementType

   def drop_references(doc: Document) -> Document:
       """Remove everything after a 'References' heading."""
       for i, el in enumerate(doc.elements):
           if el.type == ElementType.HEADING and el.text.strip().lower() == "references":
               doc.elements = doc.elements[:i]
               break
       return doc

   def tag_language(doc: Document) -> None:
       doc.metadata.language = doc.metadata.language or "en"

   clean = CleanStage(extra=[redact_emails], doc_cleaners=[drop_references, tag_language])

.. note::

   ``drop_references`` above only trims ``doc.elements``. If you chunk
   ``doc.markdown`` instead, rebuild it from the kept elements.

Cleaning without a stage
------------------------

The same logic is available as a function, for documents you already have:

.. code-block:: python

   from ragrock.stage import DEFAULT_CLEANERS, clean_document

   doc = clean_document(doc, cleaners=[*DEFAULT_CLEANERS, redact_emails])
   doc = clean_document(doc, cleaners=[], doc_cleaners=[tag_language])   # doc cleaners only

Next: :doc:`pdf_05_batch`.
