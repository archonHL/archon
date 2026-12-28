"""Block resampling, simulated prices with funding and summaries of repeated tests."""
from __future__ import annotations

import numpy as np

from . import record, score as standard

N_STAR = 30
WARM_DAYS = 60
NEFFS = (1, 10, 30)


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


def rates(rows: list[dict]) -> dict:
    return {'desks': len(rows), 'r1': float(np.mean([r['r1'] for r in rows])),
            'r1_and_gain': float(np.mean([r['r1'] and r['gained'] for r in rows])),
            'early_floor': float(np.mean([r['r1'] and r['gained'] and
                                          record.early_floor(r['days'], r['return_pct'], r['bets'], r['psr_p'])
                                          for r in rows])),
            **{f'listed_neff_{n}': float(np.mean([r['r1'] and r['psr_p'] < standard.sidak(n) for r in rows]))
               for n in NEFFS}}
