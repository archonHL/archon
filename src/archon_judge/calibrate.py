"""Block resampling, simulated prices with funding and summaries of repeated tests."""
from __future__ import annotations

from datetime import datetime, timezone

import numpy as np

from . import record, score as standard

N_STAR = 30
WARM_DAYS = 60
NEFFS = (1, 10, 30)
BET_DAYS = 30


T0_MS = int(datetime(2019, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)


DAYS = 1461            # daily closes 2019-01-02..2023-01-01; first test window opens 2020-07-01


DELTA_STEP = 0.002


BISECTIONS = 4  # delta to within 0.000125


PBAR_TOL = 0.003  # 0.3% of market-days long: under 2%/yr of drift left in the hold at delta 0.016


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
