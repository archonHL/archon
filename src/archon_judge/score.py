"""The numerical screen on aligned daily returns and both cost levels."""
from __future__ import annotations

import math
import statistics as st
from datetime import datetime, timezone
from statistics import NormalDist
from typing import Sequence

import numpy as np

from .standard import CASH_DAY, CASH_PCT_YEAR, FEE_BPS, FWER, MIX_FALL, STRESS_FEE_BPS, YEAR_DAYS
from .windows import DAY_MS

NORMAL = NormalDist()

STANDARD_VERSION = 3


def sharpe(returns: Sequence[float]) -> float:
    sd = st.pstdev(returns)
    return st.fmean(returns) / sd if sd > 0 else 0.0


def beats_benchmark(sr: float, benchmark: float, n: int, skew: float, kurt: float) -> float:
    """Probability a Sharpe of ``sr`` over ``n`` observations with this skew and kurtosis beats ``benchmark``."""
    spread = 1 - skew * sr + (kurt - 1) / 4 * sr * sr
    z = (sr - benchmark) * math.sqrt(n - 1) / math.sqrt(spread) if spread > 0 else 0.0
    return NORMAL.cdf(z)


def _count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def return_pct(curve) -> float:
    return float((curve[-1] / curve[0] - 1) * 100)


def drawdown_pct(curve) -> float:
    # The scalar loop in portfolio.drawdown costs about 1 ms on
    # one 4h half-year, which the scoring runs for every cell and window (measured 2026-11-04).
    c = np.asarray(curve)
    return float((c / np.maximum.accumulate(c) - 1).min() * 100)


def chain(segments) -> np.ndarray:
    out, level = [1.0], 1.0
    for s in segments:
        out += list(level * np.asarray(s)[1:])
        level *= s[-1]
    return np.array(out)


