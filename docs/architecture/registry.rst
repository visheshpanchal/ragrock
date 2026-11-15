How DocumentExtractor and the registry work
===========================================

:class:`~ragrock.extractor.DocumentExtractor` is the class most code uses. It
is a thin layer: it owns an
:class:`~ragrock.extractors.registry.ExtractorRegistry`, builds the standard
stages from it, and runs them. The registry does the real work of picking a
type and an extractor.

.. mermaid::

   classDiagram
       direction LR
       class DocumentExtractor {
           config
           registry
           clean
           register(file_type, extractor, extensions, detector, priority)
           stages(max_workers, parallel)
           extract(source, file_type, file_name, extra_metadata)
           extract_many(sources, max_workers, skip_errors, parallel)
           aextract_many(sources, max_workers, skip_errors, parallel)
           extract_directory(directory, recursive)
       }
       class ExtractorRegistry {
           config
           register(file_type, extractor, extensions, detector, priority)
           detect(data, file_name)
           types
           extensions
           default(config)$
       }
       class ExtractionConfig
       class CleanStage
       class BaseExtractor {
           <<abstract>>
           config
           extract(data, metadata)*
           build_document(metadata, pages, warnings)
       }
       DocumentExtractor *-- ExtractorRegistry : registry
       DocumentExtractor *-- ExtractionConfig : config
       DocumentExtractor o-- CleanStage : clean (optional)
       ExtractorRegistry o-- "many" BaseExtractor : type key to extractor
       ExtractorRegistry ..> ExtractionConfig : builds extractor classes with

Creating a DocumentExtractor
----------------------------

.. code-block:: python

   extractor = DocumentExtractor(config=ExtractionConfig(), clean=CleanStage())

The constructor does three things:

1. keeps the :class:`~ragrock.config.ExtractionConfig` (a default one if you
   pass none);
2. calls :meth:`ExtractorRegistry.default(config)
   <ragrock.extractors.registry.ExtractorRegistry.default>`, which registers
   ``PDFExtractor``, ``DOCXExtractor``, ``HTMLExtractor`` and
   ``XMLExtractor``, each built with that config;
3. keeps the optional :class:`~ragrock.stage.CleanStage`.

Each ``DocumentExtractor`` has its **own** registry, so registering a type on
one extractor never affects another.

How each method uses the registry
---------------------------------

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Method
     - What it does
   * - ``register(...)``
     - Passes straight through to ``registry.register(...)``.
   * - ``stages(max_workers, parallel)``
     - Builds ``LoadStage(workers=max_workers)``,
       ``DetectStage(registry)``, then ``ExtractStage(registry,
       workers=max_workers)`` or ``ParallelExtractStage`` if ``parallel``,
       then the clean stage if there is one.
   * - ``extract(source)``
     - Wraps the source in an :class:`~ragrock.stage.ExtractionJob` and calls
       each stage's ``process()`` in turn, with no pipeline.
   * - ``extract_many(sources)``
     - Runs the same stages through a :class:`~ragrock.pipeline.Pipeline`,
       then sorts the results back into input order.
   * - ``aextract_many(sources)``
     - The same as ``extract_many``, awaited from async code.
   * - ``extract_directory(dir)``
     - Lists files whose extension is in ``registry.extensions``, then calls
       ``extract_many``.

One file: ``extract()``
~~~~~~~~~~~~~~~~~~~~~~~

.. mermaid::

   sequenceDiagram
       autonumber
       participant U as your code
       participant DE as DocumentExtractor
       participant L as LoadStage
       participant D as DetectStage
       participant R as ExtractorRegistry
       participant E as ExtractStage
       participant X as extractor
       U->>DE: extract("report.pdf")
       DE->>DE: job = ExtractionJob(source)
       DE->>L: process(job)
       L-->>DE: job + data, label, file_name
       DE->>D: process(job)
       D->>R: detect(data, file_name)
       R-->>D: "pdf"
       D-->>DE: job + metadata
       DE->>E: process(job)
       E->>R: registry["pdf"]
       R-->>E: PDFExtractor
       E->>X: extract(data, metadata)
       X-->>E: Document
       E-->>DE: job + document
       DE-->>U: Document

Because ``extract()`` calls ``process()`` directly, errors are raised to you
straight away, and stage ``setup()`` / ``teardown()`` hooks are not called.

Many files: ``extract_many()``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. mermaid::

   flowchart LR
       S[/"sources"/] --> J["ExtractionJob(src, index)<br/>for each source"]
       J --> PIPE
       subgraph PIPE["Pipeline(*stages(max_workers, parallel))"]
           direction LR
           L["LoadStage"] --> D["DetectStage"] --> E["ExtractStage or<br/>ParallelExtractStage"] --> C["CleanStage<br/>(optional)"]
       end
       PIPE --> K{"Failed?"}
       K -- "yes, skip_errors=True" --> LOG["log ERROR, drop it"]
       K -- "yes, skip_errors=False" --> RAISE["raise the error"]
       K -- no --> SORT["sort by job.index"]
       SORT --> OUT[/"list of Document,<br/>input order"/]

