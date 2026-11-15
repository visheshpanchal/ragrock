Extractors and registry
=======================

See :doc:`/architecture/extraction` and :doc:`/architecture/registry` for how
these fit together, and
:doc:`/tutorials/new_format` for writing your own.

Base class
----------

.. module:: ragrock.extractors.base

.. autosummary::
   :nosignatures:

   BaseExtractor
   BaseExtractor.extract
   BaseExtractor.build_document
   make_page
   render_elements
   text_element
   markdown_to_elements

.. autoclass:: BaseExtractor
   :members: extract, build_document

   .. attribute:: config
      :type: ragrock.config.ExtractionConfig

.. autofunction:: make_page
.. autofunction:: render_elements
.. autofunction:: text_element
.. autofunction:: markdown_to_elements

Registry
--------

.. module:: ragrock.extractors.registry

.. autosummary::
   :nosignatures:

   ExtractorRegistry
   ExtractorRegistry.default
   ExtractorRegistry.register
   ExtractorRegistry.detect
   ExtractorRegistry.types
   ExtractorRegistry.extensions
   FunctionExtractor
   detect_type
   type_key
   as_file_type
   UnsupportedFileType

.. autoclass:: ExtractorRegistry
   :members: default, register, detect, types, extensions

   .. method:: __getitem__(file_type)

      ``registry[file_type]`` returns the extractor for a type.

      :raises UnsupportedFileType: if no extractor is registered for it.

   .. method:: __contains__(file_type)

      ``file_type in registry`` is ``True`` if an extractor is registered.

.. autoclass:: FunctionExtractor
   :members: extract

.. autofunction:: detect_type
.. autofunction:: type_key
.. autofunction:: as_file_type

.. autoexception:: UnsupportedFileType

.. data:: EXT_MAP
   :type: dict[str, ragrock.models.FileType]

   Built-in extension map: ``.pdf``; ``.docx`` and ``.docm``; ``.html``,
   ``.htm`` and ``.xhtml``; ``.xml``.

.. data:: ExtractFn

   ``Callable[[bytes, DocumentMetadata], Document]``: a plain function extractor.

.. data:: Detector

   ``Callable[[bytes, str | None], bool]``: content sniffer, ``True`` if the
   bytes are this type.

.. data:: ExtractorLike

   ``BaseExtractor | type[BaseExtractor] | ExtractFn``: anything
   :meth:`ExtractorRegistry.register` accepts.

Built-in extractors
-------------------

All four take an optional :class:`~ragrock.config.ExtractionConfig` and
implement :meth:`~ragrock.extractors.base.BaseExtractor.extract`. They are
importable from :mod:`ragrock.extractors`.

.. autoclass:: ragrock.extractors.pdf.PDFExtractor
   :members: extract

   PDF extraction: native text layer, Tesseract OCR or vision LLM, decided
   per page. See :ref:`the PDF decision flow <pdf-flow>`.

.. autoclass:: ragrock.extractors.docx.DOCXExtractor
   :members: extract

   Word documents: paragraphs and tables in body order, heading and list
   styles, bold / italic / quote / code styles, merged cells.

.. autoclass:: ragrock.extractors.html.HTMLExtractor
   :members: extract

   HTML: boilerplate removal (``html_remove_tags``), ``<main>`` /
   ``<article>`` preferred, nested lists, tables, code blocks and ``<meta>``
   tags.

.. autoclass:: ragrock.extractors.xml.XMLExtractor
   :members: extract
