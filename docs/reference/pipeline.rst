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

   .. attribute:: evaluators
      :type: list[ragrock.evaluation.Evaluator]

      Item evaluators, run only when evaluation is on for a run.

   .. attribute:: run_evaluators
      :type: list[ragrock.evaluation.RunEvaluator]

      Run evaluators, run once at the end of an evaluated run.

   .. attribute:: reporters
      :type: list[ragrock.evaluation.Reporter]

      Where traces and the summary go. Defaults to ``[LogReporter()]``.

   .. attribute:: evaluation
      :type: ragrock.evaluation.EvalOptions | None

      Default options for every run; ``None`` falls back to ``RAGROCK_EVAL``.

   .. attribute:: last_summary
      :type: ragrock.evaluation.RunSummary | None

      Summary of the last traced run that finished normally, else ``None``.
      See :doc:`evaluation`.
