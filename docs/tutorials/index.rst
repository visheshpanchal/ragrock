Tutorials
=========

The PDF tutorials build on each other, from one file to a concurrent web
pipeline. The last tutorial adds a brand-new file format.

.. mermaid::

   flowchart LR
       T1["1. First extraction"] --> T2["2. Strategies and OCR"] --> T3["3. Vision LLM fallback"]
       T3 --> T4["4. Cleaning"] --> T5["5. Many files"] --> T6["6. Custom pipeline"]
       T6 --> T7["7. PDFs from the internet<br/>(async + parallel)"]
       T6 --> T8["8. Add a new format<br/>(EPUB)"]
       T6 --> T9["9. Evaluate a pipeline<br/>(metrics, ragas, reporters)"]

.. list-table::
   :header-rows: 1
   :widths: 35 65

   * - Tutorial
     - You will learn
   * - :doc:`pdf_01_first_extraction`
     - Extract a PDF and read the ``Document``: pages, elements, tables,
       metadata, confidence and warnings.
   * - :doc:`pdf_02_strategies`
     - Pick a ``PDFStrategy``, tune scanned-page detection, OCR languages,
       tables, headings and passwords.
   * - :doc:`pdf_03_llm`
     - Send hard pages to a vision LLM, control cost, and test without one.
   * - :doc:`pdf_04_cleaning`
     - Tidy extracted text with built-in and custom cleaners.
   * - :doc:`pdf_05_batch`
     - Extract folders and lists of PDFs concurrently, from sync or async
       code, and compare thread and process extraction.
   * - :doc:`pdf_06_custom_pipeline`
     - Build your own pipeline with chunking and embedding stages.
   * - :doc:`pdf_07_from_internet`
     - Download PDFs with an ``AsyncStage``, chunk in a ``ParallelStage``,
       embed asynchronously.
   * - :doc:`new_format`
     - Write, register and test an extractor for a new file type.
   * - :doc:`evaluation`
     - Record per-stage metrics, score extraction and retrieval, plug in
       ragas, build your own summary reporter and replay saved runs.

.. toctree::
   :hidden:
   :maxdepth: 1

   pdf_01_first_extraction
   pdf_02_strategies
   pdf_03_llm
   pdf_04_cleaning
   pdf_05_batch
   pdf_06_custom_pipeline
   pdf_07_from_internet
   new_format
   evaluation

Sample files
------------

Any PDF works. If you don't have one handy, this snippet creates
``sample.pdf`` with two digital pages using PyMuPDF (already a ragrock
dependency). Tutorial 2 shows how to make a scanned page too.

.. code-block:: python

   import pymupdf

   pdf = pymupdf.open()
   for title in ("Introduction", "Retrieval"):
       page = pdf.new_page()
       page.insert_text((72, 72), title, fontsize=20)          # becomes a level-1 heading
       page.insert_textbox(
           pymupdf.Rect(72, 100, 520, 300),
           "Retrieval-augmented generation grounds a language model in your own "
           "documents. This page has enough text to count as a digital page.",
           fontsize=11,
       )
   pdf.set_metadata({"title": "Sample", "author": "ragrock docs"})
   pdf.save("sample.pdf")
