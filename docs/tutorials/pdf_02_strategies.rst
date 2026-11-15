2. Strategies, OCR and layout options
=====================================

All extraction settings live in one :class:`~ragrock.config.ExtractionConfig`
passed to :class:`~ragrock.extractor.DocumentExtractor`. This tutorial covers
the PDF-related ones.

.. code-block:: python

   from ragrock import DocumentExtractor, ExtractionConfig, OCRConfig, PDFStrategy

   cfg = ExtractionConfig(pdf_strategy=PDFStrategy.AUTO)
   extractor = DocumentExtractor(cfg)

Choosing a strategy
-------------------

.. list-table::
   :header-rows: 1
   :widths: 18 52 30

   * - ``PDFStrategy``
     - What happens per page
     - Good for
   * - ``AUTO`` (default)
     - Native text; OCR if the page looks scanned; LLM per ``LLMMode``.
     - Mixed or unknown collections.
   * - ``NATIVE``
     - Native text only. No OCR, no LLM. Fastest.
     - Born-digital PDFs (reports, papers, exports).
   * - ``OCR``
     - OCR every page; LLM fallback still applies.
     - Scans whose text layer is garbage (bad embedded OCR).
   * - ``OCR_ONLY``
     - OCR every page; never call the LLM.
     - Scans, with no LLM budget.
   * - ``LLM``
     - Send every page to the vision LLM.
     - Complex layouts, handwriting, forms.

.. code-block:: python

   fast = DocumentExtractor(ExtractionConfig(pdf_strategy=PDFStrategy.NATIVE))
   scans = DocumentExtractor(ExtractionConfig(pdf_strategy=PDFStrategy.OCR_ONLY))

When is a page "scanned"?
-------------------------

In ``AUTO`` mode a page is treated as scanned, and OCR'd, when either:

* its native text layer has fewer than ``min_native_chars_per_page``
  characters (default ``50``), or
* images cover more than ``ocr_if_image_coverage_above`` of its area
  (default ``0.6``).

If a page has a usable text layer but is image-heavy, OCR runs and its result
is used only when it finds clearly more text (more than 1.2×); otherwise the
native text is kept and the OCR confidence is recorded in
``page.metadata["ocr_confidence"]``.

.. code-block:: python

   cfg = ExtractionConfig(
       min_native_chars_per_page=20,      # short slides still count as digital
       ocr_if_image_coverage_above=0.9,   # only near-full-page images trigger OCR
   )

You can see the decision on each page:

.. code-block:: python

   for p in doc.pages:
       print(p.page_number, p.method.value, p.methods_tried, p.metadata.get("image_coverage"))

Make a scanned page to try it
-----------------------------

.. code-block:: python

   import pymupdf

   src = pymupdf.open("sample.pdf")
   pix = src[0].get_pixmap(dpi=200)          # render page 1 to an image
   scan = pymupdf.open()
   page = scan.new_page(width=src[0].rect.width, height=src[0].rect.height)
   page.insert_image(page.rect, pixmap=pix)  # image only: no text layer
   scan.save("scanned.pdf")

   doc = DocumentExtractor().extract("scanned.pdf")
   print(doc.pages[0].method, doc.pages[0].confidence, doc.pages[0].methods_tried)

With Tesseract installed, page 1 comes back as ``ExtractionMethod.OCR`` with
the OCR confidence. Without it, the page is empty, its confidence is ``0.0``,
and the warnings explain why::

   OCR unavailable (tesseract is not installed or it's not in your PATH. ...);
       scanned pages fall back to LLM or stay empty
   1 page(s) qualified for LLM extraction but no LLM client is configured
   page 1: no text layer and OCR unavailable

OCR settings
------------

.. code-block:: python

   cfg = ExtractionConfig(
       ocr=OCRConfig(
           languages="eng+hin",       # Tesseract language packs, joined with +
           dpi=300,                   # render resolution: higher = slower, sharper
           psm=3,                     # page segmentation mode (6 = single block of text)
           oem=3,                     # OCR engine mode
           preprocess=True,           # grayscale + autocontrast first
           min_word_confidence=0.3,   # drop words Tesseract is unsure about
           low_word_confidence=0.6,   # counted in page.low_confidence_words
           tesseract_cmd="/opt/homebrew/bin/tesseract",   # if not on PATH
       )
   )

An OCR page's confidence is the character-weighted mean of its word
confidences. Each OCR element also stores ``metadata["min_word_confidence"]``
and ``metadata["word_count"]``.

Layout options
--------------

.. code-block:: python

   cfg = ExtractionConfig(
       extract_tables=True,            # detect ruled tables (PyMuPDF find_tables)
       detect_headings=True,           # font-size / bold based headings
       remove_headers_footers=True,    # drop repeated top/bottom lines and page numbers
       include_page_markers=True,      # insert "<!-- page N -->" between pages
       page_separator="\n\n",          # string placed between pages
   )

``include_page_markers`` is useful when you chunk the Markdown directly and
still want page citations.

Encrypted PDFs
--------------

.. code-block:: python

   cfg = ExtractionConfig(pdf_password="s3cret")
   doc = DocumentExtractor(cfg).extract("locked.pdf")
   doc.metadata.extra["encrypted"]      # True

Without the right password, extraction raises
``ValueError("PDF is encrypted; set ExtractionConfig.pdf_password")``. PDFs
that are encrypted but open without a password (owner-password only) extract
normally.

Checking quality
----------------

.. code-block:: python

   if doc.confidence < 0.85:
       for p in doc.pages_below(0.85):
           print(f"page {p.page_number}: {p.method.value} {p.confidence:.2f}", p.warnings)

Low-confidence OCR pages are exactly what the vision LLM fallback is for.

Next: :doc:`pdf_03_llm`.
