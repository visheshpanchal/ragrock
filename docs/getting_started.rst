Getting started
===============

Installation
------------

ragrock needs Python 3.11 or newer. Install it from source:

.. code-block:: bash

   pip install -e .            # core
   pip install -e ".[llm]"     # + OpenRouter vision client

Scanned PDF pages are read with Tesseract OCR, which is a separate binary:

.. code-block:: bash

   brew install tesseract                 # macOS
   sudo apt install tesseract-ocr         # Debian / Ubuntu
   sudo apt install tesseract-ocr-hin     # extra language packs as needed

Without Tesseract, digital PDFs and the other formats still work. Scanned
pages go to the vision LLM if one is configured; otherwise they come back
empty with a warning on the page.

First extraction
----------------

.. code-block:: python

   from ragrock import DocumentExtractor

   extractor = DocumentExtractor()
   doc = extractor.extract("report.pdf")

   doc.markdown          # whole document as Markdown
   doc.text              # plain text
   doc.confidence        # 0-1, character-weighted over pages
   doc.metadata.title    # title, author, dates, page_count, sha256, ...

``extract()`` accepts a path, raw ``bytes`` or a binary file object:

.. code-block:: python

   with open("policy.docx", "rb") as fh:
       doc = extractor.extract(fh.read(), file_name="policy.docx")

Turning on logs
---------------

ragrock is silent by default. Turn logging on to see what each stage does:

.. code-block:: python

   from ragrock import setup_logging

   setup_logging("DEBUG")

Or set ``RAGROCK_LOG_LEVEL=DEBUG`` in the environment; the variable also
reaches worker processes started by parallel stages.

Building these docs
-------------------

.. code-block:: bash

   pip install -e ".[docs]"
   make docs                  # output in docs/_build/html
   make docs-serve            # build, then serve at http://127.0.0.1:8000

Where next
----------

* :doc:`architecture/index` explains how the pieces fit.
* :doc:`tutorials/index` walks through PDFs step by step.
* :doc:`reference/index` lists every public class and method.
