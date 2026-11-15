Vision LLM clients
==================

.. module:: ragrock.llm

.. autosummary::
   :nosignatures:

   VisionLLMClient
   LLMResult
   OpenRouterVisionClient
   CallableVisionClient
   parse_llm_output

.. autoclass:: VisionLLMClient
   :members: transcribe

   Protocol: any object with this method can be used as
   ``LLMConfig.client``. It is ``runtime_checkable``, so
   ``isinstance(obj, VisionLLMClient)`` works.

   .. method:: transcribe(image_png: bytes, prompt: str) -> LLMResult
      :no-index:

      Transcribe one rendered page image to Markdown.

.. autoclass:: LLMResult
   :exclude-members: model_config, model_fields, model_computed_fields

   ``markdown``, ``confidence`` (0-1 or ``None``), ``model``,
   ``input_tokens``, ``output_tokens``.

.. autoclass:: OpenRouterVisionClient
   :members: transcribe

.. autoclass:: CallableVisionClient
   :members: transcribe

.. autofunction:: parse_llm_output

.. autodata:: DEFAULT_PROMPT
   :no-value:

   The transcription prompt used when ``LLMConfig.prompt`` is ``None``. It
   asks for faithful GitHub-flavoured Markdown and a final
   ``<<CONFIDENCE: X>>`` line.
