"""Block resampling, simulated prices with funding and summaries of repeated tests."""
from __future__ import annotations

import math
from datetime import datetime, timezone

import numpy as np

from . import record, score as standard, windows as stores

N_STAR = 30
WARM_DAYS = 60
NEFFS = (1, 10, 30)
BET_DAYS = 30


T0_MS = int(datetime(2019, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)


DAYS = 1461            # daily closes 2019-01-02..2023-01-01; first test window opens 2020-07-01


DELTA_STEP = 0.002


BISECTIONS = 4  # delta to within 0.000125


PBAR_TOL = 0.003  # 0.3% of market-days long: under 2%/yr of drift left in the hold at delta 0.016


DRIFT = {'removed': 1, 'kept': 0, 'flipped': 2}  # multiples of each market's mean log return taken out of the source


class IncompleteSPX(ValueError):
    pass


def _historical_spx_returns(marks: np.ndarray, closes: dict[int, float]) -> np.ndarray:
    first_year = int(min(standard.NYSE_CLOSED)[:4])
    earliest = int(datetime(first_year, 1, 1, tzinfo=timezone.utc).timestamp()) * 1000
    if not standard.nyse_covers(int(marks[-1])) or standard.last_session(int(marks[0])) <= earliest:
        raise IncompleteSPX('the historical S&P 500 source span exceeds the supported NYSE calendar')
    sessions = [standard.last_session(int(mark)) for mark in marks]
    levels = []
    for stamp in sessions:
        close = closes.get(stamp)
        if close is None or not math.isfinite(close) or close <= 0:
            raise IncompleteSPX(f'the S&P 500 closes do not cover the source span: '
                                f'no valid close stamped {standard.utc(stamp)}')
        levels.append(close)
    values = np.asarray(levels)
    with np.errstate(over='ignore', under='ignore', divide='ignore'):
        moves = np.log(values[1:] / values[:-1])
    if not np.isfinite(moves).all():
        raise IncompleteSPX('the historical S&P 500 source produced a non-finite return')
    return moves


def _source(panel, since_ms: int, step_ms: int = standard.DAY_MS, drift: str = 'removed',
           spx: dict[int, float] | None = None) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """Log returns and the funding paid over each step, for markets live throughout, and their names.

    Steps run between boundaries ``step_ms`` apart (UTC midnights unless a caller
    asks for another bar width) from ``since_ms`` to the panel's last; a market qualifies when it
    trades and owes funding over every one of them. ``drift`` is what becomes of each market's
    mean log return: ``removed`` (zero mean log return), ``kept`` (the market the source lived through)
    or ``flipped`` (its mirror, a fall for a rise). A desk built on them names BTC as the source does, and the
    S&P 500's ``spx`` closes, when given, are one more column named ``standard.SPX``, its
    drift treated alike, so R1 and S2 judge each desk against the same draw of BTC and the S&P 500.
    """
    masks = (panel.observed, panel.funding_known)
    causal = panel.settlement_sha256 is not None or any(mask is not None for mask in masks)
    if causal:
        shape = (len(panel.grid), len(panel.names))
        if any(not isinstance(mask, np.ndarray) or mask.dtype != bool or mask.shape != shape for mask in masks):
            raise ValueError('the causal source needs price and funding coverage for every bar and market')
        if step_ms <= 0:
            raise ValueError('the causal source grid needs a positive step')
    mid = np.flatnonzero((panel.grid % step_ms == 0) & (panel.grid >= since_ms))
    if len(mid) < 2:
        raise ValueError('the source panel has fewer than two bar boundaries after the start')
    a, b = mid[0], mid[-1]
    eligible = (panel.first <= a) & (panel.funded <= a) & (panel.last >= b)
    if causal:
        width = stores.width_ms(panel.interval)
        if (step_ms % width or panel.grid[a] - since_ms >= step_ms or panel.grid[-1] - panel.grid[b] >= step_ms
                or np.any(np.diff(panel.grid[a:b + 1]) != width)):
            raise ValueError('the causal source grid does not cover every requested step')
        # A causal panel carries stale marks to its end. Funding at row i covers the move to i + 1.
        eligible &= panel.observed[a:b + 1].all(axis=0) & panel.funding_known[a:b].all(axis=0)
    keep = np.flatnonzero(eligible)
    if len(keep) < 2:
        raise ValueError('fewer than two markets trade over the whole source span')
    ret = np.diff(np.log(panel.close[mid][:, keep]), axis=0)
    paid = np.vstack([np.zeros(len(keep)), np.cumsum(panel.funding[:, keep], axis=0)])
    fund, names = paid[mid[1:]] - paid[mid[:-1]], [panel.names[j] for j in keep]
    if spx is not None and (causal or spx):
        marks = panel.grid[mid]
        if causal or step_ms == standard.DAY_MS:
            # The index is stamped at UTC midnight. Include the actual opening even on shorter steps.
            moves = _historical_spx_returns(marks - marks % standard.DAY_MS, spx)
        else:
            moves = standard.spx_returns(marks[1:], spx)
        if moves is None:
            raise ValueError('the S&P 500 closes do not cover the source span')
        ret, fund, names = np.column_stack([ret, moves]), np.column_stack([fund, np.zeros(len(fund))]), [*names, standard.SPX]
    return ret - DRIFT[drift] * ret.mean(axis=0), fund, names


def stationary(rng: np.random.Generator, length: int, rows: int, block: float = 10.0) -> np.ndarray:
    """``length`` row indices drawn from ``rows`` rows in blocks of geometric mean length ``block``, wrapping."""
    restart = rng.random(length) < 1 / block
    restart[0] = True
    starts = rng.integers(0, rows, length)
    seg = np.cumsum(restart) - 1
    began = np.flatnonzero(restart)
    return (starts[began][seg] + np.arange(length) - began[seg]) % rows


def generate(rng: np.random.Generator, ret: np.ndarray, fund: np.ndarray, length: int, delta: float,
             pbar: float, planted: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Closes (length x markets) with the edge planted in the ``planted`` columns (every one by default: the S&P 500's
    column, a benchmark, carries none), and the funding a long pays holding from each close to the next."""
    planted = np.ones(ret.shape[1]) if planted is None else np.asarray(planted, float)
    idx = stationary(rng, length, len(ret))
    eps, f = ret[idx], fund[idx]
    logp = np.zeros((length, ret.shape[1]))
    x = np.zeros(ret.shape[1], dtype=bool)
    for t in range(1, length):
        logp[t] = logp[t - 1] + eps[t] + delta * (x - pbar) * planted
        if delta and t >= WARM_DAYS:
            w = logp[t - N_STAR + 1:t + 1]
            price = np.exp(w) * 100.0
            x = np.where(x, price[-1] >= price.mean(axis=0), price[-1] >= price.max(axis=0))
    # eps[t] moved the close from t-1 to t, so the funding drawn with it is owed by a holding from t-1.
    return np.exp(logp) * 100.0, np.vstack([f[1:], np.zeros((1, ret.shape[1]))])


def solve(sharpe: float, response) -> dict:
    """``delta`` and ``pbar`` for a planted excess Sharpe of ``sharpe``, found on the rising side of the curve.

    The Sharpe is not monotone in delta: stronger planted trends also spread the markets
    apart, which lifts a never-rebalanced hold, and past a peak the hold gains more than the
    rule. So delta climbs in ``DELTA_STEP`` steps until the target is reached and is then
    bisected. A target beyond the peak is never met on the falling side: the result is the
    highest step reached, with ``reached`` false and the Sharpe it measured.
    """
    def at(delta, pbar):
        # pbar must be the long share the planted rule itself produces, or the hold inherits the
        # drift. Fed straight back the share oscillates at large delta, so each step goes halfway.
        for _ in range(10):
            s, share = response(delta, pbar)
            if abs(share - pbar) < PBAR_TOL:
                return s, pbar
            pbar = (pbar + share) / 2
        raise ValueError(f'the planted rule\'s long share does not settle at delta {delta}')
    lo, (s_lo, p_lo) = 0.0, at(0.0, 0.35)
    if s_lo >= sharpe:  # no positive step can bracket a lower target on the rising side
        return {'sharpe': sharpe, 'reached': s_lo == sharpe, 'delta': lo, 'pbar': p_lo, 'measured_sharpe': s_lo}
    while True:
        hi, (s_hi, p_hi) = lo + DELTA_STEP, at(lo + DELTA_STEP, p_lo)
        if s_hi >= sharpe:
            break
        if s_hi <= s_lo:
            return {'sharpe': sharpe, 'reached': False, 'delta': lo, 'pbar': p_lo, 'measured_sharpe': s_lo}
        lo, s_lo, p_lo = hi, s_hi, p_hi
    for _ in range(BISECTIONS):
        mid = (lo + hi) / 2
        s_mid, p_mid = at(mid, p_lo)
        if s_mid >= sharpe:
            hi, s_hi, p_hi = mid, s_mid, p_mid
        else:
            lo, p_lo = mid, p_mid
    return {'sharpe': sharpe, 'reached': True, 'delta': hi, 'pbar': p_hi, 'measured_sharpe': s_hi}


def observation(seed: int, levels: dict, r1: bool, s2: dict, bets: float) -> dict:
    """The higher cost tests the gain. The ordinary cost supplies the daily test and selected settings."""
    stress = levels[str(standard.STRESS_FEE_BPS)]
    return {'seed': seed, 'r1': r1, 'psr_p': s2['psr_p'], 'gained': standard.made_money(levels), 'days': s2['days'],
            'return_pct': stress['return_pct'], 'hold_return_pct': stress['hold']['return_pct'], 'bets': bets,
            'picks': [w['cell'] for w in levels[str(standard.FEE_BPS)]['windows']]}


def rates(rows: list[dict]) -> dict:
    return {'desks': len(rows), 'r1': float(np.mean([r['r1'] for r in rows])),
            'r1_and_gain': float(np.mean([r['r1'] and r['gained'] for r in rows])),
            'early_floor': float(np.mean([r['r1'] and r['gained'] and
                                          record.early_floor(r['days'], r['return_pct'], r['bets'], r['psr_p'])
                                          for r in rows])),
            **{f'listed_neff_{n}': float(np.mean([r['r1'] and r['psr_p'] < standard.sidak(n) for r in rows]))
               for n in NEFFS}}


def experiments(desks: int, seed: int, sharpes, tune, play) -> list[dict]:
    """Run the unplanted level and each requested effect with the same seed schedule on every reader."""
    levels = [{'sharpe': 0.0, 'reached': True, 'delta': 0.0, 'pbar': 0.0}]
    levels.extend(tune(s, seed + 1_000_000 * k) for k, s in enumerate(sharpes, 1))
    for k, level in enumerate(levels):
        first = seed + 10_000 * k
        rows = play(range(first, first + desks), level['delta'], level['pbar'])
        level.update(rates(rows), rows=rows)
    return levels


def independent_bets(book: dict[int, float]) -> float:
    """How many independent bets a daily book's result rests on, whatever the book's shape.

    The book's log return is summed over consecutive ``BET_DAYS`` blocks and the block sizes taken as
    an inverse participation ratio, ``(sum |b|) ** 2 / sum b ** 2``: it equals the block count when
    every block moves the result alike and falls toward 1 when a few blocks carry it. An always
    invested, rebalanced book and a flat-between-trades book are measured the same way.
    """
    blocks: dict[int, float] = {}
    first = min(book, default=0)
    for day, x in book.items():
        key = (day - first) // (BET_DAYS * standard.DAY_MS)
        blocks[key] = blocks.get(key, 0.0) + x
    size = np.abs(np.array(list(blocks.values())))
    return float(size.sum() ** 2 / (size ** 2).sum()) if size.any() else 0.0
