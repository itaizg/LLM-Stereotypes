"""Search-recall evals (E0–E3): recordings, labels, scorers and the baseline.

Why a package of its own: the recall evals replay recorded network data so a
crawler change can be scored without the network. Keeping them apart from the
live eval in ``crawler/evals/live.py`` keeps replay GPU-free and offline.
"""
