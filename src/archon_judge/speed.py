"""Time the published price rules locally. Check every path, including the timed ones."""
from __future__ import annotations

import hashlib
import json
import platform
from statistics import median
from time import perf_counter_ns

import numpy as np

from . import __version__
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


def _time(cases, candidate, repeats):
    expected = list(_run(reference, cases))
    count = sum(map(len, expected)) // 8
    if not count:
        raise ValueError(f'at least one market needs more than {START} prices')

    def check(rows):
        for index, (row, wanted) in enumerate(zip(rows, expected, strict=True)):
            if row != wanted:
                raise ValueError(f'{cases[index][0]} differs on path {index}')

    runs = {'reference': reference}
    if candidate is not None:
        check(_run(candidate, cases))
        runs['candidate'] = candidate
    samples = {key: [] for key in runs}
    for turn in range(repeats):
        for key in (reversed(runs) if turn % 2 else runs):
            begin = perf_counter_ns()
            rows = list(_run(runs[key], cases))
            samples[key].append(perf_counter_ns() - begin)
            check(rows)
            del rows
    digest = hashlib.sha256()
    for row in expected:
        digest.update(row)
    return dict(decisions=count, paths=len(cases), output_sha256=digest.hexdigest(),
                wall_ns=samples, median_ns={key: median(times) for key, times in samples.items()})


def benchmark(candidate=None, *, markets=None, repeats=5):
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
    return report
