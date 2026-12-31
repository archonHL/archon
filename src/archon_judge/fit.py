"""Walk-forward selection at both costs on a fixed-charge market archive."""

from __future__ import annotations

from datetime import date
from math import isfinite
from sys import float_info

import numpy as np

from . import market, record, score
from .market import (
    Procedure,
    Panel,
    StandardError,
    first_test,
    sold_late,
    window_book,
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


def dearest(panel: Panel, fee: float, held: np.ndarray) -> float:
    """Highest side charge among the markets held at the switch."""
    return float(np.max(panel.fees(fee, held))) if len(held) else fee


def _book_input(proc, params, a, memo, fee):
    # Only the scaled portfolio's historical lookback needs its chosen children's settings.
    return (
        proc.pinned(_picked(proc, params, a, memo, fee))
        if proc.sleeves and 'book_vol_pct' in proc.construction
        else proc
    )


def _parts(proc, panel, fee, memo, *, settle):
    parts, picks = {}, {}
    for name, child in proc.sleeves:
        cut = first_row(child, panel)
        own = from_row(panel, cut)
        sub = {'replay_version': memo['replay_version'], 'paths': memo.setdefault(('paths', cut), {})}
        result = _select(child, own, fee, sub, settle=settle)
        tested = result['wins'][result['first'] :]
        start = tested[0][0]
        at = np.concatenate([own.grid[start : start + 1], *(own.grid[a + 1 : b + 1] for a, b, _ in tested)])
        lr, days = daily_log(at, chain(result['oos']))
        parts[name] = {}
        for (a, b, mem), best, seg in zip(tested, result['picks'], result['oos']):
            params = child.grid[best]
            history = lr[days <= own.grid[a]]
            current = _book_input(child, params, a, sub, fee)
            parts[name][cut + a] = market._sleeve_part(
                current, params, own, a, b, mem, fee, sub, history, settle=settle, segment=seg
            )
            picks.setdefault(cut + a, {})[name] = _picked(child, params, a, sub, fee)
    memo['parts', fee], memo['picks', fee] = parts, picks
    return parts


def _select(proc, panel, fee, memo, *, settle=False):
    wins = market._halves(proc, panel)
    if not wins:
        raise StandardError("no market in the store is past the procedure's warm-up")
    g = panel.grid
    if proc.sleeves:
        parts = _parts(proc, panel, fee, memo, settle=settle or bool(proc.replay and proc.gates))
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
            window_book(_book_input(proc, params, a, memo, fee), params, panel, a, b, mem, fee, memo)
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


def _scored(proc, panel, fee, memo, s):
    """The test segments, each after the sales the one before it still owed. The last ends with a close for every
    market it holds."""
    out = s['oos']
    if panel.trading is None:
        return out
    for i, ((a, b, members), pick) in enumerate(zip(s['wins'][s['first'] :], s['picks'], strict=True)):
        if panel.trading[b, members].all() or out[i][-1] <= 0:
            continue
        params, held = proc.grid[pick], np.zeros((b - a + 1, len(members)))
        window_book(_book_input(proc, params, a, memo, fee), params, panel, a, b, members, fee, memo, held)
        if i + 1 < len(out):
            out[i + 1] = sold_late(panel, out[i + 1], b, members, held[-1], fee, proc.costs)
        else:
            panel.require_resize(b, members[held[-1] != 0])
    return out


def walk(proc: Procedure, panel: Panel, fee_bps: float, *, _tranche_stress=None) -> dict:
    """Join the test windows chosen on earlier closes at this cost. Keep both comparison curves."""
    exposures = {'replay_version': proc.replay or 2, 'tranche_stress': _tranche_stress}
    fee = fee_bps / 10_000
    s = _select(proc, panel, fee, exposures)
    s['oos'] = _scored(proc, panel, fee, exposures, s)
    a, _, owned = s['hold_spans'][s['first']]
    hold = passive_hold(panel, a, s['wins'][-1][1], owned, fee, proc.costs)
    return _walk_figures(proc, panel, fee_bps, exposures, s, hold)


def both(proc: Procedure, panel: Panel, *, version: int) -> dict:
    """Fit independently at each cost, with every input used by the complete grid."""
    masked = version == market.stores.NEW_REPLAY
    if type(version) is not int or version not in (1, 2, market.stores.NEW_REPLAY) or masked != bool(proc.replay):
        raise ValueError('expected a supported fixed-cost replay')
    if panel.interval != proc.interval or panel.venue not in (HYPERLIQUID, HYPERLIQUID_ALL):
        raise StandardError('expected the registered market clock and venue')
    if masked and (
        not market.fixed_charges(panel.venue, panel.names, panel.extra_fee_bps)
        or panel.trading is None or panel.trading.dtype != np.bool_ or panel.trading.shape != panel.close.shape
        or not np.array_equal(panel.trading, panel.observed) or (panel.trading & ~np.isfinite(panel.close)).any()
    ):
        raise StandardError('expected replay 5 prices, fixed charges and execution flags')
    if panel.funding_known is not None or not masked and (
        panel.trading is not None or panel.observed is not None or panel.events
    ):
        raise StandardError('unexpected observation clock')
    if (
        len(panel.grid) < 2
        or not np.all(np.diff(panel.grid) > 0)
        or (panel.grid % market.stores.width_ms(proc.interval)).any()
    ):
        raise StandardError('expected aligned and increasing closes')
    if any(getattr(panel, name, None) is None for name in proc.panel_inputs):
        raise StandardError('historical selection needs every input for the entire grid')
    curves = {} if proc.tranches and proc.construction['kind'] == 'slot_vol_target' else None
    return {str(cost): walk(proc, panel, cost, _tranche_stress=curves) for cost in (FEE_BPS, STRESS_FEE_BPS)}


def through_opening(panel: Panel, end: int, *, declared: tuple = ()) -> Panel:
    """Keep the opening close and earlier rows. Its funding belongs to the next return."""
    if end < 1 or end >= len(panel.grid):
        raise Unfitted('the archive has no prices before the opening close')
    # An earlier test can name a market before its first price. Retain its empty column
    # only for the candidate whose two fingerprints selected() checks before fitting.
    keep = panel.first <= end
    if declared:
        keep |= np.isin(panel.names, declared)
    columns = np.flatnonzero(keep)
    if not len(columns):
        raise Unfitted('no market opened before the trial')

    def prefix(array):
        return None if array is None else np.ascontiguousarray(array[: end + 1, columns])

    funding = prefix(panel.funding)
    funding[-1] = 0
    fees = panel.extra_fee_bps
    events = {
        j: panel.events[k] for j, k in enumerate(columns) if k in panel.events and panel.events[k][0] <= panel.grid[end]
    }
    return Panel(
        [panel.names[j] for j in columns],
        panel.grid[: end + 1],
        prefix(panel.close),
        funding,
        np.minimum(panel.first[columns], end + 1),
        np.where(panel.first[columns] > end, -1, np.minimum(panel.last[columns], end)),
        np.minimum(panel.funded[columns], end + 1),
        panel.interval,
        panel.venue,
        fees if np.ndim(fees) == 0 else fees[columns],
        prefix(panel.volume),
        prefix(panel.taker),
        None if panel.classes is None else [panel.classes[j] for j in columns],
        trading=prefix(panel.trading),
        observed=prefix(panel.observed),
        events=events,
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
    return _history(proc, through_opening(panel, first), version, screen)


def _history(proc, prices, version, screen):
    if screen is not None:
        closes = _sessions(screen)
        btc = score.btc_closes(prices)
        if version == market.stores.NEW_REPLAY and not btc:
            raise score.BenchmarkUnavailable('a replay 5 screen needs an observed BTC close at UTC midnight by the opening')
    levels = both(proc, prices, version=version)
    result = {'through_utc': utc(prices.grid[-1]), 'markets': len(prices.names)}
    if screen is None:
        result['levels'] = {cost: {k: v for k, v in row.items() if not k.startswith('_')} for cost, row in levels.items()}
    else:
        numbers = score.screen(
            levels[str(FEE_BPS)], levels[str(STRESS_FEE_BPS)], screen['neff'],
            btc=btc, spx=closes, has_btc=BTC in prices.names,
        )
        result['levels'] = numbers.pop('levels')
        result['screen'] = numbers
    return result


def _recorded(result, proof, levels, calculated, index):
    """Join dated index returns to the independently replayed book. No index levels are inferred."""
    days = sorted(calculated['daily_book'])
    if (not days or calculated['daily_btc'].keys() != calculated['daily_book'].keys()
            or not isinstance(index, dict) or index.keys() != {str(d) for d in days}
            or not all(type(v) is float and isfinite(v) for v in index.values())):
        raise ValueError('expected complete daily Bitcoin and index returns for the recorded book')
    numbers = {**calculated, 'daily_spx': {d: index[str(d)] for d in days}}
    hashes = record.daily_digests(numbers)
    result['index_match'] = hashes['index_sha256'] == proof['index_sha256']
    result['daily_match'] = result['index_match'] and hashes['daily_sha256'] == proof['daily_sha256']
    if result['daily_match']:
        def series(key):
            return np.array([numbers[key][d] for d in days])

        numbers.update(score.rule(levels, series('daily_excess'), series('daily_book'),
                                  series('daily_btc'), series('daily_spx'), proof['tested_neff']))
        result['recorded_match'] = record.screen_digest(numbers) == proof['screen_sha256']


def selected(proc: Procedure, panel: Panel, version: int, opened: dict, screen: dict | None,
             *, daily_spx: dict | None = None) -> dict:
    """Compare the earlier fit only when the archive still contains the exact inputs it used."""
    proof = opened['selection']
    result = {k: proof[k] for k in ('seq', 'sha256', 'through_utc', 'tested_neff', 'record_neff')}
    result['inputs_match'] = False
    cutoff = int(record._ms(proof['through_utc']))
    end = int(np.searchsorted(panel.grid, cutoff))
    if end < 1 or end >= len(panel.grid) or panel.grid[end] != cutoff:
        return result
    if any(getattr(panel, key, None) is None for key in proc.panel_inputs):
        return result
    candidates = [()]
    if version == market.stores.NEW_REPLAY:
        named = tuple(name for leaf in market.leaves(proc) for name in leaf.markets)
        candidates = [named]
        # The original store can also contain markets that never traded, even outside the strategy.
        # Try those empty columns together. Never guess subsets or include a later price.
        empty = tuple(panel.names[j] for j in np.flatnonzero(panel.first == len(panel.grid)))
        if not set(empty).issubset(named):
            candidates.append(named + empty)
    for declared in candidates:
        earlier = through_opening(panel, end, declared=declared)
        if (earlier.digest() == proof['panel_sha256']
                and earlier.inputs_digest(proc.panel_inputs) == proof['inputs_sha256']):
            break
        earlier = None  # Release the copied prefix before building another.
    else:
        return result
    result['inputs_match'] = True
    # Calculate the daily book and BTC once, even if the reader supplied a separate comparison.
    if daily_spx is not None and 'daily_sha256' not in proof:
        raise ValueError('the opening has no fingerprint for daily index returns')
    inputs = screen
    if inputs is None and daily_spx is not None:
        inputs = {'neff': proof['tested_neff'], 'spx': {}}
    fitted = _history(proc, earlier, version, inputs)
    levels = fitted['levels']
    result['levels_match'] = record.fingerprint(levels) == proof['levels_sha256']
    choice = levels[str(FEE_BPS)]['windows'][-1]['cell']
    result['cell_match'] = record.fingerprint(choice) == record.fingerprint(opened['cell'])
    if screen is not None:
        result['screen_match'] = record.screen_digest(fitted['screen']) == proof['screen_sha256']
    if daily_spx is not None:
        _recorded(result, proof, levels, fitted['screen'], daily_spx)
    return result


def _picked(proc: Procedure, params: dict, i0: int, memo: dict, fee: float) -> dict:
    """The cell ``proc`` traded from boundary ``i0`` in the walk-forward: ``params``, and for a portfolio each
    sleeve's pick there under ``sleeves``, the cell ``Procedure.pinned`` takes."""
    return {**params, 'sleeves': memo['picks', fee][i0]} if proc.sleeves else dict(params)


def _charged(panel: Panel, fee_bps: float, costs: int = 0) -> float | dict:
    """What a side costs at ``fee_bps`` under the schedule ``costs``, in a book started at the panel's last close: one
    number, or the number of markets charged each where they differ."""
    extra = (panel.extra_fee_bps if not costs or panel.dated_fees is None else
             panel.dated_fees.at(panel.grid[-1]).round(6))
    charged = fee_bps + np.broadcast_to(np.asarray(extra, float), (len(panel.names),))
    values = sorted(set(charged.tolist()))
    return values[0] if len(values) == 1 else {f'{v:g}': int((charged == v).sum()) for v in values}


def _walk_figures(proc: Procedure, panel: Panel, fee_bps: float, exposures: dict, s: dict, hold: np.ndarray) -> dict:
    """Compare the selected windows and the same holdings at the same cost."""
    fee = fee_bps / 10_000
    wins, first, holds, hold_figures, oos = s['wins'], s['first'], s['holds'], s['hold_figures'], s['oos']
    g = panel.grid
    rows = []
    for w, best, seg in zip(range(first, len(wins)), s['picks'], oos):
        (r, d), (hr, hd) = (return_pct(seg), drawdown_pct(seg)), hold_figures[w]
        missing = [panel.names[j] for j in panel.unpriced(*s['hold_spans'][w])]
        rows.append({'start': utc(g[wins[w][0]]), 'end': utc(g[wins[w][1]]),
                     'cell': _picked(proc, proc.grid[best], wins[w][0], exposures, fee),
                     'return_pct': r, 'drawdown_pct': d, 'hold_return_pct': hr, 'hold_drawdown_pct': hd,
                     'beats_both': not missing and r > hr and d > hd,
                     **({'unresolved_marks': missing} if missing else {})})
    a, b = wins[first][0], wins[-1][1]
    curve = chain(oos)
    owned = s['hold_spans'][first][2]
    missing = [panel.names[j] for j in panel.unpriced(a, b, owned)]
    pending = []
    rebalanced = hold_chain(panel, s['hold_spans'][first:], fee, proc.costs, holds[first:], unresolved=pending)
    btc = panel.names.index(BTC) if BTC in panel.names else None
    priced_btc = btc is not None and panel.first[btc] <= a and panel.last[btc] == len(g) - 1
    if priced_btc and panel.observed is not None:
        priced_btc = panel.observed[a:b + 1, btc].all()
    if priced_btc and panel.trading is not None:
        priced_btc = panel.trading[a:b + 1, btc].all()
    spot = (np.concatenate([[1.0], panel.close[a + 1:b + 1, btc] / panel.close[a, btc]
                            * (1 - panel.fees(fee, btc, proc.costs, a))]) if priced_btc else None)
    years = (g[b] - g[a]) / (YEAR_DAYS * DAY_MS)
    return {'fee_bps': fee_bps, 'charged_fee_bps': _charged(panel, fee_bps, proc.costs),
            'return_pct': return_pct(curve), 'drawdown_pct': drawdown_pct(curve),
            'hold': {'return_pct': return_pct(hold), 'drawdown_pct': drawdown_pct(hold),
                     'markets': len(owned), **({'unresolved_marks': missing} if missing else {})},
            'rebalanced_hold': {'return_pct': return_pct(rebalanced), 'drawdown_pct': drawdown_pct(rebalanced),
                                **({'unresolved_marks': pending} if pending else {})},
            'btc': None if spot is None else {'return_pct': return_pct(spot), 'drawdown_pct': drawdown_pct(spot)},
            'cash_return_pct': ((1 + CASH_PCT_YEAR / 100) ** years - 1) * 100,
            'beats_hold': not missing and return_pct(curve) > return_pct(hold) and drawdown_pct(curve) > drawdown_pct(hold),
            'beats_rebalanced_hold': (not pending and return_pct(curve) > return_pct(rebalanced)
                                      and drawdown_pct(curve) > drawdown_pct(rebalanced)),
            # Markets the book may trade that the hold, fixed at the first test bar, never owns.
            'markets_joined_after_hold': len(set().union(*(set(m) for _, _, m in wins[first:])) - set(owned)),
            'windows': rows, '_stamps': g[a:b + 1], '_curve': curve, '_hold': hold}
