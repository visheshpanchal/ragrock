Models
======

.. module:: ragrock.models

Pydantic v2 models returned by the extractors. All of them support the
usual Pydantic API (``model_dump()``, ``model_dump_json()``,
``model_validate()``, ``model_copy()``).

.. autosummary::
   :nosignatures:

   Document
   DocumentMetadata
   PageResult
   DocumentElement
   Table
   BoundingBox
   ExtractionStats
   FileType
   ExtractionMethod
   ElementType

Document
--------

.. autoclass:: Document
   :exclude-members: model_config, model_fields, model_computed_fields

   .. rubric:: Fields

   ``id`` (hex UUID), ``text``, ``markdown``, ``metadata``
   (:class:`DocumentMetadata`), ``pages`` (list of :class:`PageResult`),
   ``elements`` (all pages' :class:`DocumentElement` in reading order),
   ``tables`` (list of :class:`Table`), ``confidence`` (0-1),
   ``methods_used``, ``stats`` (:class:`ExtractionStats`), ``warnings``,
   ``extracted_at`` (UTC datetime).

   .. method:: pages_below(threshold)

      Pages whose confidence is below ``threshold``.

      :rtype: list[PageResult]

   .. method:: content(fmt="markdown")

      ``markdown`` if ``fmt == "markdown"``, otherwise ``text``.

   .. property:: char_count
      :type: int

      ``len(text)``. Computed; included in ``model_dump()``.

   .. property:: word_count
      :type: int

      Number of whitespace-separated words in ``text``. Computed.

.. autoclass:: DocumentMetadata
   :exclude-members: model_config, model_fields, model_computed_fields

   .. rubric:: Fields

   ``source``, ``file_name``, ``file_type`` (:class:`FileType` or a custom
   type's string key), ``mime_type``, ``size_bytes``, ``sha256``, ``title``,
   ``author``, ``subject``, ``keywords``, ``language``, ``created_at``,
   ``modified_at``, ``page_count``, ``extra`` (free-form dict: PDF ``toc``,
   ``producer``, your ``extra_metadata``, ...).

Pages and elements
------------------

.. autoclass:: PageResult
   :exclude-members: model_config, model_fields, model_computed_fields

   .. rubric:: Fields

   ``page_number``, ``method``, ``confidence``, ``text``, ``markdown``,
   ``elements``, ``width`` / ``height`` (points), ``word_count``,
   ``low_confidence_words``, ``methods_tried``, ``warnings``, ``metadata``
   (for example ``image_coverage``, ``ocr_confidence``, ``llm_model``,
   ``agreement_with_previous``).

.. autoclass:: DocumentElement
   :exclude-members: model_config, model_fields, model_computed_fields

   .. rubric:: Fields

   ``type`` (:class:`ElementType`), ``text``, ``markdown``, ``level``
   (heading level 1-6 or list depth), ``page_number``, ``bbox``
   (:class:`BoundingBox`), ``method``, ``confidence``, ``table``
   (:class:`Table` for table elements), ``metadata``.

.. autoclass:: Table
   :exclude-members: model_config, model_fields, model_computed_fields

   .. rubric:: Fields

   ``header``, ``rows``, ``caption``, ``page_number``, and the computed
   ``markdown``.

.. autoclass:: BoundingBox
   :exclude-members: model_config, model_fields, model_computed_fields

   ``x0``, ``y0``, ``x1``, ``y1``. Frozen (immutable and hashable).

.. autoclass:: ExtractionStats
   :exclude-members: model_config, model_fields, model_computed_fields

   .. rubric:: Fields

   ``pages_native``, ``pages_ocr``, ``pages_llm``, ``llm_calls``,
   ``llm_input_tokens``, ``llm_output_tokens``, ``duration_seconds``.

Enums
-----

.. autoclass:: FileType
   :members:
   :undoc-members:
   :member-order: bysource

.. autoclass:: ExtractionMethod
   :members:
   :undoc-members:
   :member-order: bysource

.. autoclass:: ElementType
   :members:
   :undoc-members:
   :member-order: bysource
