"""Archon's judge: the rules it scores trading strategies by, and the verifier of the record.

``panel.verify`` checks a trial's prices against its closing line.
``book.replay`` follows a portfolio from one close to the next. ``returns.judge`` judges a strategy from its daily returns.
``luck.run`` shows what a thousand coin flips can look like. ``standard`` holds the rules and
``record`` checks a copy of the record. With NumPy, ``study.run`` repeats the screen on simulated markets.
"""

__version__ = '3.55.10'
