"""The numerical screen on aligned daily returns and both cost levels."""
from __future__ import annotations

import math
import statistics as st
from dataclasses import dataclass, field
from datetime import datetime, timezone
from statistics import NormalDist
from typing import TYPE_CHECKING, Iterator, Sequence

import numpy as np

from ._prices import BTC, StandardError
from .standard import CASH_DAY, FEE_BPS, FWER, MIX_FALL, STRESS_FEE_BPS, YEAR_DAYS
from .windows import DAY_MS

if TYPE_CHECKING:
    from .market import Panel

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


@dataclass
class _Incoming:
    """Marked inventory before a close's trades. Store only the columns the trade changed.

    If one component liquidates, a gate needs the other components' actual balances at the same
    close. Their sizing, fees and funding cannot be inferred from yesterday's net exposure.
    """
    changes: dict[int, tuple[np.ndarray, np.ndarray]] = field(default_factory=dict)
    losses: set[int] = field(default_factory=set)

    def record(self, row: int, before: np.ndarray, after: np.ndarray) -> None:
        if row and (cols := np.flatnonzero(before != after)).size:
            self.changes[row] = cols, before[cols]

    def record_rows(self, rows: np.ndarray, before: np.ndarray, held: np.ndarray) -> None:
        """Store one block of changes after the opening close, in row and market order."""
        changed = before != held[rows]
        # Both selections visit the same cells in row-major order. Keep only changed cells.
        cols = np.flatnonzero(changed)
        cols %= before.shape[1]
        weights = before[changed]
        left = 0
        for row, count in zip(rows.tolist(), changed.sum(axis=1).tolist(), strict=True):
            if count:
                right = left + count
                self.changes[row] = cols[left:right], weights[left:right]
                left = right

    def at(self, row: int, after: np.ndarray) -> np.ndarray:
        if row not in self.changes:
            return after
        cols, values = self.changes[row]
        before = after.copy()
        before[cols] = values
        return before


def equal_inputs(panel: Panel, X: np.ndarray | None, i0: int, i1: int, members: np.ndarray) -> tuple:
    """The executable path, prices and costs shared by the equal book and its trade breakdown.
    A passive holding (X=None) never spends a payout. End marks can differ from new entry prices.
    """
    P, F = panel.close[i0:i1 + 1, members], panel.funding[i0:i1, members]
    missing = np.isnan(P)
    if missing.any():
        P = P[np.maximum.accumulate(np.where(missing, 0, np.arange(len(P))[:, None]), axis=0), np.arange(P.shape[1])]
    end_marks = P[1:]
    # Match the column order of X[:, members]. A different summation order changes issued curve hashes.
    xs = np.ones((i1 - i0 + 1, len(members)), order='F') if X is None else X[:, members]
    paid = None
    if panel.observed is not None:
        live = panel.observed[i0:i1 + 1, members]
        if panel.payouts:
            paid = panel.paid_at[members] - i0
            cols = np.flatnonzero((paid >= 0) & (paid < len(xs)))
            if X is None:
                for k in cols:
                    if paid[k] > 0:
                        xs[paid[k]:, k] = 0.
            # Clear yesterday's holding even if trading never resumes. A fresh print can start a new one.
            closed = cols[~live[paid[cols], cols]]
            reopened = cols[(paid[cols] > 0) & live[paid[cols], cols]]
            if len(reopened):
                end_marks = end_marks.copy()
                for k in reopened:
                    end_marks[paid[k] - 1, k] = panel.payouts[i0 + paid[k]][members[k]]
            live[paid[closed], closed] = True
            xs[paid[closed], closed] = 0.
        if xs.dtype != float or not live.all():
            rows = np.maximum.accumulate(np.where(live, np.arange(len(xs))[:, None] + 1, 0), axis=0)
            xs = np.take_along_axis(np.vstack([np.zeros((1, len(members))), xs]), rows, axis=0)
        if panel.strict:
            for r, x in enumerate(xs[:-1]):
                panel.require_valued(i0 + r, members[x != 0])
    return P, F, xs, paid, end_marks