``extract_many()`` runs the pipeline with ``run_sync()`` on a background
thread, so it works from plain scripts and inside Jupyter. The pipeline's
thread pool is ``2 * max_workers``.

The registry
------------

:class:`~ragrock.extractors.registry.ExtractorRegistry` holds three tables:

.. list-table::
   :header-rows: 1
   :widths: 25 35 40

   * - Table
     - Example
     - Filled by
   * - extractors
     - ``"pdf" → PDFExtractor``
     - every ``register()`` call
   * - extensions
     - ``".epub" → "epub"``
     - ``register(..., extensions=[...])``
   * - detectors
     - ``(10, "xbrl", is_xbrl)``
     - ``register(..., detector=fn, priority=n)``

:meth:`ExtractorRegistry.default() <ragrock.extractors.registry.ExtractorRegistry.default>`
registers the four built-in extractors. :class:`~ragrock.extractor.DocumentExtractor`
creates one of these for you and exposes it as ``extractor.registry``.

Registering an extractor
~~~~~~~~~~~~~~~~~~~~~~~~

:meth:`~ragrock.extractors.registry.ExtractorRegistry.register` accepts three
kinds of extractor:

.. code-block:: python

   reg.register("epub", EPUBExtractor(config))      # an instance: used as-is
   reg.register("epub", EPUBExtractor)              # a class: built with reg.config
   reg.register("csv", extract_csv)                 # a function: wrapped in FunctionExtractor

File types are plain string keys. Built-in types are also
:class:`~ragrock.models.FileType` members, and both forms work everywhere
(``FileType.PDF`` and ``"pdf"`` are the same key). Registering a key that
already exists **replaces** the extractor, so you can swap the built-in PDF
extractor for your own.

Detecting the file type
~~~~~~~~~~~~~~~~~~~~~~~

:class:`~ragrock.stage.DetectStage` decides the type in this order. The first
rule that matches wins:

.. mermaid::

   flowchart TD
       S["job reaches DetectStage"] --> F{"job.file_type<br/>set?"}
       F -- yes --> USE["use it"]
       F -- no --> D{"a registered detector<br/>returns True?<br/>(highest priority first)"}
       D -- yes --> USE2["that detector's type"]
       D -- no --> E{"file extension<br/>registered?"}
       E -- yes --> USE3["registered type"]
       E -- no --> B{"built-in extension?<br/>.pdf .docx .html .xml ..."}
       B -- yes --> USE4["built-in type"]
       B -- no --> SN{"content sniff<br/>%PDF, PK+word/,<br/>&lt;html, &lt;?xml"}
       SN -- match --> USE5["built-in type"]
       SN -- no match --> ERR["UnsupportedFileType<br/>(item becomes Failed)"]

Two consequences are worth knowing:

* **Detectors beat extensions.** A detector lets a specialised type claim
  files that would otherwise go to a generic extractor. An XBRL filing ends
  in ``.xml``; an ``is_xbrl`` detector makes it go to the XBRL extractor
  while ordinary XML still goes to the XML extractor.
* **Forcing the type skips detection.** Set ``job.file_type`` (or pass
  ``file_type=`` to :meth:`~ragrock.extractor.DocumentExtractor.extract`) when
  the source has no useful name, such as a URL or raw bytes.

Looking up the extractor
~~~~~~~~~~~~~~~~~~~~~~~~

:class:`~ragrock.stage.ExtractStage` calls
``registry[job.metadata.file_type].extract(job.data, job.metadata)``. A type
with no registered extractor raises
:class:`~ragrock.extractors.registry.UnsupportedFileType`, which the stage
turns into a :class:`~ragrock.stage.Failed` record.


Registering and extracting a new type, end to end
-------------------------------------------------

.. mermaid::

   sequenceDiagram
       autonumber
       participant U as your code
       participant DE as DocumentExtractor
       participant R as ExtractorRegistry
       participant D as DetectStage
       participant E as ExtractStage
       U->>DE: register("epub", EPUBExtractor, extensions=[".epub"], detector=is_epub)
       DE->>R: register(...)
       R->>R: EPUBExtractor(config)
       R->>R: extractors["epub"], extensions[".epub"], detectors += is_epub
       U->>DE: extract(epub_bytes)
       DE->>D: process(job)
       D->>R: detect(epub_bytes, None)
       R->>R: is_epub(epub_bytes, None) is True
       R-->>D: "epub"
       DE->>E: process(job)
       E->>R: registry["epub"]
       R-->>E: EPUBExtractor instance
       E-->>DE: job.document
       DE-->>U: Document (file_type "epub")

:doc:`/tutorials/new_format` builds this EPUB extractor step by step.
