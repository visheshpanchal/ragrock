Evaluation
==========

.. module:: ragrock.evaluation

Per-stage metrics, evaluators, summaries and reporters. Everything on this
page can be imported from :mod:`ragrock.evaluation`. The recording functions
and trace types are defined in :mod:`ragrock.metrics` and re-exported here.
See :doc:`/architecture/evaluation` and :doc:`/tutorials/evaluation`.

.. code-block:: python

   from ragrock.evaluation import (
       record, capture, increment, is_recording, Labeled,      # inside stages / sources
       Evaluator, RunEvaluator, evaluator,                      # scoring
       EvalOptions,                                             # when and how much
       Reporter, LogReporter, MemoryReporter, JsonlReporter,    # where results go
       RunSummary, Trace, replay,
   )

Recording
---------

.. currentmodule:: ragrock.metrics

.. autosummary::
   :nosignatures:

   record
   capture
   increment
   is_recording
   Labeled
   Trace
   StageRecord

.. autofunction:: record
.. autofunction:: capture
.. autofunction:: increment
.. autofunction:: is_recording
.. autoclass:: Labeled
.. autoclass:: Trace
   :members: failed, duration, metric, captured, to_dict, from_dict
.. autoclass:: StageRecord
   :members: ok

Evaluators
----------

.. currentmodule:: ragrock.evaluation

.. autosummary::
   :nosignatures:

   Evaluator
   RunEvaluator
   evaluator
   FunctionEvaluator
   EvaluationStage
   evaluate_trace

.. autoclass:: Evaluator
   :members: evaluate, setup, teardown
.. autoclass:: RunEvaluator
   :members: evaluate
.. autofunction:: evaluator
.. autoclass:: FunctionEvaluator
   :no-members:
.. autoclass:: EvaluationStage
   :no-members:
.. autofunction:: evaluate_trace

Options
-------

.. autosummary::
   :nosignatures:

   EvalOptions

.. autoclass:: EvalOptions
   :members: from_env, coerce, off, with_run_id, tracing, full

.. data:: ENV_MODE
   :value: "RAGROCK_EVAL"

   Environment variable read when neither ``run()`` nor ``Pipeline()`` sets
   ``evaluation``. ``off`` / ``stats`` / ``full``, or ``1`` / ``true`` for
   full mode with evaluation.

.. data:: ENV_SAMPLE
   :value: "RAGROCK_EVAL_SAMPLE"

   Fraction of items to evaluate when the options come from the environment.

Reporters
---------

.. autosummary::
   :nosignatures:

   Reporter
   LogReporter
   MemoryReporter
   JsonlReporter

.. autoclass:: Reporter
   :members: on_start, on_trace, on_summary, close
.. autoclass:: LogReporter
   :no-members:
.. autoclass:: MemoryReporter
   :no-members:
.. autoclass:: JsonlReporter
   :no-members:

Summary
-------

.. autosummary::
   :nosignatures:

   RunSummary
   RunInfo
   StageSummary
   StageInfo
   Stat

.. autoclass:: RunSummary
   :members: run_id, score, table, to_dict
.. autoclass:: RunInfo
   :no-members:
.. autoclass:: StageSummary
   :members: items, mean_time
.. autoclass:: StageInfo
   :no-members:
.. autoclass:: Stat
   :members: mean, to_dict

Replay
------

.. autosummary::
   :nosignatures:

   replay
   areplay
   load_run
   summarize_run

The same from a terminal: :doc:`cli`.

.. autofunction:: replay
.. autofunction:: areplay
.. autofunction:: load_run
.. autofunction:: summarize_run

.. autoclass:: EvalSession
   :no-members:
