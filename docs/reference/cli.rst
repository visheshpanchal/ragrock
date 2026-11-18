Command line
============

Installing ragrock adds a ``ragrock`` command (``python -m ragrock`` works
too). It reads run files written by
:class:`~ragrock.evaluation.JsonlReporter` and never runs a pipeline.

.. code-block:: text

   ragrock show PATH [--json]
   ragrock eval PATH -e SPEC [-e SPEC ...] [-r SPEC ...] [--reporter SPEC ...]
                [-o PATH] [--min-score EVALUATOR.METRIC=N ...]
                [--sample F] [--workers N] [--run-id ID] [--tag KEY=VALUE ...] [--json]

``ragrock show``
----------------

Prints the summary of a saved run: the stage table, recorded metrics and any
saved scores. With ``--json`` it prints the same data as JSON
(:meth:`RunSummary.to_dict() <ragrock.evaluation.RunSummary.to_dict>`).

It also works on files from runs that crashed or were stopped early. Those
files have no summary line, so their summary is rebuilt from the traces and
marked ``extra: {"incomplete": true}``.

``ragrock eval``
----------------

Runs evaluators over the traces of a saved run, the same as
:func:`~ragrock.evaluation.replay`. The run must have been saved with
``mode="full"`` if evaluators read :func:`~ragrock.metrics.capture` data.

.. list-table::
   :header-rows: 1
   :widths: 32 68

   * - Option
     - Meaning
   * - ``-e``, ``--evaluator SPEC``
     - Item evaluator. Repeatable.
   * - ``-r``, ``--run-evaluator SPEC``
     - Run evaluator. Repeatable.
   * - ``--reporter SPEC``
     - Reporter for the new run (dashboard, webhook...). Repeatable.
   * - ``-o``, ``--out PATH``
     - Save the re-scored run: a ``.jsonl`` file, or a directory (the file
       is ``<run-id>.jsonl``).
   * - ``--min-score EVALUATOR.METRIC=N``
     - Fail if the mean score is below ``N``. A missing score also fails.
       Repeatable.
   * - ``--sample F``
     - Fraction of items to evaluate (deterministic per item id).
   * - ``--workers N``
     - Items scored at the same time (default 8).
   * - ``--run-id ID`` / ``--tag KEY=VALUE``
     - Id and tags of the new run. ``replay_of`` is set to the original id.
   * - ``--json``
     - Print the summary as JSON instead of the table.

The summary goes to stdout. Gate results and the ``-o`` path go to stderr,
so ``--json`` output can be piped straight into ``jq``.

Object specs
------------

``SPEC`` is ``module:attribute`` (``mypkg.evals:RecallAtK``) or
``path/to/file.py:attribute`` (``evals.py:RecallAtK``). The current
directory is added to ``sys.path``, so modules next to you import. The
attribute can be:

* **a class**, which is instantiated with no arguments;
* **an instance**, which is used as is;
* **a function with no required arguments**, which is treated as a
  *factory*: it is called once and may return one object or a list. Use a
  factory when an evaluator needs arguments, such as an LLM client;
* **a function** ``fn(item, trace)`` (``--evaluator`` only), which is used as
  an evaluator.

.. code-block:: python

   # mypkg/evals.py
   def make_ragas():
       from ragas.metrics.collections import Faithfulness
       llm = ...                                   # your ragas LLM
       return RagasEvaluator([Faithfulness(llm=llm)])

.. code-block:: bash

   ragrock eval runs/base.jsonl -e mypkg.evals:make_ragas --min-score ragas.faithfulness=0.8

Exit codes
----------

.. list-table::
   :header-rows: 1
   :widths: 15 85

   * - Code
     - Meaning
   * - ``0``
     - Success, and every ``--min-score`` gate passed.
   * - ``1``
     - At least one ``--min-score`` gate failed. Use this to fail a CI job.
   * - ``2``
     - Usage error: bad option, missing or unreadable file, or a spec that
       cannot be imported or built. The message starts with
       ``ragrock: error:``.

.. code-block:: yaml

   # CI: score last night's run and fail the job if quality dropped
   - run: ragrock eval runs/nightly.jsonl -e evals:RecallAtK -e evals:make_ragas
            --min-score RecallAtK.recall=0.85 --min-score ragas.faithfulness=0.8
            -o scored/ --tag commit=$GITHUB_SHA

.. currentmodule:: ragrock.cli

.. autofunction:: main
.. autofunction:: import_attr
.. autofunction:: build
