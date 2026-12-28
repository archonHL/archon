"""Walk-forward selection at both costs on a fixed-charge market archive."""

from __future__ import annotations

from datetime import date
from sys import float_info

import numpy as np

from . import market, score
from .market import (
    Procedure,
    Panel,
    StandardError,
    first_test,
    bought,
    first_row,
    from_row,
    BTC,
    FEE_BPS,
    STRESS_FEE_BPS,
    FIT_DAYS,
    DAY_MS,
    YEAR_DAYS,
)
from .score import passive_hold, hold_chain, return_pct, drawdown_pct, daily_log, chain, sharpe, utc
from .standard import CASH_PCT_YEAR
from .record import HYPERLIQUID, HYPERLIQUID_ALL


class Unfitted(StandardError):
    """There is too little history before the first test."""


def _picked(proc: Procedure, params: dict, i0: int, memo: dict, fee: float) -> dict:
    """The cell ``proc`` traded from boundary ``i0`` in the walk-forward: ``params``, and for a portfolio each
    sleeve's pick there under ``sleeves``, as accepted by ``Procedure.pinned``."""
    return {**params, 'sleeves': memo['picks', fee][i0]} if proc.sleeves else dict(params)


def dearest(panel: Panel, fee: float, held: np.ndarray) -> float:
    """Highest side charge among the markets held at the switch."""
    return float(np.max(panel.fees(fee, held))) if len(held) else fee


def _charged(panel: Panel, fee_bps: float) -> float | dict:
    """Charge per side, or a count of markets at each charge when they differ."""
    extra = panel.extra_fee_bps
    charged = fee_bps + np.broadcast_to(np.asarray(extra, float), (len(panel.names),))
    values = sorted(set(charged.tolist()))
    return values[0] if len(values) == 1 else {f'{v:g}': int((charged == v).sum()) for v in values}


def _book_input(proc, params, a, memo, fee):
    # Only the scaled portfolio's historical lookback needs its chosen children's settings.
    return (
        proc.pinned(_picked(proc, params, a, memo, fee))
        if proc.sleeves and 'book_vol_pct' in proc.construction
        else proc
    )


def _parts(proc, panel, fee, memo):
    parts, picks = {}, {}
    for name, child in proc.sleeves:
        cut = first_row(child, panel)
        own = from_row(panel, cut)
        sub = {'replay_version': 2, 'paths': memo.setdefault(('paths', cut), {})}
        result = _select(child, own, fee, sub)
        tested = result['wins'][result['first'] :]
        start = tested[0][0]
        at = np.concatenate([own.grid[start : start + 1], *(own.grid[a + 1 : b + 1] for a, b, _ in tested)])
        lr, days = daily_log(at, chain(result['oos']))
        parts[name] = {}
        for (a, b, mem), best, seg in zip(tested, result['picks'], result['oos']):
            params = child.grid[best]
            history = lr[days <= own.grid[a]]
            current = _book_input(child, params, a, sub, fee)
            _, held, _ = market._sleeve_part(current, params, own, a, b, mem, fee, sub, history)
            parts[name][cut + a] = (seg, held, history)
            picks.setdefault(cut + a, {})[name] = _picked(child, params, a, sub, fee)
    memo['parts', fee], memo['picks', fee] = parts, picks
    return parts


