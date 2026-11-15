ragrock
=======

**ragrock** turns PDF, DOCX, HTML and XML files (and any format you register)
into clean Markdown and plain text for retrieval-augmented generation (RAG).

Extraction runs as a chain of **stages** connected by a streaming
:class:`~ragrock.pipeline.Pipeline`. Each stage chooses how it runs: in a
thread, on the event loop, or in a worker process. You can mix the built-in
stages with your own (fetching, chunking, embedding, indexing) in the same
pipeline.

.. code-block:: python

   from ragrock import DocumentExtractor

   doc = DocumentExtractor().extract("report.pdf")
   print(doc.confidence, doc.metadata.page_count)
   print(doc.markdown[:500])

.. grid:: 1 1 2 2
   :gutter: 3

   .. grid-item-card:: Architecture
      :link: architecture/index
      :link-type: doc

      How the pipeline, stages, extractors and registry fit together, and
      how sync, async and parallel stages run.

   .. grid-item-card:: Getting started
      :link: getting_started
      :link-type: doc

      Install ragrock and Tesseract, then extract your first document.

   .. grid-item-card:: Tutorials
      :link: tutorials/index
      :link-type: doc

      A PDF walk-through from one file to a concurrent web pipeline, plus
      adding a new file format.

   .. grid-item-card:: API reference
      :link: reference/index
      :link-type: doc

      Every public class and its public methods.

.. toctree::
   :hidden:
   :maxdepth: 2

   architecture/index
   getting_started
   tutorials/index
   reference/index
