"""Price channels and stops for a registered lookback."""
from __future__ import annotations

from typing import Sequence

import numpy as np


class RuleError(ValueError):
    """The rule was asked for a decision it cannot make honestly."""


def _require_closed(closes: Sequence[float], i: int, n: int) -> None:
    if n < 2:
        raise RuleError('breakout length must be at least 2')
    if i < 0 or i >= len(closes):
        raise RuleError(f'bar {i} is outside the {len(closes)} closes supplied')
    if i + 1 < n:
        raise RuleError(f'bar {i} has {i + 1} closes, fewer than the {n} the channel needs')


def channel_high(closes: Sequence[float], i: int, n: int) -> float:
    """Highest close of the last ``n`` bars, inclusive of bar ``i``."""
    _require_closed(closes, i, n)
    return max(closes[i - n + 1:i + 1])


def stop_level(closes: Sequence[float], i: int, n: int) -> float:
    """SMA(n) at bar ``i``. Falling below it exits."""
    _require_closed(closes, i, n)
    window = closes[i - n + 1:i + 1]
    return sum(window) / n


def exposure_path(closes: Sequence[float], *, n: int,
                  start: int, as_array: bool = False) -> list[float] | np.ndarray:
    """Exposure for every bar from ``start`` to the last close: ``signal_at`` on each, with the holding flag the bar
    before left. Deterministic.

    Whether each close enters or leaves comes as arrays (``triggers``).
    A bar holds when it enters from flat or stays from held: it holds where it both enters and stays, is flat where
    it does neither, keeps the bar before's flag where it only stays, and flips it where it only enters (an SMA
    rounded above the high). So it holds the flag of the last bar that set or cleared it, flipped once per flip
    since."""
    if start < n - 1:
        raise RuleError(f'start {start} is inside the {n}-bar warmup')
    if start >= len(closes):
        return np.empty(0) if as_array else []
    if n < 2:
        raise RuleError('breakout length must be at least 2')
    enter, leave = triggers(np.asarray(closes, dtype=float), start, n)
    stay = ~leave
    decided, flip = enter == stay, enter & leave
    at = np.maximum.accumulate(np.where(decided, np.arange(len(enter)), -1))
    flips = np.cumsum(flip)
    holding = np.where(at >= 0, enter[at] ^ ((flips - flips[at]) % 2 == 1), flips % 2 == 1)
    path = holding.astype(float)
    return path if as_array else path.tolist()


def triggers(c: np.ndarray, start: int, n: int) -> tuple[np.ndarray, np.ndarray]:
    """At every bar from ``start``: is its close at the ``n``-bar high (enter) or below its SMA (leave)?

    Both come as arrays (``channel_highs``, ``sma_bounds``). Where a close is within the bound of its SMA, or a window
    holds no number, both are the scalar levels' (``channel_high``, ``stop_level``) on that window's closes as floats,
    as a list of closes gives them."""
    close = c[start:]
    high = channel_highs(c, start, n)
    sma, bound = sma_bounds(c, start, n)
    enter, leave = close >= high, close < sma
    with np.errstate(invalid='ignore'):  # a window with an infinity: the scalar rule decides it
        unsure = ~(np.abs(close - sma) > bound)
    for k in np.flatnonzero(unsure):
        window = c[start + k - n + 1:start + k + 1].tolist()
        enter[k] = window[-1] >= channel_high(window, n - 1, n)
        leave[k] = window[-1] < stop_level(window, n - 1, n)
    return enter, leave


def channel_highs(closes: np.ndarray, start: int, n: int) -> np.ndarray:
    """``channel_high`` at every bar from ``start``, exact: the closes in blocks of ``n``, each window's high the
    larger of its first block's highest from the window's first bar on and its last block's highest up to its last
    bar, both inside the window."""
    window = closes[start - n + 1:]
    blocks = np.full(-(-len(window) // n) * n, -np.inf)
    blocks[:len(window)] = window
    blocks = blocks.reshape(-1, n)
    ahead = np.maximum.accumulate(blocks, axis=1).ravel()
    behind = np.maximum.accumulate(blocks[:, ::-1], axis=1)[:, ::-1].ravel()
    m = len(window) - n + 1
    return np.maximum(behind[:m], ahead[n - 1:n - 1 + m])


def sma_bounds(closes: np.ndarray, start: int, n: int) -> tuple[np.ndarray, np.ndarray]:
    """SMA(n) of ``closes`` at every bar from ``start``, as differences of running sums, and a bound on how far each
    is from the scalar figure (``stop_level``, ``trend._sma``). NaN where a window holds no number.

    Adding k numbers in any order lands within k - 1 units of roundoff of the sum of their sizes (Higham, Accuracy
    and Stability of Numerical Algorithms, 4.2). A window's sum here is two running sums of at most k closes, and
    ``sum``'s is n of them, so the two are within (2k + n) units of the running sum of sizes; the bound is at least
    five times that, over n. A close further than the bound from an SMA compares with it as with the scalar one,
    and a caller takes the scalar rule for any other."""
    window = closes[start - n + 1:]
    total, size = np.concatenate([[0.0], np.cumsum(window)]), np.cumsum(np.abs(window))[n - 1:]
    terms = np.arange(n, len(window) + 1)
    with np.errstate(invalid='ignore'):  # NaN past an infinity, which no comparison takes as sure
        return (total[n:] - total[:-n]) / n, 8 * (terms + n) * np.finfo(float).eps * size / n
