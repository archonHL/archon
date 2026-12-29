"""Trend calculations with an explicit starting bar."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np

from ._breakout import RuleError, sma_bounds


FAMILIES = ('sma', 'momentum', 'cross')


@dataclass(frozen=True)
class Decision:
    exposure: float
    reason: str
    level: float | None

    @property
    def long(self) -> bool:
        return self.exposure > 0


def _sma(closes: Sequence[float], i: int, n: int) -> float:
    return sum(closes[i - n + 1:i + 1]) / n


def _check(closes: Sequence[float], i: int, need: int) -> None:
    if i < 0 or i >= len(closes):
        raise RuleError(f'bar {i} is outside the {len(closes)} closes supplied')
    if i + 1 < need + 1:
        raise RuleError(f'bar {i} has {i + 1} closes, fewer than the {need + 1} the rule needs')


def decide(family: str, params: dict, closes: Sequence[float], i: int) -> Decision:
    """Exposure to hold from the close of bar ``i``. Stateless: no holding flag."""
    close = closes[i]
    if family == 'sma':
        n = int(params['n'])
        _check(closes, i, n)
        level = _sma(closes, i, n)
        long = close > level
        return Decision(float(long), f'close {close:.8g} {"above" if long else "below"} SMA({n}) {level:.8g}', level)
    if family == 'momentum':
        n = int(params['n'])
        _check(closes, i, n)
        level = closes[i - n]
        long = close > level
        return Decision(float(long), f'close {close:.8g} {"above" if long else "below"} the close {n} bars ago, {level:.8g}', level)
    if family == 'cross':
        fast, slow = int(params['fast']), int(params['slow'])
        if fast >= slow:
            raise RuleError('the fast average must be shorter than the slow one')
        _check(closes, i, slow)
        f, s = _sma(closes, i, fast), _sma(closes, i, slow)
        long = f > s
        return Decision(float(long), f'SMA({fast}) {f:.8g} {"above" if long else "below"} SMA({slow}) {s:.8g}', s)
    raise RuleError(f'unknown rule family {family!r}')


def exposure_path(family: str, params: dict, closes: Sequence[float], *,
                  start: int, as_array: bool = False) -> list[float] | np.ndarray:
    """Exposure for every bar from ``start`` to the last close: ``decide`` on each. Deterministic.

    The averages come as arrays (``breakout.sma_bounds``). Where the two sides of a comparison are within their
    bounds of each other, or a window holds no number, the bar is ``decide`` itself on its closes as floats, as a
    list of closes gives them, so every decision is the scalar rule's."""
    if start >= len(closes):
        return np.empty(0) if as_array else []
    if family == 'cross' and int(params['fast']) >= int(params['slow']):
        raise RuleError('the fast average must be shorter than the slow one')
    if family not in FAMILIES:
        raise RuleError(f'unknown rule family {family!r}')
    n = int(params['slow' if family == 'cross' else 'n'])
    _check(closes, start, n)
    c = np.asarray(closes, dtype=float)
    if family == 'momentum':
        path = (c[start:] > c[start - n:len(c) - n]).astype(float)
        return path if as_array else path.tolist()
    level, bound = sma_bounds(c, start, n)
    if family == 'sma':
        value, slack = c[start:], bound
    else:
        value, fast = sma_bounds(c, start, int(params['fast']))
        slack = bound + fast
    with np.errstate(invalid='ignore'):  # a window with an infinity: the scalar rule decides it
        sure = np.abs(value - level) > slack
    path = (value > level).astype(float)
    for k in np.flatnonzero(~sure):
        path[k] = decide(family, params, c[start + k - n:start + k + 1].tolist(), n).exposure
    return path if as_array else path.tolist()
