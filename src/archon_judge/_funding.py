"""Compare timestamped funding with recorded market intervals."""

import numpy as np


HOUR_MS = 3_600_000


SETTLEMENT_DTYPE = np.dtype([('t_ms', np.int64), ('rate', np.float64)])


def settlement_hours(rows: np.ndarray) -> np.ndarray:
    """The venue's effective hour, using the rounding applied by bar_funding."""
    return np.rint(rows['t_ms'] / HOUR_MS).astype(np.int64) * HOUR_MS


HOURLY_FROM_MS = 1_686_186_000_000  # 2023-06-08 01:00 UTC; Hyperliquid settled every 8 hours before


def _payment_bins(grid, times, values):
    """Charge payments in observation order over each interval (start, end]."""
    rates = np.zeros(len(grid))
    bins = np.searchsorted(grid, times, side='left') - 1
    keep = (bins >= 0) & (bins < len(grid) - 1) & np.isfinite(values)
    np.add.at(rates, bins[keep], values[keep])
    return rates, bins, keep


def _hyperliquid_funding(grid, times, values, hour):
    rates, bins, keep = _payment_bins(grid, times, values)
    known = np.zeros(len(grid), dtype=bool)
    before = np.minimum(grid, HOURLY_FROM_MS - hour) // (8 * hour)
    after = np.maximum(0, (grid - HOURLY_FROM_MS) // hour + 1)
    due = np.diff(before + after)
    scheduled = (times >= HOURLY_FROM_MS) | (times % (8 * hour) == 0)
    seen = np.bincount(bins[keep & scheduled], minlength=len(grid) - 1)
    # A duplicate payment cannot make up for a missing one.
    unique = np.r_[True, times[1:] != times[:-1]][:len(times)]
    distinct = np.bincount(bins[keep & scheduled & unique], minlength=len(grid) - 1)
    known[:-1] = (seen == distinct) & (distinct == due)
    return rates, known


def _payments(name, events, grid, trading, first, payout):
    """Verify (left, right] on the payment clock. A forced cash exit ends liability at its actual time."""
    paid = np.searchsorted(grid, payout) if payout is not None else -1
    grid = grid[first:].copy()
    if not isinstance(events, np.ndarray) or events.dtype != SETTLEMENT_DTYPE or events.ndim != 1:
        raise ValueError(f'missing funding evidence for {name}')
    hours = settlement_hours(events)
    inside = (hours > grid[0]) & (hours <= grid[-1])
    times, values = hours[inside], events['rate'][inside]
    if not np.isfinite(values).all() or np.any(np.diff(times) <= 0):
        raise ValueError(f'invalid or repeated funding for {name}')
    if paid > first:
        grid[paid - first] = payout
    rates, known = _hyperliquid_funding(grid, times, values, HOUR_MS)
    if paid >= 0:
        resumed = np.flatnonzero(trading[paid:])
        resume = paid + resumed[0] if len(resumed) else len(trading)
        cash = slice(max(0, paid - first), max(0, resume - first))
        rates[cash], known[cash] = 0., True
    if not known[:-1].all() or not np.isfinite(rates).all():
        raise ValueError(f'incomplete funding for {name}')
    return rates[:-1]
