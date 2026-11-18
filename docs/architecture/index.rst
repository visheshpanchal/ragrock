Architecture
============

ragrock has two layers that you can use separately or together:

* **The pipeline layer** (:mod:`ragrock.pipeline`, :mod:`ragrock.stage`) is a
  general streaming engine. A :class:`~ragrock.pipeline.Pipeline` is a chain of
  :class:`~ragrock.stage.Stage` objects connected by bounded queues. It knows
  nothing about documents.
* **The extraction layer** (:mod:`ragrock.extractors`, :mod:`ragrock.extractor`)
  turns raw bytes into a :class:`~ragrock.models.Document`. Format-specific
  extractors sit in an :class:`~ragrock.extractors.registry.ExtractorRegistry`,
  and a small set of built-in stages (load, detect, extract, clean) connect
  the registry to the pipeline.

:class:`~ragrock.extractor.DocumentExtractor` is the front door. It owns a
registry, builds the standard stages and runs them, either directly for one
file or through a pipeline for many.

.. mermaid::

   flowchart LR
       subgraph user["Your code"]
           SRC[/"paths, bytes,<br/>file objects, URLs"/]
           OUT[/"Document objects,<br/>chunks, vectors"/]
       end

       subgraph facade["DocumentExtractor"]
           DE["extract()<br/>extract_many()<br/>extract_directory()"]
           STG["stages()"]
       end

       subgraph pipe["Pipeline (streaming engine)"]
           direction LR
           L["LoadStage"] --> D["DetectStage"] --> E["ExtractStage /<br/>ParallelExtractStage"] --> C["CleanStage<br/>(optional)"] --> U["your stages<br/>(chunk, embed, index)"]
       end

       subgraph extraction["Extraction layer"]
           REG[("ExtractorRegistry")]
           PDF["PDFExtractor"]
           DOCX["DOCXExtractor"]
           HTML["HTMLExtractor"]
           XML["XMLExtractor"]
           CUS["custom extractors"]
           REG --- PDF & DOCX & HTML & XML & CUS
       end

       SRC --> DE --> STG --> pipe
       D -. "detect(data, name)" .-> REG
       E -. "registry[type].extract()" .-> REG
       U --> OUT

The rest of this section covers each part in turn:

1. :doc:`pipeline`: the architecture of the pipeline and its stages.
2. :doc:`extraction`: the architecture of document extraction.
3. :doc:`stages`: how a stage works.
4. :doc:`registry`: how ``DocumentExtractor`` and the registry work.
5. :doc:`concurrency`: how sync, async and parallel stages and mixins work.
6. :doc:`evaluation`: per-stage metrics, evaluators, summaries and reporters.

.. toctree::
   :maxdepth: 2

   pipeline
   extraction
   stages
   registry
   concurrency
   evaluation

Package layout
--------------

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Module
     - Responsibility
   * - :mod:`ragrock.pipeline`
     - :class:`~ragrock.pipeline.Pipeline`: queues, workers, executors,
       streaming, error routing and the stage report.
   * - :mod:`ragrock.stage`
     - Stage base classes (:class:`~ragrock.stage.SyncStage`,
       :class:`~ragrock.stage.AsyncStage`, :class:`~ragrock.stage.ParallelStage`),
       the :class:`~ragrock.stage.ExtractionJob` that moves through the
       pipeline, and the built-in load / detect / extract / clean stages.
   * - :mod:`ragrock.metrics`
     - :func:`~ragrock.metrics.record` / :func:`~ragrock.metrics.capture`, called
       from stages, and the per-item :class:`~ragrock.metrics.Trace`.
   * - :mod:`ragrock.evaluation`
     - Evaluators, :class:`~ragrock.evaluation.EvalOptions`, run summaries,
       reporters and offline replay.
   * - :mod:`ragrock.extractors`
     - :class:`~ragrock.extractors.base.BaseExtractor`, the four built-in
       extractors, shared element helpers and the registry.
   * - :mod:`ragrock.extractor`
     - :class:`~ragrock.extractor.DocumentExtractor`, the high-level API.
   * - :mod:`ragrock.models`
     - Pydantic models returned to you: :class:`~ragrock.models.Document`,
       :class:`~ragrock.models.PageResult`, :class:`~ragrock.models.DocumentElement`, ...
   * - :mod:`ragrock.config`
     - :class:`~ragrock.config.ExtractionConfig`, :class:`~ragrock.config.OCRConfig`,
       :class:`~ragrock.config.LLMConfig` and their enums.
   * - :mod:`ragrock.llm`
     - Vision-LLM client protocol and ready-made clients.
   * - :mod:`ragrock.log`
     - Opt-in loguru logging.
