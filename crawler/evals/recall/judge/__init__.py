"""LLM-as-a-judge for the search-recall evals (spec 007).

Why this exists: spec 005's E1 hit labels and E2 hub set were made by one AI plus a
person's review, and a person cannot read 1,319 more URLs for every query-set change.
Two classifiers from two providers label each recorded URL (``exam_file``, ``hub`` or
``irrelevant``) with a ``high`` or ``low`` confidence. Their labels are recorded without
review only when both agree with high confidence, and only after a benchmark against
the reference labels passed (``benchmark.py``). Everything else goes to a person.

This package replaces ``judge_draft.py``, which judged the *output* of the crawler's
hub step with one model and never wrote a label. Its overload handling lives on in
``classify.py``.
"""

from pathlib import Path

# Where a judge run keeps its files. Ignored by git (``results/crawler/``): a run holds
# page text and the models' answers, which are data, not source.
JUDGE_RESULTS = (
    Path(__file__).resolve().parents[4] / "results" / "crawler" / "evals" / "judge"
)
