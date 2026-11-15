Pipeline
========

.. module:: ragrock.pipeline

Streaming engine that runs sync, async and parallel stages concurrently.
See :doc:`/architecture/pipeline` for how it works.

.. autosummary::
   :nosignatures:

   Pipeline
   Pipeline.run
   Pipeline.run_sync
   Pipeline.collect
   Pipeline.collect_sync
   Pipeline.report

.. autoclass:: Pipeline
   :members: run, run_sync, collect, collect_sync, report

   .. attribute:: stages
      :type: list[ragrock.stage.Stage]

      The stages, in execution order.

   .. attribute:: queue_size
      :type: int

      Maximum number of items buffered between two stages.
