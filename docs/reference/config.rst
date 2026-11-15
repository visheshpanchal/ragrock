Configuration
=============

.. module:: ragrock.config

.. autosummary::
   :nosignatures:

   ExtractionConfig
   OCRConfig
   LLMConfig
   PDFStrategy
   LLMMode

.. autoclass:: ExtractionConfig
   :exclude-members: model_config, model_fields, model_computed_fields

   .. list-table::
      :header-rows: 1
      :widths: 32 18 50

      * - Field
        - Default
        - Meaning
      * - ``pdf_strategy``
        - ``AUTO``
        - See :class:`PDFStrategy`.
      * - ``pdf_password``
        - ``None``
        - Password for encrypted PDFs.
      * - ``min_native_chars_per_page``
        - ``50``
        - Fewer native characters than this: page treated as scanned.
      * - ``ocr_if_image_coverage_above``
        - ``0.6``
        - Also OCR a page with a text layer if images cover more than this
          fraction of it.
      * - ``extract_tables``
        - ``True``
        - Detect tables in PDFs.
      * - ``detect_headings``
        - ``True``
        - Infer headings from font size / boldness (PDF) or line height (OCR).
      * - ``remove_headers_footers``
        - ``True``
        - Drop lines repeated at the top / bottom of most PDF pages, and page
          numbers.
      * - ``include_page_markers``
        - ``False``
        - Insert ``<!-- page N -->`` between pages in the markdown.
      * - ``page_separator``
        - ``"\n\n"``
        - String placed between pages.
      * - ``html_remove_tags``
        - script, style, nav, footer, ...
        - HTML tags dropped before extraction.
      * - ``html_keep_links``
        - ``False``
        - Keep ``[text](url)`` links in HTML and DOCX markdown.
      * - ``xml_text_only``
        - ``False``
        - XML: emit only text nodes, without element-name headings.
      * - ``ocr``
        - ``OCRConfig()``
        - See :class:`OCRConfig`.
      * - ``llm``
        - ``LLMConfig()``
        - See :class:`LLMConfig`.

.. autoclass:: OCRConfig
   :exclude-members: model_config, model_fields, model_computed_fields

   .. list-table::
      :header-rows: 1
      :widths: 28 15 57

      * - Field
        - Default
        - Meaning
      * - ``languages``
        - ``"eng"``
        - Tesseract language codes, e.g. ``"eng+hin"``.
      * - ``dpi``
        - ``300``
        - Render resolution (72-600).
      * - ``psm``
        - ``3``
        - Tesseract page segmentation mode.
      * - ``oem``
        - ``3``
        - Tesseract OCR engine mode.
      * - ``tesseract_cmd``
        - ``None``
        - Path to the ``tesseract`` binary if not on ``PATH``.
      * - ``min_word_confidence``
        - ``0.0``
        - Drop OCR words below this confidence.
      * - ``low_word_confidence``
        - ``0.6``
        - Words below this count towards ``PageResult.low_confidence_words``.
      * - ``preprocess``
        - ``True``
        - Grayscale and autocontrast before OCR.

.. autoclass:: LLMConfig
   :exclude-members: model_config, model_fields, model_computed_fields

   .. list-table::
      :header-rows: 1
      :widths: 28 20 52

      * - Field
        - Default
        - Meaning
      * - ``mode``
        - ``FALLBACK``
        - See :class:`LLMMode`.
      * - ``client``
        - ``None``
        - Any :class:`~ragrock.llm.VisionLLMClient`.
      * - ``confidence_threshold``
        - ``0.75``
        - ``FALLBACK``: OCR pages below this go to the LLM.
      * - ``dpi``
        - ``200``
        - Render resolution of page images sent to the LLM (72-400).
      * - ``max_pages``
        - ``None``
        - Cap on LLM pages per document.
      * - ``max_workers``
        - ``4``
        - Parallel LLM calls per document.
      * - ``selection``
        - ``"prefer_llm"``
        - ``"prefer_llm"`` or ``"highest_confidence"``.
      * - ``min_llm_confidence``
        - ``0.5``
        - LLM results below this are rejected if other text exists.
      * - ``prompt``
        - ``None``
        - Replaces :data:`ragrock.llm.DEFAULT_PROMPT`.

.. autoclass:: PDFStrategy
   :members:
   :undoc-members:
   :member-order: bysource

   ``AUTO``: native, then OCR for scanned pages, then LLM per mode.
   ``NATIVE``: text layer only. ``OCR``: OCR every page (LLM fallback still
   applies). ``LLM``: every page to the LLM. ``OCR_ONLY``: OCR every page,
   never the LLM.

.. autoclass:: LLMMode
   :members:
   :undoc-members:
   :member-order: bysource

   ``OFF``: never. ``FALLBACK``: scanned pages with empty or low-confidence
   OCR. ``ALWAYS_FOR_SCANNED``: every scanned page. ``ALWAYS``: every page.
