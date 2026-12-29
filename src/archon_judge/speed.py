"""Time the published price rules locally. Check every path, including the timed ones."""
from __future__ import annotations

import hashlib
import json
import platform
from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace

import numpy as np

from . import __version__, market
from .market import _path as reference

# Example lengths for the timing fixture, unrelated to the settings of any trial.
RULES = (('breakout', {'n': 17}), ('sma', {'n': 13}), ('momentum', {'n': 23}), ('cross', {'fast': 5, 'slow': 19}))
START = 23


def _fixture():
    # Repeated decimal prices exercise ties. The longer path has both plateaus and reversals.
    yield [0.1] * START + [0.3, 0.1, 0.1, 0.2] * 32
    yield [101.0 + ((i // 7) % 19 if i % 97 < 35 else i * 37 % 43) / 10 for i in range(4096)]
    yield [1.0] * START + [np.nextafter(1.0, 2.0)]


def _cases(markets, fingerprint):
    for i, prices in enumerate(markets):
        values = np.asarray(prices, dtype=np.float64)
        if values.ndim != 1 or not len(values) or not np.isfinite(values).all() or (values <= 0).any():
            raise ValueError(f'market {i} needs a nonempty series of finite positive prices')
        fingerprint.update(len(values).to_bytes(8, 'little'))
        fingerprint.update(values.astype('<f8', copy=False).tobytes())
        for side in (values, -values):
            # Back each view with immutable bytes so a candidate cannot change the next run.
            data = side.tobytes()
            for name, params in RULES:
                yield name, params, data


def _run(function, cases):
    for name, params, data in cases:
        prices = np.frombuffer(data, dtype=np.float64)
        result = np.asarray(function(name, params.copy(), prices, START))
        if result.dtype != np.float64 or result.shape != (max(0, len(prices) - START),):
            raise ValueError(f'{name} needs one float64 per decision')
        yield result.astype('<f8', copy=False).tobytes()


def _time(cases, candidate, repeats, run=_run, baseline=reference):
    expected = list(run(baseline, cases))
    count = sum(map(len, expected)) // 8
    if not count:
        raise ValueError(f'at least one market needs more than {START} prices')

    def check(rows):
        for index, (row, wanted) in enumerate(zip(rows, expected, strict=True)):
            if row != wanted:
                raise ValueError(f'{cases[index][0]} differs on path {index}')

    runs = {'reference': baseline}
    if candidate is not None:
        check(run(candidate, cases))
        runs['candidate'] = candidate
    samples = {key: [] for key in runs}
    for turn in range(repeats):
        for key in (reversed(runs) if turn % 2 else runs):
            begin = perf_counter_ns()
            rows = list(run(runs[key], cases))
            samples[key].append(perf_counter_ns() - begin)
            check(rows)
            del rows
    digest = hashlib.sha256()
    for row in expected:
        digest.update(row)
    return dict(decisions=count, paths=len(cases), output_sha256=digest.hexdigest(),
                wall_ns=samples, median_ns={key: median(times) for key, times in samples.items()})


def _panel_fixture():
    # Staggered listings, a missing close and a reference market between the two others.
    i = np.arange(64)
    close = np.column_stack((90. + i * 7 % 17, 100. + i * 5 % 13, 80. + i * 3 % 11))
    close[:4, 0] = close[-3:, 2] = np.nan
    close[13::17, 0] *= 1.5
    close[24::19, 1] *= 1.75
    close[19::13, 2] *= 1.5
    close[24, 0] = close[23, 0]
    close[40:47, 0] = [90, 90, 100, 120, 114, 115, 120]  # Touch the 5% trail above the moving average.
    traded = np.isfinite(close)
    traded[24, 0] = False
    return SimpleNamespace(interval='1d', names=('A', 'BTC', 'B'), grid=(i + 1) * market.DAY_MS, close=close, first=[4, 0, 0],
                           last=[63, 63, 60], funded=[4, 0, 11], observed=traded, trading=traded)


def panel_reference(proc, params, data):
    """Raw long price signals, before eligibility filters, execution and costs."""
    if proc.family in ('xsmom', 'residual'):
        rule = market.xs_exposure if proc.family == 'xsmom' else market.residual_exposure
        return rule(proc, params, data, 0, len(data.grid) - 1, np.arange(len(data.names)))
    return market.RULES.get(proc.family, market.market_exposure)(proc, params, data)


def _panel_time(panel, candidate, repeats):
    # These examples read aligned closes. Reversing prices cannot stand in for a short burst.
    equal = dict(kind='equal')
    slots = dict(kind='slots', slots=1, rank='strength', rank_days=5)
    inverse = dict(kind='inverse_vol', vol_days=4, rebalance='day')
    # Include sizing, warm-up and replay version in the fingerprint of the timed inputs.
    examples = [('burst', dict(k=1.25, hold=3, z_days=5, trigger=t), equal, 7, 0) for t in ('own', 'btc', 'either')]
    examples.extend([
        ('hold', dict(n=3), equal, 7, 0),
        ('breakout-trail', dict(n=6, trail_pct=5.), equal, 7, 5),
        ('revert', dict(stretch='z', scope='relative', n=6, entry=.75, exit=.25, hold=4), equal, 7, 0),
        ('xsmom', dict(days=5, top=1, gate_days=0), slots, 7, 5),
        ('flush', dict(bars=1, fall_pct=4, drop_pct=9, hold=3), slots, 32, 5),
        ('dips', dict(n=2), inverse, 8, 5),
        ('residual', dict(days=5, factor='universe', score='cum', trade='revert', q=.5), slots, 7, 5),
    ])
    if panel.interval == '1d':
        examples.append(('listing', dict(n=3, days=18), slots, 7, 5))
    rows, cols = panel.close.shape
    if not rows or not cols or len(panel.names) != cols or panel.names.count('BTC') != 1:
        raise ValueError('the panel needs aligned markets including BTC')
    names = tuple('BTC' if name == 'BTC' else str(i) for i, name in enumerate(panel.names))
    digest = hashlib.sha256(json.dumps([examples, panel.interval, names, rows]).encode())
    # Copy only what the price rules need. Use new views of immutable bytes for every call.
    inputs = {}
    for key, kind, shape in (('grid', '<i8', (rows,)), ('close', '<f8', (rows, cols)), ('first', '<i8', (cols,)),
                             ('last', '<i8', (cols,)), ('funded', '<i8', (cols,)),
                             ('observed', '?', (rows, cols)), ('trading', '?', (rows, cols))):
        value = getattr(panel, key)
        if value is None and kind == '?':
            digest.update(b'0')
            inputs[key] = None
            continue
        data = np.asarray(value, dtype=kind)
        if data.shape != shape:
            raise ValueError(f'bad {key} shape')
        raw = data.tobytes()
        digest.update(b'1')
        digest.update(raw)
        inputs[key] = np.frombuffer(raw, dtype=kind).reshape(shape)

    def run(function, cases):
        for name, params, allocation, warm_days, replay in cases:
            proc = market.Procedure(name, panel.interval, (params.copy(),), 'calmar', allocation.copy(), warm_days,
                                    'long', replay=replay)
            data = SimpleNamespace(names=names, venue='hyperliquid',
                                   **{k: None if v is None else v.view() for k, v in inputs.items()})
            result = np.asarray(function(proc, params.copy(), data))
            if result.dtype != np.float64 or result.shape != (rows, cols):
                raise ValueError(f'{name} needs one float64 per panel cell')
            yield result.astype('<f8', copy=False).tobytes()

    return dict(input_sha256=digest.hexdigest(), **_time(examples, candidate, repeats, run, panel_reference))


def benchmark(candidate=None, *, markets=None, repeats=5, panel=None, panel_candidate=None):
    """Run the fixture first, then any supplied market histories. A miss returns no timing report."""
    if type(repeats) is not int or repeats < 1:
        raise ValueError('repeats must be a positive integer')

    def run(prices):
        digest = hashlib.sha256(json.dumps([RULES, START]).encode())
        cases = list(_cases(prices, digest))
        return dict(input_sha256=digest.hexdigest(), **_time(cases, candidate, repeats))

    report = dict(version=__version__, python=platform.python_version(), numpy=np.__version__,
                  system=platform.system(), machine=platform.machine(), fixture=run(_fixture()))
    if markets is not None:
        report['supplied'] = run(markets)
    report['panel_fixture'] = _panel_time(_panel_fixture(), panel_candidate, repeats)
    if panel is not None:
        report['panel_supplied'] = _panel_time(panel, panel_candidate, repeats)
    return report