def daily_log(stamps: np.ndarray, curve: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Log returns between successive UTC midnights of a curve marked at ``stamps``, and the days they end on."""
    at = stamps % DAY_MS == 0
    # A curve that reached zero has lost everything; the floor keeps that day finite and hugely negative.
    v = np.log(np.maximum(curve[at], 1e-12))
    return np.diff(v), stamps[at][1:]


def psr_p(x: Sequence[float]) -> float:
    """One-sided p-value that the true Sharpe of ``x`` is not above zero (Bailey and Lopez de Prado's PSR(0)).

    The Sharpe's standard error is adjusted for the sample's skew and (non-excess) kurtosis.
    A series with no spread proves nothing and returns 1.
    """
    x = np.asarray(x, dtype=float)
    if len(x) < 3 or np.ptp(x) == 0:
        return 1.0
    sd = float(np.std(x))
    sr = float(np.mean(x)) / sd
    z = (x - x.mean()) / sd
    return 1 - beats_benchmark(sr, 0.0, len(x), float((z ** 3).mean()), float((z ** 4).mean()))


def nw_lags(n: int) -> int:
    """Newey and West's lag rule for ``n`` daily returns, ``floor(4 * (n / 100) ** (2 / 9))``: 6 lags at 680 days."""
    return int(4 * (n / 100) ** (2 / 9))


def alpha_p(book: Sequence[float], factors: Sequence[Sequence[float]]) -> dict:
    """S2's test: the one-sided p-value that the book's alpha over cash and ``factors`` (BTC's and the S&P 500's daily
    log returns over the same days) is not above zero.

    Convert the stored logs to simple returns, where a fixed mix is linear. Regress the book less cash on each
    factor less cash (``CASH_PCT_YEAR``); the intercept is the alpha and the slopes its betas. Its standard error
    is the larger of Newey and West's (Bartlett weights,
    ``nw_lags``) and the ordinary iid one, so serial dependence can widen it and never narrow it. A book short of a
    day more than its regressors, or a book or factor with no spread, proves nothing and returns p 1."""
    cash = math.expm1(CASH_DAY)
    y = np.expm1(book, dtype=float) - cash
    F = np.column_stack([np.expm1(f, dtype=float) - cash for f in factors])
    return _alpha_regression(y, F)


def _alpha_regression(y: np.ndarray, F: np.ndarray) -> dict:
    """Intercept and one-sided test on returns already net of cash."""
    n, k, lags = len(y), F.shape[1] + 1, nw_lags(len(y))
    if n <= k + 1 or np.ptp(y) == 0 or (np.ptp(F, axis=0) == 0).any():
        return {'p': 1.0, 'alpha': None, 'betas': None, 't': None, 'lags': lags}
    X = np.column_stack([np.ones(n), F])
    inv = np.linalg.inv(X.T @ X)
    coef = inv @ X.T @ y
    e = y - X @ coef
    # If the factors explain the book to rounding error, there is no residual variation to test.
    rss = float(e @ e)
    if rss <= 1e-18 * float(y @ y):
        return {'p': 1.0, 'alpha': float(coef[0]), 'betas': coef[1:].tolist(), 't': None, 'lags': lags}
    u = X * e[:, None]
    S = u.T @ u
    for lag in range(1, lags + 1):
        G = u[lag:].T @ u[:-lag]
        S += (1 - lag / (lags + 1)) * (G + G.T)
    se = math.sqrt(max((inv @ S @ inv)[0, 0], rss / (n - k) * inv[0, 0]))
    t = float(coef[0] / se) if se > 0 else 0.0
    return {'p': 1 - NORMAL.cdf(t), 'alpha': float(coef[0]), 'betas': [float(b) for b in coef[1:]], 't': t,
            'lags': lags}


def benchmark_steps(btc: np.ndarray, spx: np.ndarray) -> dict[str, np.ndarray]:
    """The daily log returns of what a verdict is judged against: the daily-rebalanced equal mix of BTC, the S&P 500
    and cash, and each of the three alone."""
    cash = np.full(len(btc), CASH_DAY)
    return {'mix': np.log((np.exp(btc) + np.exp(spx) + np.exp(cash)) / 3), 'btc': btc, 'spx': spx, 'cash': cash}


def benchmarks(btc: np.ndarray | None, spx: np.ndarray | None) -> dict | None:
    """What a verdict is judged against over its book's days, bought at its first test bar with no costs: the
    daily-rebalanced equal mix of BTC, the S&P 500 and cash (R1), and each of the three alone, reported beside. None
    without both series."""
    if btc is None or spx is None:
        return None

    def figures(r: np.ndarray) -> dict:
        curve = np.exp(np.concatenate([[0.0], np.cumsum(r)]))
        return {'return_pct': return_pct(curve), 'drawdown_pct': drawdown_pct(curve)}
    return {name: figures(r) for name, r in benchmark_steps(btc, spx).items()}


def r1(levels: dict, bench: dict | None) -> bool:
    """R1 at both costs: the book's return beats the mix's and cash's over its span (``cash_return_pct``), and its
    worst fall is no deeper than ``MIX_FALL`` times the mix's. False without the benchmarks."""
    if bench is None:
        return False
    mix = bench['mix']
    return all(lv['return_pct'] > mix['return_pct'] and lv['return_pct'] > lv['cash_return_pct']
               and lv['drawdown_pct'] >= MIX_FALL * mix['drawdown_pct']
               for lv in (levels[str(FEE_BPS)], levels[str(STRESS_FEE_BPS)]))


def made_money(levels: dict) -> bool:
    """Whether a book returned above 0 at every cost level of a verdict: the gain an Early listing needs."""
    return all(level['return_pct'] > 0 for level in levels.values())


def sidak(neff: int) -> float:
    """The per-procedure cut for a nominal family-wise error rate of ``FWER`` over ``neff`` independent tests."""
    if not _count(neff) or neff < 1:
        raise ValueError('neff counts at least the procedure being judged')
    return 1 - (1 - FWER) ** (1 / neff)


def rule(levels: dict, excess: np.ndarray, book: np.ndarray, btc: np.ndarray | None, spx: np.ndarray | None,
         neff: int) -> dict:
    """R1, S2 against ``neff``, whether the verdict is listable and its benchmarks, from a replay's ``levels`` (a
    verdict's, keyed by fee bps as text), its daily log excess over the hold, its own daily log return and BTC's and
    the S&P 500's over the same days, all at FEE_BPS: what ``STANDARD_VERSION`` fixes on top of the replay.

    R1 (``r1``) reads each cost level's return, worst fall and cash return, so it holds at both costs; the benchmarks
    carry no cost. S2 is ``alpha_p`` of the book's daily returns at FEE_BPS, the only cost a verdict keeps daily.
    Without either series (a store without BTC, feeds without the S&P 500 over the book's days) both fail, so such a
    verdict lists nowhere. ``psr_p`` keeps the name version 1 gave S2's p-value, which every reader of the record
    reads. The excess only gives the excess Sharpe a listing is ranked by. It reads the series as a verdict stores
    them, so a stored body rules again exactly as it was judged."""
    cut, bench = sidak(neff), benchmarks(btc, spx)
    a = (alpha_p(book, [btc, spx]) if bench is not None
         else {'p': 1.0, 'alpha': None, 'betas': None, 't': None, 'lags': nw_lags(len(book))})
    betas = a['betas'] or [None, None]
    s2 = {'psr_p': a['p'], 'alpha_pct_year': None if a['alpha'] is None else a['alpha'] * YEAR_DAYS * 100,
          'beta_btc': betas[0], 'beta_spx': betas[1], 't': a['t'], 'lags': a['lags'],
          'excess_sharpe_annual': sharpe(excess.tolist()) * math.sqrt(YEAR_DAYS), 'days': len(book),
          'neff': neff, 'cut': cut, 'passes': a['p'] < cut}
    passed = r1(levels, bench)
    return {'r1': passed, 's2': s2, 'listable': passed and s2['passes'], 'benchmarks': bench}


def utc(ms) -> str:
    return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).strftime('%Y-%m-%dT%H:%MZ')
