"""The standard a strategy must meet to be listed, as pure functions.

A strategy is one procedure, written down and hashed before it runs: a signal, a grid of up to
``MAX_CELLS`` parameter settings fixed in advance, how each test window's setting is picked from
the windows before it, and how the book is built. It counts as one trial however many settings
its grid holds, because the settings are chosen inside the walk-forward on earlier prices only.

The walk-forward expands. Six-month windows start on 1 January and 1 July (UTC); the first test
window starts at least ``FIT_DAYS`` after the first window, and each test window trades the setting
that scored best on every window before it. The test windows chain into one curve, charged
``FEE_BPS`` a side and the funding each position paid or received, and again at ``STRESS_FEE_BPS``.

R1 asks that curve to beat the daily-rebalanced equal mix of Bitcoin, the S&P 500 and cash, bought at its first
test bar with no costs, and cash on return, and to fall no more than ``MIX_FALL`` times as far as the mix, at both
costs. S2 asks its alpha over cash, Bitcoin and the S&P 500, the intercept of its daily log return less cash
regressed on theirs less cash, to be above zero with a p-value under the Sidak cut for the procedures tried on the
store, ``neff``. A verdict is Proven exactly when both pass. Verdicts judged before 2026-11-21 were held to R1
against holding the same markets (``r1_hold``) and to the probabilistic Sharpe of the daily excess over it
(``psr_p``), as the record keeps them. The Early tier and its evidence floor are in
docs/standard.md, "Listing".
"""
from __future__ import annotations

import math
from statistics import NormalDist
from typing import Mapping, Sequence

FEE_BPS = 5.5
STRESS_FEE_BPS = 8.5
FIT_DAYS = 365
FWER = 0.05
MAX_CELLS = 100
CASH_PCT_YEAR = 4.0
YEAR_DAYS = 365.25
CASH_DAY = math.log(1 + CASH_PCT_YEAR / 100) / YEAR_DAYS
MIX_FALL = 1.5


def sidak(neff: int) -> float:
    """The p-value S2 must fall below once ``neff`` procedures have been tried on a store.

    Over ``neff`` independent procedures with no edge, the chance that any one passes is ``FWER``.
    """
    if not isinstance(neff, int) or isinstance(neff, bool) or neff < 1:
        raise ValueError('neff counts at least the procedure being judged')
    return 1 - (1 - FWER) ** (1 / neff)


def psr_p(excess: Sequence[float]) -> float:
    """One-sided p-value that the true Sharpe of ``excess`` is not above zero (Bailey and Lopez de Prado).

    The Sharpe's standard error is adjusted for the sample's skew and kurtosis. A series with
    fewer than three points or no spread proves nothing and returns 1.
    """
    n = len(excess)
    if n < 3 or max(excess) == min(excess):
        return 1.0
    mean = math.fsum(excess) / n
    sd = math.sqrt(math.fsum((x - mean) ** 2 for x in excess) / n)
    sr = mean / sd
    skew = math.fsum(((x - mean) / sd) ** 3 for x in excess) / n
    kurt = math.fsum(((x - mean) / sd) ** 4 for x in excess) / n
    spread = 1 - skew * sr + (kurt - 1) / 4 * sr * sr
    z = sr * math.sqrt(n - 1) / math.sqrt(spread) if spread > 0 else 0.0
    return 1 - NormalDist().cdf(z)


def nw_lags(n: int) -> int:
    """Newey and West's lag count for ``n`` daily returns: 6 lags at 680 days."""
    return int(4 * (n / 100) ** (2 / 9))


def _inverse(m: list[list[float]]) -> list[list[float]]:
    """The inverse of a small square matrix, by Gauss-Jordan elimination with partial pivoting."""
    k = len(m)
    a = [list(row) + [float(i == j) for j in range(k)] for i, row in enumerate(m)]
    for c in range(k):
        pivot = max(range(c, k), key=lambda r: abs(a[r][c]))
        a[c], a[pivot] = a[pivot], a[c]
        top = a[c][c]
        a[c] = [v / top for v in a[c]]
        for r in range(k):
            if r != c:
                f = a[r][c]
                a[r] = [v - f * w for v, w in zip(a[r], a[c])]
    return [row[k:] for row in a]


def alpha_p(book: Sequence[float], factors: Sequence[Sequence[float]]) -> float:
    """S2 since 2026-11-21: the one-sided p-value that a book's alpha over cash and ``factors`` (Bitcoin's and the
    S&P 500's daily log returns over the same days) is not above zero.

    The book's daily log return less cash is regressed on each factor's less cash; the intercept is the alpha. Its
    standard error is the larger of Newey and West's (Bartlett weights, ``nw_lags``) and the iid one. A book short of
    a day more than its regressors, or a book or factor with no spread, proves nothing and returns 1.
    """
    n, k = len(book), len(factors) + 1
    if n <= k + 1 or max(book) == min(book) or any(max(f) == min(f) for f in factors):
        return 1.0
    y = [b - CASH_DAY for b in book]
    rows = [[1.0, *(f[i] - CASH_DAY for f in factors)] for i in range(n)]
    inv = _inverse([[math.fsum(r[a] * r[b] for r in rows) for b in range(k)] for a in range(k)])
    coef = [math.fsum(inv[a][b] * math.fsum(r[b] * v for r, v in zip(rows, y)) for b in range(k)) for a in range(k)]
    e = [v - math.fsum(c * x for c, x in zip(coef, r)) for r, v in zip(rows, y)]
    z = [res * math.fsum(w * x for w, x in zip(inv[0], r)) for r, res in zip(rows, e)]  # each day's part of the error
    lags = nw_lags(n)
    nw = math.fsum(v * v for v in z) + 2 * math.fsum(
        (1 - lag / (lags + 1)) * math.fsum(z[i] * z[i - lag] for i in range(lag, n)) for lag in range(1, lags + 1))
    iid = math.fsum(r * r for r in e) / (n - k) * inv[0][0]
    se = math.sqrt(max(nw, iid))
    return 1 - NormalDist().cdf(coef[0] / se if se > 0 else 0.0)


def return_pct(curve: Sequence[float]) -> float:
    return (curve[-1] / curve[0] - 1) * 100


def drawdown_pct(curve: Sequence[float]) -> float:
    """The deepest fall from a running high, in percent: 0 or negative."""
    top, worst = curve[0], 0.0
    for value in curve:
        top = max(top, value)
        worst = min(worst, (value / top - 1) * 100)
    return worst


def beats_hold(level: Mapping) -> bool:
    """R1 at one cost until 2026-11-21: more return than the hold AND a shallower worst fall."""
    hold = level['hold']
    return level['return_pct'] > hold['return_pct'] and level['drawdown_pct'] > hold['drawdown_pct']


def r1_hold(levels: Mapping[str, Mapping]) -> bool:
    """R1 until 2026-11-21, on a verdict's cost levels keyed by fee as text: it beats holding at both costs."""
    return all(beats_hold(levels[str(fee)]) for fee in (FEE_BPS, STRESS_FEE_BPS))


def r1(levels: Mapping[str, Mapping], mix: Mapping) -> bool:
    """R1 on a verdict's cost levels: at both costs its return beats the mix's (``{'return_pct', 'drawdown_pct'}``)
    and cash's over its span, and its worst fall is no deeper than ``MIX_FALL`` times the mix's."""
    return all(lv['return_pct'] > mix['return_pct'] and lv['return_pct'] > lv['cash_return_pct']
               and lv['drawdown_pct'] >= MIX_FALL * mix['drawdown_pct']
               for lv in (levels[str(FEE_BPS)], levels[str(STRESS_FEE_BPS)]))


def mix(btc: Sequence[float], spx: Sequence[float]) -> dict:
    """The daily-rebalanced equal mix of Bitcoin, the S&P 500 and cash over these daily log returns, bought at the
    first day with no costs: its return and worst fall in percent."""
    curve = [1.0]
    for b, x in zip(btc, spx):
        curve.append(curve[-1] * (math.exp(b) + math.exp(x) + math.exp(CASH_DAY)) / 3)
    return {'return_pct': return_pct(curve), 'drawdown_pct': drawdown_pct(curve)}


def proven(levels: Mapping[str, Mapping], book: Sequence[float], btc: Sequence[float], spx: Sequence[float],
           neff: int) -> bool:
    """Whether a verdict is Proven: R1 at both costs and S2 below the Sidak cut for ``neff``."""
    return r1(levels, mix(btc, spx)) and alpha_p(book, [btc, spx]) < sidak(neff)
