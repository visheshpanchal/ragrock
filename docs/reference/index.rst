API reference
=============

Every public class, function and constant, grouped by module. Classes list
their public methods and attributes.

Most names used day to day can be imported straight from the package:

.. code-block:: python

   from ragrock import (
       DocumentExtractor, UnsupportedFileType,                       # extraction
       ExtractionConfig, OCRConfig, LLMConfig, LLMMode, PDFStrategy,  # config
       Document, DocumentMetadata, PageResult, DocumentElement,       # models
       Table, BoundingBox, ElementType, ExtractionMethod, ExtractionStats, FileType,
       VisionLLMClient, LLMResult, OpenRouterVisionClient, CallableVisionClient,
       setup_logging, disable_logging, to_std_logging,
   )
   from ragrock.pipeline import Pipeline
   from ragrock.stage import SyncStage, AsyncStage, ParallelStage, ExtractionJob, Failed
   from ragrock.evaluation import record, capture, Evaluator, EvalOptions, Reporter

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Page
     - Contents
   * - :doc:`extractor`
     - :class:`~ragrock.extractor.DocumentExtractor`
   * - :doc:`pipeline`
     - :class:`~ragrock.pipeline.Pipeline`
   * - :doc:`stages`
     - Stage base classes, :class:`~ragrock.stage.ExtractionJob`,
       :class:`~ragrock.stage.Failed` and the built-in stages
   * - :doc:`evaluation`
     - Metrics recording, evaluators, options, summaries, reporters and replay
   * - :doc:`cli`
     - The ``ragrock show`` / ``ragrock eval`` commands
   * - :doc:`extractors`
     - :class:`~ragrock.extractors.base.BaseExtractor`, the registry, the
       built-in extractors and element helpers
   * - :doc:`models`
     - Result models and enums
   * - :doc:`config`
     - Extraction, OCR and LLM settings
   * - :doc:`llm`
     - Vision-LLM clients
   * - :doc:`logging`
     - Logging helpers
   * - :doc:`utils`
     - Text and table utilities

.. toctree::
   :hidden:
   :maxdepth: 2

   extractor
   pipeline
   stages
   evaluation
   cli
   extractors
   models
   config
   llm
   logging
   utils
