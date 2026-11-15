DocumentExtractor
=================

.. module:: ragrock.extractor

High-level API. ``DocumentExtractor.detect_type`` detects **built-in** types
only; use ``extractor.registry.detect()`` to include registered ones.

It owns an :class:`~ragrock.extractors.registry.ExtractorRegistry`,
builds the standard stages and runs them.

.. autosummary::
   :nosignatures:

   DocumentExtractor
   DocumentExtractor.register
   DocumentExtractor.stages
   DocumentExtractor.extract
   DocumentExtractor.extract_many
   DocumentExtractor.aextract_many
   DocumentExtractor.extract_directory
   DocumentExtractor.detect_type
   DocumentExtractor.extractors

.. autoclass:: DocumentExtractor
   :members: extractors, register, stages, extract, extract_many, aextract_many, extract_directory, detect_type

   .. attribute:: registry
      :type: ragrock.extractors.registry.ExtractorRegistry

      The registry used by :meth:`stages` and every ``extract*`` method.

   .. attribute:: config
      :type: ragrock.config.ExtractionConfig

   .. attribute:: clean
      :type: ragrock.stage.CleanStage | None

      Optional clean stage appended after extraction.

.. autoexception:: UnsupportedFileType
   :no-index:
