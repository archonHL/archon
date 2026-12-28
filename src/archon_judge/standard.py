"""The rules a strategy is judged by, as plain functions.

**One strategy, one try.** A strategy is written down and hashed before it runs: what it does, up to
``MAX_CELLS`` parameter settings fixed in advance, how a setting is picked and how the positions are built.
It counts as one try however many settings it holds, because each pick uses earlier prices only.

**Tested on prices it was never tuned on.** Six-month test windows start on 1 January and 1 July (UTC), the
first at least ``FIT_DAYS`` days after the history begins. Each window trades the setting that did best on
every window before it, and the windows join into one curve. The curve pays ``FEE_BPS`` bps a side and the
funding on what it held, and is run again at ``STRESS_FEE_BPS`` bps a side.

**Beat what you could hold** (R1). At both costs the curve has to return more than an equal mix of Bitcoin,
the S&P 500 and cash, rebalanced daily, and more than cash. Its worst fall can be at most ``MIX_FALL`` times
the mix's.

**More than luck** (S2). Take out what cash, Bitcoin and the S&P 500 explain. What is left has to be above
zero with a p-value under the bar for the number of tries, ``sidak(neff)``. The more that was tried, the
lower the bar, so that the chance of any lucky one passing stays at ``FWER``.

A strategy that passes both is Proven. Verdicts judged before 2026-11-21 were held to R1 against holding the
same markets (``r1_hold``) and to S2 as the probabilistic Sharpe of the daily excess over that (``psr_p``).
The record keeps them that way. docs/standard.md has the rest, including the Early tier.
"""
from __future__ import annotations

import math
from statistics import NormalDist
from typing import Callable, Mapping, Sequence

FEE_BPS = 5.5
STRESS_FEE_BPS = 8.5
SHORTS = {'cap_pct': 5.0, 'squeeze_pct': 50.0, 'min_age_days': 0}
LIQUIDATION = 2.0
FIT_DAYS = 365
FWER = 0.05
MAX_CELLS = 100
CASH_PCT_YEAR = 4.0
YEAR_DAYS = 365.25
CASH_DAY = math.log(1 + CASH_PCT_YEAR / 100) / YEAR_DAYS
MIX_FALL = 1.5


def sidak(neff: int) -> float:
    """The bar: the p-value S2 must fall under after ``neff`` tries.

    Over ``neff`` independent strategies with no edge, the chance that any one gets under it is ``FWER``.
    """
    if not isinstance(neff, int) or isinstance(neff, bool) or neff < 1:
        raise ValueError('the number of tries is a whole number, at least 1')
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
    """More than luck (S2): the one-sided p-value that a book's alpha over cash and ``factors`` is not above zero.

    ``book`` and each factor (Bitcoin, the S&P 500) are daily log returns over the same days. Converted to simple returns,
    the book less cash is regressed on each factor's less cash, and the intercept is the alpha. Its standard error is the larger of
    Newey and West's (Bartlett weights, ``nw_lags``) and the iid one. Fewer than two days more than the regressors, or
    a book or factor that never moves, proves nothing and returns 1. So does a book the factors explain to the last
    digit, where only rounding is left to test.
    """
    return _alpha_test(factors, len(book))(book)


def _alpha_test(factors: Sequence[Sequence[float]], n: int, *, version_2: bool = False) -> Callable[[Sequence[float]], float]:
    """``alpha_p`` for many books of ``n`` days against the same factors: the shared matrix is inverted once."""
    k = len(factors) + 1
    if n <= k + 1 or any(max(f) == min(f) for f in factors):
        return lambda book: 1.0
    # The record stores logs. Only version 2 fitted them directly.
    convert = (lambda r: r) if version_2 else math.expm1
    cash = convert(CASH_DAY)
    rows = [[1.0, *(convert(f[i]) - cash for f in factors)] for i in range(n)]
    inv = _inverse([[math.fsum(r[a] * r[b] for r in rows) for b in range(k)] for a in range(k)])
    lags = nw_lags(n)

    def test(book: Sequence[float]) -> float:
        if max(book) == min(book):
            return 1.0
        y = [convert(b) - cash for b in book]
        xy = [math.fsum(r[b] * v for r, v in zip(rows, y)) for b in range(k)]
        coef = [math.fsum(inv[a][b] * xy[b] for b in range(k)) for a in range(k)]
        e = [v - math.fsum(c * x for c, x in zip(coef, r)) for r, v in zip(rows, y)]
        if not version_2 and math.fsum(r * r for r in e) <= 1e-18 * math.fsum(v * v for v in y):
            return 1.0
        z = [res * math.fsum(w * x for w, x in zip(inv[0], r)) for r, res in zip(rows, e)]  # each day's part of the error
        nw = math.fsum(v * v for v in z) + 2 * math.fsum(
            (1 - lag / (lags + 1)) * math.fsum(z[i] * z[i - lag] for i in range(lag, n)) for lag in range(1, lags + 1))
        iid = math.fsum(r * r for r in e) / (n - k) * inv[0][0]
        se = math.sqrt(max(nw, iid))
        return 1 - NormalDist().cdf(coef[0] / se if se > 0 else 0.0)
    return test


def return_pct(curve: Sequence[float]) -> float:
    return (curve[-1] / curve[0] - 1) * 100


def drawdown_pct(curve: Sequence[float]) -> float:
    """The worst fall from a running high, in percent: 0 or negative."""
    top, worst = curve[0], 0.0
    for value in curve:
        top = max(top, value)
        worst = min(worst, (value / top - 1) * 100)
    return worst


def beats_hold(level: Mapping) -> bool:
    """R1 at one cost until 2026-11-21: more return than holding, and a shallower worst fall."""
    hold = level['hold']
    return level['return_pct'] > hold['return_pct'] and level['drawdown_pct'] > hold['drawdown_pct']


def r1_hold(levels: Mapping[str, Mapping]) -> bool:
    """R1 until 2026-11-21, on a verdict's cost levels keyed by fee as text: it beats holding at both costs."""
    return all(beats_hold(levels[str(fee)]) for fee in (FEE_BPS, STRESS_FEE_BPS))


def r1(levels: Mapping[str, Mapping], mix: Mapping) -> bool:
    """Beat what you could hold (R1): at both costs, more return than the mix (``{'return_pct', 'drawdown_pct'}``) and
    than cash over the same days, and a worst fall at most ``MIX_FALL`` times the mix's."""
    return all(lv['return_pct'] > mix['return_pct'] and lv['return_pct'] > lv['cash_return_pct']
               and lv['drawdown_pct'] >= MIX_FALL * mix['drawdown_pct']
               for lv in (levels[str(FEE_BPS)], levels[str(STRESS_FEE_BPS)]))


def mix(btc: Sequence[float], spx: Sequence[float]) -> dict:
    """What you could hold: an equal mix of Bitcoin, the S&P 500 and cash, rebalanced daily and bought on the first day
    with no costs. Takes daily log returns and gives the mix's return and worst fall in percent."""
    curve = [1.0]
    for b, x in zip(btc, spx):
        curve.append(curve[-1] * (math.exp(b) + math.exp(x) + math.exp(CASH_DAY)) / 3)
    return {'return_pct': return_pct(curve), 'drawdown_pct': drawdown_pct(curve)}


def proven(levels: Mapping[str, Mapping], book: Sequence[float], btc: Sequence[float], spx: Sequence[float],
           neff: int) -> bool:
    """Whether a verdict is Proven: R1 at both costs and S2 under the bar for ``neff`` tries."""
    return r1(levels, mix(btc, spx)) and alpha_p(book, [btc, spx]) < sidak(neff)