def _sleeve_values(P: np.ndarray, F: np.ndarray, x: np.ndarray, fee, settled: np.ndarray | None = None,
                   end_marks: np.ndarray | None = None) -> np.ndarray:
    """Each sleeve's value from 1 at the window's first close, for ``equal_book``: ``x`` is the exposure traded from
    every close but the last, ``P`` the closes, ``F`` the funding between them and ``fee`` each sleeve's charge."""
    if end_marks is None:
        end_marks = P[1:]
    ret = end_marks / P[:-1] - 1
    prev = np.vstack([np.zeros((1, x.shape[1])), x[:-1]])
    if settled is not None:
        cols = np.flatnonzero((settled >= 0) & (settled < len(x)))
        prev[settled[cols], cols] = 0.
    step, traded = 1 + x * ret - x * F, np.abs(x - prev)
    if (x < 0).any():
        entry = np.maximum.accumulate(np.where(x != prev, np.arange(len(x))[:, None], 0), axis=0)
        pe = np.take_along_axis(P, entry, axis=0)
        paid = np.vstack([np.zeros((1, x.shape[1])), np.cumsum(P[:-1] * F, axis=0)])  # per unit held from i0
        pe_paid = np.take_along_axis(paid, entry, axis=0)

        def short(P_t, paid_t):  # a short sleeve's value over its value at entry
            return 1 - x * (1 - P_t / pe + (paid_t - pe_paid) / pe)
        now, then = short(P[:-1], paid[:-1]), short(end_marks, paid[1:])
        with np.errstate(invalid='ignore', divide='ignore'):
            step = np.where(x < 0, np.where(now > 0, np.maximum(then, 0.0) / now, 0.0), step)
            # A short closed at boundary t: its notional there over the sleeve's value there.
            back = np.vstack([np.zeros((1, x.shape[1])),
                              np.where(then[:-1] > 0, -x[:-1] * P[1:-1] / pe[:-1] / then[:-1], 0.0)])
        traded = np.where((prev < 0) & (x != prev), back + np.abs(x), traded)
    growth = np.maximum((1 - fee * traded) * step, 0.0)
    return np.vstack([np.ones((1, x.shape[1])), np.cumprod(growth, axis=0)])


