"""Forward windows: a strategy traded on live Hyperliquid prices for ``FORWARD_DAYS`` from its next close.

A window checks execution and can withdraw a strategy; it never lists one, since a window this
short cannot tell skill from luck. It is written into the record before its first bar exists,
never shortened, re-dated or scored early, and scored once after it ends by replaying the strategy
on the window's closed prices. The strategy is withdrawn when a hosted run of the same window
strays from the replay by more than ``PARITY_PTS`` points of return, or when the window falls
deeper than the strategy's verdict fell over its whole walk-forward at ``STRESS_FEE_BPS``.
"""
from __future__ import annotations

from typing import Mapping

from archon_contract.standard import STRESS_FEE_BPS

INPUT_GRACE_DAYS = 14
FORWARD_DAYS = 50
PARITY_PTS = 2.0
DAY_MS = 86_400_000
RANKED_SERIES = {'long_share': ('bybit_long_share',), 'quiet': ('binance_funding',), 'bought': ('binance_funding', 'binance_taker_share'), 'pressure': ('binance_close_place',), 'crowded': ('bybit_long_share',), 'listed': ('spot_listings',)}
EXTRAS = ('liquid', 'lag', 'shorts', 'sleeves', 'classes', 'store', 'tranches', 'costs')


def bound(opened: Mapping) -> int:
    """Only the first replay predates the separate replay number on an opening."""
    if 'replay_version' in opened:
        version = opened['replay_version']
        if type(version) is int and version in (1, 2):
            return version
    elif type(opened.get('standard_version')) is int and opened['standard_version'] == 1:
        return 1
    raise ValueError('missing or unsupported window replay')


def width_ms(interval: str) -> int:
    """The bar widths supported by a registered procedure."""
    return {'1h': DAY_MS // 24, '2h': DAY_MS // 12, '4h': DAY_MS // 6, '1d': DAY_MS}[interval]


def check_cell(procedure: Mapping, cell: Mapping) -> None:
    """Match registered values and nested sleeves, without validating each private parameter's type."""
    def same(a, b):
        if isinstance(a, Mapping) and isinstance(b, Mapping):
            return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
        if isinstance(a, list) and isinstance(b, list):
            return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
        return a == b and (type(a) is type(b) or type(a) in (int, float) and type(b) in (int, float))

    if not isinstance(cell, Mapping):
        raise ValueError('the opening cell must be an object')
    sleeves = procedure.get('sleeves', ())
    own = {k: v for k, v in cell.items() if k != 'sleeves'} if sleeves else cell
    if not any(same(own, candidate) for candidate in procedure['grid']):
        raise ValueError('the opening cell does not belong to the registered procedure')
    if sleeves:
        chosen = cell.get('sleeves')
        if not isinstance(chosen, Mapping) or set(chosen) != {s['name'] for s in sleeves}:
            raise ValueError('a trial needs the registered cell of every sleeve')
        for sleeve in sleeves:
            check_cell(sleeve['procedure'], chosen[sleeve['name']])


def sources(procedure: Mapping, cell: Mapping) -> set[str]:
    """The feed gates, chosen family cell and cohort used by this trial, including each pinned sleeve."""
    check_cell(procedure, cell)
    own = {k: v for k, v in cell.items() if k != 'sleeves'}
    names = {gate['series'] for gate in procedure.get('gates', ()) if gate['kind'] in ('signal', 'market')}
    if procedure['family'] == 'positioning':
        names.add(own['series'])
    if 'cohort' in names:
        raise ValueError('cohort denotes a copy construction, not a feed series')
    if procedure['family'] == 'ranked':
        names.update(RANKED_SERIES.get(own['by'], ()))
    if procedure['construction']['kind'] == 'copy':
        names.add('cohort')
    sleeves = procedure.get('sleeves', ())
    chosen = cell.get('sleeves', {})
    for sleeve in sleeves:
        names.update(sources(sleeve['procedure'], chosen[sleeve['name']]))
    return names


def opening(now_ms: int, bar_ms: int) -> tuple[int, int]:
    """A window opened at ``now_ms``: from the first bar close strictly after it, for ``FORWARD_DAYS``."""
    start = (now_ms // bar_ms + 1) * bar_ms
    return start, start + FORWARD_DAYS * DAY_MS


def withdraws(close: Mapping, verdict: Mapping | None) -> bool:
    """Whether a closed window withdraws its strategy, from the close and the verdict it names."""
    replay = close['paper']
    hosted = close.get('parity_return_pct', close.get('testnet_return_pct'))
    strayed = hosted is not None and abs(hosted - replay['return_pct']) > PARITY_PTS
    deepest = verdict['levels'][str(STRESS_FEE_BPS)]['drawdown_pct'] if verdict else None
    return strayed or (deepest is not None and replay['drawdown_pct'] < deepest)