def _select(proc, panel, fee, memo):
    wins = market._halves(proc, panel)
    if not wins:
        raise StandardError("no market in the store is past the procedure's warm-up")
    g = panel.grid
    if proc.sleeves:
        parts = _parts(proc, panel, fee, memo)
        wins = [w for w in wins if all(w[0] in parts[n] for n, _ in proc.sleeves)]
        first = 0 if wins else None
    else:
        first = first_test(wins, g)
    if first is None:
        raise Unfitted(f'the store has no test window {FIT_DAYS} days after its first eligible market')
    hold_spans = [(a, b, bought(proc, panel, a, mem)) for a, b, mem in wins]
    holds = [passive_hold(panel, a, b, owned, fee, 0) for a, b, owned in hold_spans]
    stamps = [g[a : b + 1] for a, b, _ in wins]
    segs = [
        [
            market.window_book(_book_input(proc, params, a, memo, fee), params, panel, a, b, mem, fee, memo)
            for a, b, mem in wins
        ]
        for params in proc.grid
    ]
    figures = (
        [[(return_pct(s), drawdown_pct(s)) for s in row] for row in segs] if proc.metric == 'window_wins' else None
    )
    hold_figures = [(return_pct(h), drawdown_pct(h)) for h in holds]

    controls = {}

    def score(c: int, upto: int):
        if proc.metric == 'window_wins':
            prior = list(zip(figures[c][:upto], hold_figures[:upto]))
            ex = sorted(r - hr for (r, _), (hr, _) in prior)
            return (
                sum(r > hr and d > hd for (r, d), (hr, hd) in prior),
                float(np.median(ex)),
                float(np.mean(ex[:-2] if len(ex) > 2 else ex)),
            )
        curve = chain(segs[c][:upto])
        if proc.metric == 'calmar':
            return return_pct(curve) / max(-drawdown_pct(curve), 1e-9)
        at = np.concatenate([stamps[0][:1], *(s[1:] for s in stamps[:upto])])
        if upto not in controls:
            control = hold_chain(panel, hold_spans[:upto], fee, 0, holds[:upto])
            controls[upto] = daily_log(at, control)[0]
        return sharpe((daily_log(at, curve)[0] - controls[upto]).tolist())

    picks, oos = [], []
    for w in range(first, len(wins)):
        best = 0 if w == 0 or len(proc.grid) == 1 else max(range(len(proc.grid)), key=lambda c: score(c, w))
        seg = segs[best][w].copy()
        switch = bool(picks) and picks[-1] != best
        if switch:  # a switch re-trades the whole book: twice its dearest fee on all of it
            held = bought(proc, panel, wins[w][0], wins[w][2])  # a market that lists later is not in it yet
            seg *= 1 - 2 * dearest(panel, fee, held)
            seg[0] = 1.0
        picks.append(best)
        oos.append(seg)
    return {
        'wins': wins,
        'first': first,
        'holds': holds,
        'hold_spans': hold_spans,
        'hold_figures': hold_figures,
        'picks': picks,
        'oos': oos,
    }


def walk(proc: Procedure, panel: Panel, fee_bps: float) -> dict:
    """Join the test windows chosen on earlier closes at this cost. Keep both comparison curves."""
    # Both early clocks use version two for fitting. They differ when trading the chosen settings.
    exposures = {'replay_version': 2}
    fee = fee_bps / 10_000
    s = _select(proc, panel, fee, exposures)
    wins, first, holds, hold_figures, oos = s['wins'], s['first'], s['holds'], s['hold_figures'], s['oos']
    g = panel.grid
    rows = []
    for w, best, seg in zip(range(first, len(wins)), s['picks'], oos):
        (r, d), (hr, hd) = (return_pct(seg), drawdown_pct(seg)), hold_figures[w]
        rows.append(
            {
                'start': utc(g[wins[w][0]]),
                'end': utc(g[wins[w][1]]),
                'cell': _picked(proc, proc.grid[best], wins[w][0], exposures, fee),
                'return_pct': r,
                'drawdown_pct': d,
                'hold_return_pct': hr,
                'hold_drawdown_pct': hd,
                'beats_both': r > hr and d > hd,
            }
        )
    a, b = wins[first][0], wins[-1][1]
    curve = chain(oos)
    owned = bought(proc, panel, a, wins[first][2])
    hold = passive_hold(panel, a, b, owned, fee, 0)
    rebalanced = hold_chain(panel, s['hold_spans'][first:], fee, 0, holds[first:])
    btc = panel.names.index(BTC) if BTC in panel.names else None
    priced_btc = btc is not None and panel.first[btc] <= a and panel.last[btc] == len(g) - 1
    spot = (
        np.concatenate([[1.0], panel.close[a + 1 : b + 1, btc] / panel.close[a, btc] * (1 - panel.fees(fee, btc))])
        if priced_btc
        else None
    )
    years = (g[b] - g[a]) / (YEAR_DAYS * DAY_MS)
    return {
        'fee_bps': fee_bps,
        'charged_fee_bps': _charged(panel, fee_bps),
        'return_pct': return_pct(curve),
        'drawdown_pct': drawdown_pct(curve),
        'hold': {'return_pct': return_pct(hold), 'drawdown_pct': drawdown_pct(hold), 'markets': len(owned)},
        'rebalanced_hold': {'return_pct': return_pct(rebalanced), 'drawdown_pct': drawdown_pct(rebalanced)},
        'btc': None if spot is None else {'return_pct': return_pct(spot), 'drawdown_pct': drawdown_pct(spot)},
        'cash_return_pct': ((1 + CASH_PCT_YEAR / 100) ** years - 1) * 100,
        'beats_hold': return_pct(curve) > return_pct(hold) and drawdown_pct(curve) > drawdown_pct(hold),
        'beats_rebalanced_hold': (
            return_pct(curve) > return_pct(rebalanced) and drawdown_pct(curve) > drawdown_pct(rebalanced)
        ),
        # Markets the book may trade that the hold, fixed at the first test bar, never owns.
        'markets_joined_after_hold': len(set().union(*(set(m) for _, _, m in wins[first:])) - set(owned)),
        'windows': rows,
        '_stamps': g[a : b + 1],
        '_curve': curve,
        '_hold': hold,
    }


