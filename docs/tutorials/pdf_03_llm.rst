3. Vision LLM fallback
======================

OCR struggles with poor scans, handwriting, dense tables and multi-column
layouts. ragrock can send those pages, as images, to a vision LLM that
transcribes them to Markdown. It only does so for the pages that need it.

Configure a client
------------------

Any object with a ``transcribe(image_png: bytes, prompt: str) -> LLMResult``
method is a client (the :class:`~ragrock.llm.VisionLLMClient` protocol). The
built-in :class:`~ragrock.llm.OpenRouterVisionClient` reaches any vision model
on OpenRouter:

.. code-block:: bash

   pip install -e ".[llm]"
   export OPENROUTER_API_KEY=...

.. code-block:: python

   from ragrock import DocumentExtractor, ExtractionConfig, LLMConfig, LLMMode
   from ragrock.llm import OpenRouterVisionClient

   client = OpenRouterVisionClient(model="openai/gpt-4o")

   cfg = ExtractionConfig(
       llm=LLMConfig(
           mode=LLMMode.FALLBACK,
           client=client,
       )
   )
   doc = DocumentExtractor(cfg).extract("scanned.pdf")

Choosing which pages go to the LLM
----------------------------------

.. list-table::
   :header-rows: 1
   :widths: 28 72

   * - ``LLMMode``
     - Pages sent
   * - ``OFF``
     - none
   * - ``FALLBACK`` (default)
     - scanned pages whose OCR text is empty or whose OCR confidence is below
       ``confidence_threshold`` (default ``0.75``)
   * - ``ALWAYS_FOR_SCANNED``
     - every page that looked scanned, regardless of OCR confidence
   * - ``ALWAYS``
     - every page, digital ones included

``PDFStrategy.LLM`` behaves like ``ALWAYS``. ``PDFStrategy.NATIVE`` and
``OCR_ONLY`` never call the LLM.

Cost and speed controls
-----------------------

.. code-block:: python

   LLMConfig(
       mode=LLMMode.FALLBACK,
       client=client,
       confidence_threshold=0.75,   # FALLBACK: OCR below this goes to the LLM
       dpi=200,                     # page render resolution sent to the model
       max_pages=20,                # at most 20 LLM pages per document
       max_workers=4,               # parallel LLM calls per document
   )

Pages over ``max_pages`` keep their OCR result, and the document gets a
warning listing them. Pages are rendered in batches of ``2 × max_workers``
so memory stays bounded for long documents.

Deciding between OCR and LLM output
-----------------------------------

The model is asked to end its answer with ``<<CONFIDENCE: 0.xx>>``. ragrock
parses that, lowers it for every ``[illegible]`` mark, and then decides:

.. code-block:: python

   LLMConfig(
       selection="prefer_llm",      # use the LLM unless it is below min_llm_confidence
       # selection="highest_confidence",  # keep whichever of OCR / LLM scored higher
       min_llm_confidence=0.5,
   )

If the LLM result is rejected but the page has OCR or native text, that text
is kept. If there is nothing else, the LLM text is used anyway with a
warning. A model that reports no confidence is assumed to be ``0.80``.

Inspecting LLM pages
--------------------

.. code-block:: python

   for p in doc.pages:
       if p.method.value == "llm":
           print(
               p.page_number,
               p.confidence,
               p.metadata["llm_model"],
               p.metadata["previous_method"],             # what the LLM replaced
               p.metadata.get("agreement_with_previous"), # 0-1 similarity to OCR text
           )

   doc.stats.llm_calls, doc.stats.llm_input_tokens, doc.stats.llm_output_tokens

A low ``agreement_with_previous`` together with a high LLM confidence usually
means OCR was poor. Both low is a page to review by hand.

Custom prompt
-------------

The default prompt (:data:`ragrock.llm.DEFAULT_PROMPT`) asks for faithful
Markdown with tables, LaTeX math, ``[Figure: ...]`` lines and a confidence
line. You can replace it; keep the confidence line so confidence keeps
working:

.. code-block:: python

   from ragrock.llm import DEFAULT_PROMPT

   LLMConfig(client=client, prompt=DEFAULT_PROMPT + "\n- The document is in German; do not translate.")

Your own model with ``CallableVisionClient``
--------------------------------------------

Wrap any function ``(image_png, prompt) -> str`` with
:class:`~ragrock.llm.CallableVisionClient`. The returned string is parsed like
any model output (code fences stripped, confidence extracted):

.. code-block:: python

   from ragrock.llm import CallableVisionClient

   def call_local_model(image_png: bytes, prompt: str) -> str:
       # send to a local server, another SDK, ...
       return my_server.transcribe(image_png, prompt)

   client = CallableVisionClient(call_local_model, model="local-vlm")

This is also how to test LLM handling without paying for calls:

.. code-block:: python

   fake = CallableVisionClient(
       lambda png, prompt: "# Page\n\nTranscribed text.\n<<CONFIDENCE: 0.93>>",
       model="fake",
   )
   cfg = ExtractionConfig(llm=LLMConfig(mode=LLMMode.ALWAYS, client=fake))
   doc = DocumentExtractor(cfg).extract("sample.pdf")
   assert doc.pages[0].method.value == "llm"
   assert doc.pages[0].confidence == 0.93

Or implement the protocol directly for full control over tokens and model
name:

.. code-block:: python

   from ragrock import LLMResult
   from ragrock.llm import parse_llm_output

   class MyClient:
       def transcribe(self, image_png: bytes, prompt: str) -> LLMResult:
           raw, usage = my_sdk_call(image_png, prompt)
           return parse_llm_output(raw, model="my-model",
                                   in_tok=usage.input, out_tok=usage.output)

.. note::

   With ``parallel=True`` or :class:`~ragrock.stage.ParallelExtractStage`, the
   config (and therefore the client) is pickled to worker processes. Most SDK
   clients are not picklable; use thread-based extraction with LLM clients.

Next: :doc:`pdf_04_cleaning`.