def equal_book(panel: Panel, X: np.ndarray | None, i0: int, i1: int, members: np.ndarray, fee: float,
            held: np.ndarray | None = None, cap: float = 0.0, *, costs: int | None = None,
            incoming: _Incoming | None = None) -> np.ndarray:
    """1/N of equity per member, each its own sleeve: a fee on every change of exposure, funding on what is held.

    ``X`` holds the exposure from each boundary i0..i1. The sleeves are never rebalanced inside
    the window. A long compounds with the market. A short of exposure ``a`` sells a fixed
    quantity at its entry close ``e`` and holds it: its sleeve is worth
    ``1 + a * (1 - P[t] / P[e] + funding received / P[e])`` times its value at entry, and is
    wiped out where that reaches zero (a rise of ``1/a`` from entry): 1x isolated margin. A
    position is sized again only when its exposure changes, which is where the fee is charged:
    on the notional opened, and on the notional closed, which for a short is what buying its
    quantity back costs. ``held`` weighs each sleeve at its value before that boundary's fee.

    ``cap`` (a two-sided procedure's ``cap_pct`` over 100) opens no short above that share of the
    book. A sleeve's value drifts from 1/N of the book, so the cap is applied where a short opens:
    its run is scaled so its weight there is the cap. The scale moves only its own sleeve, and
    only from that close on, so one pass in time order settles every run.
    """
    if not len(members):
        return np.ones(i1 - i0 + 1)
    P, F, xs, paid, end_marks = equal_inputs(panel, X, i0, i1, members)
    fees = panel.fees(fee, members, costs, i0)
    values = _sleeve_values(P, F, xs[:-1], fees, paid, end_marks)
    # REPLAY_VERSION leaves a short uncapped at the last close it is given, when it is the book's first.
    if cap and ((xs[:-1] if panel.trading is None else xs) < 0).any():
        # A cap at t changes the following interval, never a sleeve's value at t.
        # Sum in the original market order, after every earlier cap has settled.
        for t, row in enumerate(xs):
            shorts, = (row < 0).nonzero()
            if not len(shorts) or (total := values[t].sum()) <= 0:
                continue
            within = row[shorts] * values[t, shorts] / total >= -cap * (1 + 1e-12)
            for k in shorts[~within]:
                if t and row[k] == xs[t - 1, k] and (paid is None or t != paid[k]):
                    continue
                end = t + 1 + int(np.argmax(np.append(xs[t + 1:, k] != row[k], True)))
                if paid is not None and t < paid[k] < end:
                    end = paid[k]
                xs[t:end, k] *= cap / -(row[k] * values[t, k] / total)
                values[:, k] = _sleeve_values(P[:, [k]], F[:, [k]], xs[:-1, [k]],
                                              fees if np.ndim(fees) == 0 else fees[[k]],
                                              None if paid is None else paid[[k]], end_marks[:, [k]])[:, 0]
    if held is not None:
        notional = xs * values
        if paid is not None:
            cols = np.flatnonzero((paid > 0) & (paid < len(xs)))
        if (xs < 0).any():  # a short's quantity is fixed at entry, so its notional moves with the price
            changed = xs != np.vstack([np.zeros((1, len(members))), xs[:-1]])
            if paid is not None:
                changed[paid[cols], cols] = True
            at = np.maximum.accumulate(np.where(changed, np.arange(len(xs))[:, None], 0), axis=0)
            notional = np.where(xs < 0, xs * np.take_along_axis(values, at, axis=0) * P
                                / np.take_along_axis(P, at, axis=0), notional)
        total = values.sum(axis=1, keepdims=True)
        held[:] = np.divide(np.where(values > 0, notional, 0.0), total, out=np.zeros_like(notional), where=total > 0)
        if incoming is not None:
            incoming.losses.update(np.flatnonzero(((values[:-1] > 0) & (values[1:] == 0)).any(axis=1)) + 1)
            moves = (xs[1:] != xs[:-1]).any(axis=1)
            if paid is not None:
                moves[paid[cols] - 1] = True
            r = np.flatnonzero(moves & (total[1:, 0] > 0)) + 1
            # Bound the temporary matrices to 8,192 cells or one whole close.
            block = max(1, 8192 // len(members))
            for start in range(0, len(r), block):
                rows = r[start:start + block]
                # A surviving long follows its sleeve. A short keeps its entry quantity.
                before = np.where(xs[rows - 1] < 0, notional[rows - 1] * P[rows] / P[rows - 1],
                                  xs[rows - 1] * values[rows])
                if paid is not None:
                    before[paid[None, :] == rows[:, None]] = 0
                before = np.where(values[rows] > 0, before, 0.) / total[rows]
                incoming.record_rows(rows, before, held)
    return values.mean(axis=1)


def passive_hold(panel: Panel, a: int, b: int, owned: np.ndarray, fee: float, costs: int) -> np.ndarray:
    """Buy once. A market paid out during the holding period leaves its proceeds in cash."""
    return equal_book(panel, None, a, b, owned, fee, costs=costs)


def hold_chain(panel: Panel, spans: list, fee: float, costs: int, curves: list | None = None,
               *, unresolved: list | None = None) -> np.ndarray:
    """A passive control can wait for the next scheduled rebalance. It cannot sell a missing market.

    Span entries are (first row, last row, markets bought). Only merge spans where the prior hold
    cannot be sold at the boundary. Reuse the individual curves wherever they are still valid.
    """
    periods = []
    for i, (a, b, owned) in enumerate(spans):
        if periods and panel.trading is not None and len(panel.unpriced(periods[-1][0], a, periods[-1][2])):
            start, _, kept, _ = periods[-1]
            periods[-1] = start, b, kept, None
        else:
            periods.append((a, b, owned, None if curves is None else curves[i]))
    if unresolved is not None and periods:
        unresolved.extend(panel.names[j] for j in panel.unpriced(*periods[-1][:3]))
    return chain([curve if curve is not None else passive_hold(panel, a, b, owned, fee, costs)
                  for a, b, owned, curve in periods])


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


class BenchmarkUnavailable(StandardError):
    """A counted comparison that needs more data or the original replay before it can produce a verdict."""


SPX = 'spx'


def btc_closes(panel: Panel) -> dict[int, float]:
    """BTC's close at each UTC midnight of the panel while it trades, by day (ms). Empty for a store without BTC."""
    if BTC not in panel.names:
        return {}
    j = panel.names.index(BTC)
    c = panel.close[:, j]
    at = (panel.grid % DAY_MS == 0) & ~np.isnan(c)
    if panel.observed is not None:
        at &= panel.observed[:, j]
    return {int(d): float(v) for d, v in zip(panel.grid[at], c[at])}


class _ResampledCloses(dict[int, float]):
    """The calibration experiment assigns a fresh sample to every boundary, including holidays."""


def _starts(days: Sequence[int]) -> list[int]:
    """Where each of a book's ``days`` starts: the day before the first, then the previous day."""
    ends = [int(d) for d in days]
    return [ends[0] - DAY_MS, *ends[:-1]] if ends else []


def btc_returns(days: Sequence[int], closes: dict[int, float]) -> np.ndarray | None:
    """BTC's daily log return over each of a book's ``days``: from the day before (or the previous day of a book whose
    days skip one) to that day's close. None when ``closes`` misses any of them."""
    starts, ends = _starts(days), [int(d) for d in days]
    if not all(d in closes for d in (*starts, *ends)):
        return None
    return np.log(np.array([closes[d] for d in ends]) / np.array([closes[d] for d in starts]))


NYSE_CLOSED = frozenset({
    '2019-01-01', '2019-01-21', '2019-02-18', '2019-04-19', '2019-05-27', '2019-07-04', '2019-09-02', '2019-11-28',
    '2019-12-25', '2020-01-01', '2020-01-20', '2020-02-17', '2020-04-10', '2020-05-25', '2020-07-03', '2020-09-07',
    '2020-11-26', '2020-12-25', '2021-01-01', '2021-01-18', '2021-02-15', '2021-04-02', '2021-05-31', '2021-07-05',
    '2021-09-06', '2021-11-25', '2021-12-24', '2022-01-17', '2022-02-21', '2022-04-15', '2022-05-30', '2022-06-20',
    '2022-07-04', '2022-09-05', '2022-11-24', '2022-12-26', '2023-01-02', '2023-01-16', '2023-02-20', '2023-04-07',
    '2023-05-29', '2023-06-19', '2023-07-04', '2023-09-04', '2023-11-23', '2023-12-25', '2024-01-01', '2024-01-15',
    '2024-02-19', '2024-03-29', '2024-05-27', '2024-06-19', '2024-07-04', '2024-09-02', '2024-11-28', '2024-12-25',
    '2025-01-01', '2025-01-09', '2025-01-20', '2025-02-17', '2025-04-18', '2025-05-26', '2025-06-19', '2025-07-04',
    '2025-09-01', '2025-11-27', '2025-12-25', '2026-01-01', '2026-01-19', '2026-02-16', '2026-04-03', '2026-05-25',
    '2026-06-19', '2026-07-03', '2026-09-07', '2026-11-26', '2026-12-25', '2027-01-01', '2027-01-18', '2027-02-15',
    '2027-03-26', '2027-05-31', '2027-06-18', '2027-07-05', '2027-09-06', '2027-11-25', '2027-12-24',
    '2028-01-17', '2028-02-21', '2028-04-14', '2028-05-29', '2028-06-19', '2028-07-04', '2028-09-04', '2028-11-23',
    '2028-12-25',
})


NYSE_LAST_YEAR = 2028


def nyse_covers(day_ms: int) -> bool:
    """Whether ``NYSE_CLOSED`` reaches the session that ends by the UTC midnight ``day_ms``, so ``last_session``
    can name it."""
    return datetime.fromtimestamp((int(day_ms) - DAY_MS) / 1000, tz=timezone.utc).year <= NYSE_LAST_YEAR


def last_session(day_ms: int) -> int:
    """The stamp of the S&P 500's last close by the UTC midnight ``day_ms``: the latest NYSE session that ended by
    then, weekends and the ``NYSE_CLOSED`` holidays skipped, so a holiday carries the last close as a weekend does.
    Raises ValueError past the calendar (``nyse_covers``)."""
    if not nyse_covers(day_ms):
        raise ValueError(f'the NYSE calendar ends with {NYSE_LAST_YEAR}; extend NYSE_CLOSED to reach {utc(day_ms)}')
    d = int(day_ms) - DAY_MS
    while (at := datetime.fromtimestamp(d / 1000, tz=timezone.utc)).weekday() >= 5 or at.strftime('%Y-%m-%d') in NYSE_CLOSED:
        d -= DAY_MS
    return d + DAY_MS


def _factor_boundaries(days: Sequence[int], opening: int | None = None) -> list[int]:
    """The factor's existing opening and ends, plus the book's first observed midnight when they differ."""
    if not len(days):
        return []
    bounds = [int(days[0]) - DAY_MS, *days]
    if opening is not None and opening != bounds[0]:
        bounds.insert(0, opening)
    return bounds


def _session_closes(boundaries: Sequence[int], closes: dict[int, float]) -> Iterator[tuple[int, float | None]]:
    resampled = isinstance(closes, _ResampledCloses)
    for boundary in boundaries:
        session = int(boundary) if resampled else last_session(int(boundary) // DAY_MS * DAY_MS)
        value = closes.get(session)
        yield session, value if value is not None and math.isfinite(value) and value > 0 else None


def _missing_spx(boundaries: Sequence[int], closes: dict[int, float]) -> int | None:
    """First required NYSE session with no usable close."""
    return next((session for session, value in _session_closes(boundaries, closes) if value is None), None)


def spx_returns(days: Sequence[int], closes: dict[int, float], *, opening: int | None = None) -> np.ndarray | None:
    """The S&P 500's log return over each of a book's ``days``, from the last close stamped by its start to the last
    stamped by its end. Each boundary needs the close of its last NYSE session, including the opening anchor.
    Weekends and holidays share that session; a gap in the book adds no intermediate rebalancing boundary."""
    if not len(days) or not closes:
        return None
    values = [value for _, value in _session_closes(_factor_boundaries(days, opening), closes)]
    if None in values:
        return None
    levels = np.asarray(values[-(len(days) + 1):])
    return np.log(levels[1:] / levels[:-1])


def _book_benchmark_gap(days: Sequence[int], opening: int | None, btc: dict[int, float],
                        spx: dict[int, float]) -> str | None:
    missing = _missing_spx(_factor_boundaries(days, opening), spx)
    if missing is not None:
        return f'the feeds lack a valid S&P 500 session close stamped {utc(missing)} for this book'
    for boundary in _factor_boundaries(days):
        if boundary not in btc:
            return f'BTC has no close at {utc(boundary)} for this book'
    return None


def _book_factors(days: Sequence[int], btc: dict[int, float], spx: dict[int, float], *,
                  has_btc: bool, opening: int | None = None):
    b = btc_returns(days, btc)
    if len(days) and has_btc and b is None:
        # An empty daily BTC factor also represents a store without BTC to the writer. Never emit that ambiguity.
        raise BenchmarkUnavailable(_book_benchmark_gap(days, opening, btc, spx))
    return b, spx_returns(days, spx, opening=opening)


def _series(days, values) -> dict:
    return {} if values is None else {int(d): float(v) for d, v in zip(days, values)}


def screen(base: dict, stress: dict, neff: int, *, btc: dict[int, float], spx: dict[int, float],
           has_btc: bool) -> dict:
    """The numerical verdict on two fitted walks and the benchmark closes known at UTC midnight."""
    stamps = base['_stamps']
    book, days = daily_log(stamps, base['_curve'])
    excess = book - daily_log(stamps, base['_hold'])[0]
    opening = int(stamps[stamps % DAY_MS == 0][0]) if len(days) else None
    btc, spx = _book_factors(days, btc, spx, has_btc=has_btc, opening=opening)
    levels = {str(lv['fee_bps']): {k: v for k, v in lv.items() if not k.startswith('_')} for lv in (base, stress)}
    ex = sorted(r['return_pct'] - r['hold_return_pct'] for r in base['windows'])
    return dict(
        standard_version=STANDARD_VERSION,
        levels=levels, **rule(levels, excess, book, btc, spx, neff),
        disclosure={'window_win_share': float(st.mean(r['beats_both'] for r in base['windows'])),
                    'median_window_excess_pts': st.median(ex),
                    'mean_window_excess_ex_top2_pts': st.mean(ex[:-2] if len(ex) > 2 else ex)},
        daily_excess=_series(days, excess),
        daily_book=_series(days, book), daily_btc=_series(days, btc), daily_spx=_series(days, spx))
