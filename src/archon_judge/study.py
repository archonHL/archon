"""Repeat the historical screen on simulated daily markets, using only the caller's data."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from functools import partial
from sys import float_info

import numpy as np

from . import calibrate, fit, market, score

Observer = Callable[[np.ndarray, np.ndarray], tuple[np.ndarray, float]]


def _panel(rule, closes, funding, names):
    """Only BTC keeps its label. The sampled index is a benchmark on every row, including weekends."""
    stamps = calibrate.T0_MS + score.DAY_MS * (1 + np.arange(len(closes)))
    keep = [i for i, name in enumerate(names) if name != 'spx']
    spx = score._ResampledCloses()
    if 'spx' in names:
        spx.update(score._series(stamps, closes[:, names.index('spx')]))
    labels = [market.BTC if names[i] == market.BTC else f'M{i:02d}' for i in keep]
    zeros = np.zeros(len(keep), int)
    # Every simulated market trades at every generated close. Replay 5 uses this
    # clock to keep new allocations to a liquidated component in cash.
    trading = np.ones((len(stamps), len(keep)), bool) if rule.replay else None
    panel = market.Panel(
        labels, stamps, closes[:, keep], funding[:, keep], zeros, np.full(len(keep), len(stamps) - 1),
        zeros.copy(), '1d', 'synthetic', trading=trading, observed=trading,
    )
    return panel, spx


def _daily(doc):
    proc = market.Procedure.from_json(doc)

    def scoped(rule):
        return rule.store or rule.markets or any(scoped(r) for _, r in rule.sleeves)

    if scoped(proc) or proc.interval != '1d' or proc.panel_inputs != ['extra_fee_bps']:
        raise ValueError('this study supplies only daily prices and funding')
    return proc


def control(doc: dict) -> Observer:
    """Use one specified long rule to measure the effect on simulated markets without the index."""
    rule = _daily(doc)
    if (len(rule.grid) != 1 or rule.family not in ('hold', 'breakout', 'sma', 'momentum')
            or rule.sides != 'long' or rule.gates or rule.lag):
        raise ValueError('supply a single daily market rule with direct long exposures')

    def observe(closes, funding):
        panel, _ = _panel(rule, closes, funding, [None] * closes.shape[1])
        base = fit.walk(rule, panel, score.FEE_BPS)
        book, _ = score.daily_log(base['_stamps'], base['_curve'])
        hold, _ = score.daily_log(base['_stamps'], base['_hold'])
        exposure = market.market_exposure(rule, rule.grid[0], panel)
        return book - hold, float(exposure[rule.warm_bars:].mean())

    return observe


def _response(ret, fund, paths, seed, observer, delta, pbar):
    def one(k):
        return observer(*calibrate.generate(np.random.default_rng([seed, k]), ret, fund, calibrate.DAYS, delta, pbar))

    runs = [one(k) for k in range(paths)]
    if any(np.ndim(x) != 1 or not len(x) or not 0 <= share <= 1 for x, share in runs):
        raise ValueError('each control needs daily excess returns and a long share between zero and one')
    excess = np.concatenate([r[0] for r in runs])
    if not np.isfinite(excess).all() or excess.std() == 0:
        raise ValueError('the supplied controls have no usable daily spread')
    return float(excess.mean() / excess.std() * math.sqrt(score.YEAR_DAYS)), float(np.mean([r[1] for r in runs]))


def run(doc: dict, names: Sequence[str], ret: np.ndarray, fund: np.ndarray, *, desks: int, seed: int,
        paths: int, sharpes: Sequence[float] = (), observer: Observer | None = None) -> dict:
    """Run a baseline and each specified effect. Pair each day's log moves with funding for that day."""
    proc = _daily(doc)
    if isinstance(names, str) or any(not isinstance(a, np.ndarray) or np.ma.is_masked(a) for a in (ret, fund)):
        raise ValueError('supply market names and two complete arrays')
    if (ret.ndim != 2 or fund.shape != ret.shape or not len(ret) or len(names) != ret.shape[1]
            or any(a.dtype.kind not in 'iuf' or not np.isfinite(a).all() for a in (ret, fund))):
        raise ValueError('provide paired, finite daily returns and funding')
    if any(type(v) is not int or v < 1 for v in (desks, paths)) or type(seed) is not int or seed < 0:
        raise ValueError('positive simulation counts and a nonnegative integer seed are required')
    targets = tuple(sharpes)
    if any(type(s) not in (int, float) and not isinstance(s, np.floating)
           or not -float_info.max <= s <= float_info.max for s in targets):
        raise ValueError('a finite calibration target is required')
    if targets and desks > 10_000:
        raise ValueError('the seed ranges for two levels would overlap')
    if targets and not callable(observer):
        raise ValueError('planted levels require a caller-supplied control')
    labels = list(names)
    markets = [j for j, n in enumerate(labels) if n != 'spx']
    if not markets or not all(isinstance(n, str) and n for n in labels) or len(set(labels)) != len(labels):
        raise ValueError('ambiguous market columns')
    if 'spx' in labels and fund[:, labels.index('spx')].any():
        raise ValueError('the benchmark must have zero funding')
    planted = np.array([n != 'spx' for n in labels])

    def tune(target, start):
        response = partial(_response, ret[:, markets], fund[:, markets], paths, start, observer)
        return calibrate.solve(float(target), response)

    def simulate(start, delta, share):
        prices, funding = calibrate.generate(np.random.default_rng(start), ret, fund, calibrate.DAYS, delta, share, planted)
        panel, spx = _panel(proc, prices, funding, labels)
        levels = [fit.walk(proc, panel, fee) for fee in (score.FEE_BPS, score.STRESS_FEE_BPS)]
        v = score.screen(*levels, 1, btc=score.btc_closes(panel), spx=spx, has_btc=market.BTC in panel.names)
        return calibrate.observation(start, v['levels'], v['r1'], v['s2'], calibrate.independent_bets(v['daily_book']))

    def play(seeds, delta, share):
        return [simulate(k, delta, share) for k in seeds]

    try:
        with np.errstate(over='raise', invalid='raise', divide='raise'):
            levels = calibrate.experiments(desks, seed, targets, tune, play)
            drift = float(ret.mean() * score.YEAR_DAYS)
    except FloatingPointError as exc:
        raise ValueError('the simulation exceeded the numerical range') from exc
    return dict(standard_version=score.STANDARD_VERSION, procedure=proc.to_json(), procedure_hash=proc.hash,
                markets=len(markets), source_days=len(ret), days=calibrate.DAYS, drift_per_year=drift, levels=levels)
