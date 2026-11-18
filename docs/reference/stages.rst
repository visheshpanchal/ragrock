Stages
======

.. module:: ragrock.stage

Everything in this page is importable from :mod:`ragrock.stage`.
See :doc:`/architecture/stages` and :doc:`/architecture/concurrency`.

Base classes
------------

.. autosummary::
   :nosignatures:

   Stage
   SyncStage
   AsyncStage
   ParallelStage
   Failed

.. autoclass:: Stage
   :members: process, setup, teardown, on_error, metrics, kind, reset_metrics, handle

   .. attribute:: name
      :type: str

      Display name used in logs, :class:`Failed` records and reports.

   .. attribute:: workers
      :type: int

      Items handled at the same time.

   .. attribute:: default_workers
      :type: int
      :value: 1

      Used when ``workers`` is not given.

   .. attribute:: processed
      :type: int

      Items that succeeded in the last run.

   .. attribute:: errors
      :type: int

      Items that raised in the last run.

   .. attribute:: busy_time
      :type: float

      Seconds spent in :meth:`handle` during the last run, summed over workers.

.. autoclass:: SyncStage

.. autoclass:: AsyncStage
   :members: process

.. autoclass:: ParallelStage

   .. attribute:: default_workers
      :value: os.cpu_count()

.. autoclass:: Failed

The extraction job
------------------

.. autoclass:: ExtractionJob

.. data:: Source

   ``str | os.PathLike | bytes | BinaryIO``: anything
   :func:`read_source` accepts.

Built-in stages
---------------

.. autosummary::
   :nosignatures:

   LoadStage
   DetectStage
   ExtractStage
   ParallelExtractStage
   CleanStage

.. autoclass:: LoadStage
   :members: process

.. autofunction:: read_source

.. autoclass:: DetectStage
   :members: process

.. autoclass:: ExtractStage
   :members: process

.. autoclass:: ParallelExtractStage
   :members: process

.. autoclass:: CleanStage
   :members: process

Cleaning functions
------------------

.. autosummary::
   :nosignatures:

   clean_document
   normalize_unicode
   remove_control_chars
   fix_hyphenation
   collapse_spaces
   collapse_blank_lines

.. autofunction:: clean_document
.. autofunction:: normalize_unicode
.. autofunction:: remove_control_chars
.. autofunction:: fix_hyphenation
.. autofunction:: collapse_spaces
.. autofunction:: collapse_blank_lines

.. data:: DEFAULT_CLEANERS

   The cleaners :class:`CleanStage` runs by default, in order:
   ``normalize_unicode, remove_control_chars, fix_hyphenation,
   collapse_spaces, collapse_blank_lines``.

.. data:: TextCleaner

   ``Callable[[str], str]``. Applied to every text and markdown string.

.. data:: DocCleaner

   ``Callable[[Document], Document | None]``. Applied once to the whole
   document; may edit it in place or return a new one.

Re-exported from the registry
-----------------------------

``EXT_MAP``, ``UnsupportedFileType`` and ``detect_type`` are also importable
from :mod:`ragrock.stage`; they are documented in :doc:`extractors`.
