Document extraction
===================

Extraction is split into three pieces with one job each:

* an **extractor** knows one file format and turns its bytes into a
  :class:`~ragrock.models.Document` (this page);
* the **registry** maps file types to extractors and decides which type a
  file is (:doc:`registry`);
* the **detect and extract stages** connect the registry to the pipeline
  (:doc:`stages`).

.. mermaid::

   flowchart TB
       subgraph stages["Stages"]
           DS["DetectStage"]
           ES["ExtractStage"]
       end
       subgraph registry["ExtractorRegistry"]
           DET["detectors<br/>(priority sorted)"]
           EXT["extension map<br/>.epub → epub"]
           MAP["type → extractor<br/>pdf, docx, html, xml, ..."]
       end
       subgraph extractors["Extractors (BaseExtractor)"]
           P["PDFExtractor"]
           W["DOCXExtractor"]
           H["HTMLExtractor"]
           X["XMLExtractor"]
           F["FunctionExtractor<br/>(wraps a plain function)"]
           C["YourExtractor"]
       end
       DS -- "detect(data, file_name)" --> DET & EXT
       ES -- "registry[file_type]" --> MAP
       MAP --> P & W & H & X & F & C
       P & W & H & X & F & C -- "extract(data, metadata)" --> DOC[("Document")]

The extractor contract
----------------------

Every extractor subclasses :class:`~ragrock.extractors.base.BaseExtractor`
and implements one method:

.. code-block:: python

   class BaseExtractor(ABC):
       def __init__(self, config: ExtractionConfig | None = None): ...

       @abstractmethod
       def extract(self, data: bytes, metadata: DocumentMetadata) -> Document: ...

``data`` is the whole file as bytes. ``metadata`` was built by
:class:`~ragrock.stage.DetectStage` (source label, file name, type, size and
SHA-256); the extractor fills in what it learns (title, author, page count,
dates, ``extra``).

Extractors do not build the ``Document`` by hand. They produce a list of
:class:`~ragrock.models.PageResult` objects and call
:meth:`~ragrock.extractors.base.BaseExtractor.build_document`, which joins the
page text and markdown, collects elements and tables, records the methods
used and computes the character-weighted confidence. Formats without pages
(DOCX, HTML, XML) return a single page 1.

.. mermaid::

   flowchart LR
       B["bytes"] --> PARSE["format parser<br/>(PyMuPDF, python-docx,<br/>BeautifulSoup, defusedxml)"]
       PARSE --> EL["DocumentElement list<br/>text_element(),<br/>markdown_to_elements()"]
       EL --> MP["make_page()<br/>→ PageResult"]
       MP --> BD["build_document()"]
       BD --> D["Document"]

The helpers in :mod:`ragrock.extractors.base` cover most of this:

:func:`~ragrock.extractors.base.text_element`
   Build a heading, paragraph, list item, quote or code element from plain
   text. The Markdown is generated for you.
:func:`~ragrock.extractors.base.markdown_to_elements`
   Parse Markdown (for example LLM output) into elements, including tables
   and code blocks.
:func:`~ragrock.extractors.base.make_page`
   Render a list of elements into a :class:`~ragrock.models.PageResult`.

The document model
------------------

.. mermaid::

   classDiagram
       direction LR
       class Document {
           id
           text
           markdown
           confidence
           methods_used
           warnings
           char_count
           word_count
           pages_below(threshold)
           content(fmt)
       }
       class DocumentMetadata {
           source
           file_name
           file_type
           title / author / dates
           page_count
           sha256
           extra
       }
       class PageResult {
           page_number
           method
           confidence
           text / markdown
           methods_tried
           warnings
       }
       class DocumentElement {
           type
           text / markdown
           level
           page_number
           bbox
           method
           confidence
       }
       class Table {
           header
           rows
           caption
           markdown
       }
       class ExtractionStats {
           pages_native / ocr / llm
           llm_calls
           llm tokens
           duration_seconds
       }
       Document *-- DocumentMetadata
       Document *-- "many" PageResult
       Document *-- ExtractionStats
       PageResult *-- "many" DocumentElement
       DocumentElement o-- "0..1" Table
       Document o-- "many" DocumentElement : elements (flattened)
       Document o-- "many" Table : tables (flattened)

``Document.elements`` is every page's elements in reading order, which is
what you usually chunk. ``Document.tables`` collects every table.

.. _pdf-flow:

How the PDF extractor decides per page
--------------------------------------

:class:`~ragrock.extractors.pdf.PDFExtractor` chooses a method for **each
page** separately: the native text layer, Tesseract OCR or a vision LLM. A
mostly-digital PDF with two scanned pages only pays for OCR on those two.

.. mermaid::

   flowchart TD
       P["page"] --> STRAT{"pdf_strategy"}
       STRAT -- "OCR / OCR_ONLY" --> OCR
       STRAT -- "AUTO / NATIVE / LLM" --> NAT["read native text layer<br/>headings, lists, tables"]
       NAT --> ISN{"NATIVE?"}
       ISN -- yes --> DONE["keep native"]
       ISN -- no --> SC{"looks scanned?<br/>chars &lt; min_native_chars_per_page<br/>or images &gt; ocr_if_image_coverage_above"}
       SC -- no --> DONE
       SC -- yes --> OCR["Tesseract OCR<br/>(if installed)"]
       OCR --> CMP{"native had enough text<br/>and OCR found ≤ 1.2× more?"}
       CMP -- yes --> DONE
       CMP -- no --> OCRK["keep OCR result"]
       DONE & OCRK --> LLM{"send to LLM?<br/>(LLMMode)"}
       LLM -- no --> OUT["PageResult"]
       LLM -- yes --> V["vision LLM transcribes<br/>rendered page image"]
       V --> SEL{"LLM confidence OK?<br/>min_llm_confidence,<br/>selection rule"}
       SEL -- yes --> LOUT["PageResult (LLM)"]
       SEL -- no --> OUT

Which pages go to the LLM depends on :class:`~ragrock.config.LLMMode`:

.. list-table::
   :header-rows: 1
   :widths: 28 72

   * - Mode
     - Pages sent to the LLM
   * - ``OFF``
     - none
   * - ``FALLBACK`` (default)
     - scanned pages that came back empty, or whose OCR confidence is below
       ``LLMConfig.confidence_threshold``
   * - ``ALWAYS_FOR_SCANNED``
     - every page that looked scanned
   * - ``ALWAYS``
     - every page

``PDFStrategy.LLM`` forces ``ALWAYS``; ``PDFStrategy.NATIVE`` and
``PDFStrategy.OCR_ONLY`` force ``OFF``. If no LLM client is configured, the
qualifying pages keep their OCR / native result and the document gets a
warning. See :doc:`/tutorials/pdf_03_llm` for the settings in practice.

Confidence values mean:

* **native** pages: ``1.0``;
* **OCR** pages: character-weighted mean of Tesseract word confidences;
* **LLM** pages: the model's self-reported confidence, reduced for each
  ``[illegible]`` mark.

``Document.confidence`` is the character-weighted mean over pages.
