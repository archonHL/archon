"""Forward windows: a strategy trades live Hyperliquid prices for ``FORWARD_DAYS`` days from its next close.

A window is written into the record before its first bar exists. It is never shortened, re-dated or scored early,
and is scored once after it ends by replaying the strategy on the window's closed prices. A window can withdraw
a strategy but never lists one, because it is too short to tell skill from luck. It withdraws the strategy when the
window falls past the ``line`` that the verdict's own worst fall at ``STRESS_FEE_BPS`` draws. The worst fall of one test
is one draw, and a strategy as good as its test often falls a little past it. Closes from before 25 December 2026 have no
``line_pct`` and were held to the tested fall itself.
"""
from __future__ import annotations

from typing import Mapping

from archon_judge.standard import STRESS_FEE_BPS

INPUT_GRACE_DAYS = 14
BAND_MULTIPLE = 1.5
HALT_DRAWDOWN_PCT = 30.0
FORWARD_DAYS = 50
DAY_MS = 86_400_000
EXTRAS = ('liquid', 'lag', 'shorts', 'sleeves', 'classes', 'store', 'tranches', 'costs', 'replay')
NEW_REPLAY = 5
HIP3_EXTRA_FEE_BPS = 4.5


def bound(opened: Mapping, procedure: Mapping | None = None) -> int:
    """Only the first two replays predate the choice in the strategy's definition."""
    version = opened.get('replay_version')
    legacy = opened.get('standard_version')
    if 'replay_version' not in opened and type(legacy) is int and legacy == 1:
        version = 1
    if type(version) is not int or version not in (1, 2, NEW_REPLAY):
        raise ValueError('missing or unsupported window replay')
    if procedure is not None:
        declared = procedure.get('replay', 0)
        expected = version if version == NEW_REPLAY else 0
        if type(declared) is not int or declared != expected:
            raise ValueError('the window replay does not match the registered strategy')
    return version


def width_ms(interval: str) -> int:
    """The length of one price bar, for each interval a strategy can register."""
    return {'1h': DAY_MS // 24, '2h': DAY_MS // 12, '4h': DAY_MS // 6, '1d': DAY_MS}[interval]


def check_cell(procedure: Mapping, cell: Mapping) -> None:
    """Check that an opening uses one of the registered settings, and one for each part of a combined strategy."""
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


def opening(now_ms: int, bar_ms: int) -> tuple[int, int]:
    """The start and end of a window opened at ``now_ms``: the next bar close, then ``FORWARD_DAYS`` days."""
    start = (now_ms // bar_ms + 1) * bar_ms
    return start, start + FORWARD_DAYS * DAY_MS


def line(tested_pct: float) -> float:
    """How deep a window may fall, in percent: ``BAND_MULTIPLE`` times the tested worst fall, no deeper than
    ``HALT_DRAWDOWN_PCT`` unless that fall itself was."""
    return min(tested_pct, max(BAND_MULTIPLE * tested_pct, -HALT_DRAWDOWN_PCT))


def withdraws(close: Mapping, verdict: Mapping | None) -> bool:
    """Whether a closed window withdraws its strategy, from the close and the verdict it names."""
    if verdict is None:
        return False
    tested = verdict['levels'][str(STRESS_FEE_BPS)]['drawdown_pct']
    return close['paper']['drawdown_pct'] < (line(tested) if 'line_pct' in close else tested)


def bars_per_day(interval: str) -> float:
    return DAY_MS / width_ms(interval)