def both(proc: Procedure, panel: Panel, *, version: int) -> dict:
    """Fit independently at each cost, with every input used by the complete grid."""
    if type(version) is not int or version not in (1, 2):
        raise ValueError('expected a supported fixed-cost replay')
    if panel.interval != proc.interval or panel.venue not in (HYPERLIQUID, HYPERLIQUID_ALL):
        raise StandardError('expected the registered market clock and venue')
    if panel.trading is not None or panel.observed is not None or panel.funding_known is not None:
        raise StandardError('unexpected observation clock')
    if (
        len(panel.grid) < 2
        or not np.all(np.diff(panel.grid) > 0)
        or (panel.grid % market.stores.width_ms(proc.interval)).any()
    ):
        raise StandardError('expected aligned and increasing closes')
    if any(getattr(panel, name, None) is None for name in proc.panel_inputs):
        raise StandardError('historical selection needs every input for the entire grid')
    return {str(cost): walk(proc, panel, cost) for cost in (FEE_BPS, STRESS_FEE_BPS)}


def through_opening(panel: Panel, end: int) -> Panel:
    """Keep the opening close and earlier rows. Its funding belongs to the next return."""
    if end < 1 or end >= len(panel.grid):
        raise Unfitted('the archive has no prices before the opening close')
    columns = np.flatnonzero(panel.first <= end)
    if not len(columns):
        raise Unfitted('no market opened before the trial')

    def prefix(array):
        return None if array is None else np.ascontiguousarray(array[: end + 1, columns])

    funding = prefix(panel.funding)
    funding[-1] = 0
    fees = panel.extra_fee_bps
    return Panel(
        [panel.names[j] for j in columns],
        panel.grid[: end + 1],
        prefix(panel.close),
        funding,
        panel.first[columns],
        np.minimum(panel.last[columns], end),
        panel.funded[columns],
        panel.interval,
        panel.venue,
        fees if np.ndim(fees) == 0 else fees[columns],
        prefix(panel.volume),
        prefix(panel.taker),
        None if panel.classes is None else [panel.classes[j] for j in columns],
    )


def _sessions(screen: dict) -> dict[int, float]:
    """Stamp each observed index close at the following UTC midnight."""
    if not isinstance(screen, dict) or screen.keys() != {'neff', 'spx'} or not isinstance(screen['spx'], dict):
        raise ValueError('the screen needs neff and an object of S&P 500 closes by session date')
    score.sidak(screen['neff'])
    closes = {}
    for day, value in screen['spx'].items():
        if not isinstance(day, str) or len(day) != 10:
            raise ValueError('give each session date as YYYY-MM-DD')
        session = date.fromisoformat(day)
        stamp = ((session - date(1970, 1, 1)).days + 1) * DAY_MS
        if session.isoformat() != day or session.year < 2019 or score.last_session(stamp) != stamp:
            raise ValueError(f'expected an S&P 500 session date, got {day}')
        if type(value) not in (int, float) or not 0 < value <= float_info.max:
            raise ValueError(f'expected a positive finite S&P 500 close on {day}')
        closes[stamp] = float(value)
    return closes


def history(proc: Procedure, panel: Panel, version: int, first: int, *, screen: dict | None = None) -> dict:
    """A fresh calculation on the archive, ending at the opening close of the trial."""
    prices = through_opening(panel, first)
    if screen is not None:
        closes = _sessions(screen)
    levels = both(proc, prices, version=version)
    result = {'through_utc': utc(prices.grid[-1]), 'markets': len(prices.names)}
    if screen is None:
        result['levels'] = {cost: {k: v for k, v in row.items() if not k.startswith('_')} for cost, row in levels.items()}
    else:
        numbers = score.screen(
            levels[str(FEE_BPS)], levels[str(STRESS_FEE_BPS)], screen['neff'],
            btc=score.btc_closes(prices), spx=closes, has_btc=BTC in prices.names,
        )
        result['levels'] = numbers.pop('levels')
        result['screen'] = numbers
    return result
