"""Replay signed portfolio weights against closing prices. No market or account connection is needed."""
from __future__ import annotations

import math

from . import standard


def _fields(row, required, optional=()):
    if not isinstance(row, dict) or not required <= row.keys() or row.keys() - required - set(optional):
        raise ValueError('expected ' + ', '.join(sorted(required)) + ' and only documented optional fields')


def _series(rows, name):
    if not isinstance(rows, list):
        raise ValueError(f'{name} must be a list')
    previous = -1
    for row in rows:
        ms = row.get('ms') if isinstance(row, dict) else None
        if type(ms) is not int or ms <= previous:
            raise ValueError(f'{name} need increasing UTC milliseconds, starting at zero or later')
        previous = ms


def _check(doc):
    _fields(doc, {'markets', 'extra_fee_bps', 'bars', 'posts'})
    names = doc['markets']
    if not isinstance(names, list) or not names or any(not isinstance(s, str) or not s.strip() for s in names):
        raise ValueError('name each market')
    if len(set(names)) != len(names):
        raise ValueError('a market appears twice')

    def numbers(row, field):
        values = row[field]
        if not isinstance(values, list) or len(values) != len(names) or any(
                type(v) not in (int, float) or not math.isfinite(v) for v in values):
            raise ValueError(f'{field} needs one finite number per market')
        return values

    if any(v < 0 or v + standard.STRESS_FEE_BPS >= 10_000 for v in numbers(doc, 'extra_fee_bps')):
        raise ValueError('each extra fee must be nonnegative and leave the total fee below 100%')
    _series(doc['posts'], 'posts')
    for post in doc['posts']:
        _fields(post, {'ms', 'target'})
        if math.fsum(map(abs, numbers(post, 'target'))) > 1:
            raise ValueError('the sum of absolute target weights exceeds 1')
    bars = doc['bars']
    _series(bars, 'bars')
    if len(bars) < 2:
        raise ValueError('provide at least two closes')
    for i, bar in enumerate(bars):
        required = {'ms', 'close', 'funding'} if i else {'ms', 'close'}
        _fields(bar, required, {'tradable', 'payout'} if i else {'tradable'})
        if min(numbers(bar, 'close')) <= 0:
            raise ValueError('closing prices must be positive')
        if i:
            numbers(bar, 'funding')
        if 'payout' in bar and min(numbers(bar, 'payout')) < 0:
            raise ValueError('a settlement price cannot be negative')
        if 'tradable' in bar:
            flags = bar['tradable']
            if not isinstance(flags, list) or len(flags) != len(names) or any(type(x) is not bool for x in flags):
                raise ValueError('tradable needs one true or false per market')


def _trade(held, wanted, live, fees):
    """Keep frozen dollar amounts fixed. The budget for a new order is what remains after paying its fees."""
    def charge(book):
        return math.fsum(abs(x - old) * fee for x, old, fee in zip(book, held, fees))

    if all(on or x == old == 0 for on, x, old in zip(live, wanted, held)):
        return wanted, 1 - charge(wanted)
    if not any(live):
        return held, 1.0
    fixed = math.fsum(abs(old) for old, on in zip(held, live) if not on)
    gross = math.fsum(abs(x) for x, on in zip(wanted, live) if on)

    def orders(capital):
        scale = min(capital, max(0.0, capital - fixed) / gross) if gross else 0.0
        return [scale * x if on else old for on, x, old in zip(live, wanted, held)]

    # The fee is piecewise linear. Each slope has magnitude below one, so there is at most one solution.
    # Check the upper endpoint too. A nonzero fee can round away at full capital.
    full = orders(1)
    if 1 - charge(full) == 1:
        return full, 1.0
    if charge(orders(0)) >= 1:
        raise ValueError('capital cannot cover closing fees')
    low, high = 0.0, 1.0
    while low < (mid := (low + high) / 2) < high:
        if mid + charge(orders(mid)) <= 1:
            low = mid
        else:
            high = mid
    return [x / low for x in orders(low)], low


def _curve(bars, posts, fees, require_valued):
    zero = [0.0] * len(fees)
    held, target, requested = zero, zero, zero
    entry = zero.copy()
    stopped = [False] * len(fees)
    cap = standard.SHORTS['cap_pct'] / 100
    squeeze = 1 + standard.SHORTS['squeeze_pct'] / 100
    index, equity, curve = 0, 1.0, [1.0]
    for bar, end in zip(bars, bars[1:]):
        while index < len(posts) and posts[index]['ms'] < bar['ms']:
            requested = posts[index]['target']
            index += 1
        live = bar.get('tradable', [True] * len(fees))
        # A newly frozen position can leave less room for the other legs. Size those
        # against the remaining capital and remember its last target until it can trade.
        new = zero.copy()
        for j, on in enumerate(live):
            if on:
                stopped[j] = requested[j] < 0 and (
                    stopped[j] or (held[j] < 0 and bar['close'][j] >= squeeze * entry[j]))
                new[j] = 0.0 if stopped[j] else max(-cap, requested[j])
        # Repeating a target leaves that position to drift, even when another market trades.
        if new != target:
            wanted = [x if x != old else h for x, old, h in zip(new, target, held)]
            filled, capital = _trade(held, wanted, live, fees)
            equity *= capital
            for j, on in enumerate(live):
                if filled[j] < 0 <= held[j]:
                    entry[j] = bar['close'][j]
                if not on:
                    new[j] = target[j]
                elif not math.isclose(filled[j], wanted[j], rel_tol=1e-12, abs_tol=1e-14):
                    new[j] = filled[j]
            target, held = new, filled
        payout = end.get('payout', zero)
        moves = []
        for j, h in enumerate(held):
            price = payout[j] or end['close'][j]
            if h < 0 and price >= standard.LIQUIDATION * entry[j]:
                price = standard.LIQUIDATION * entry[j]
                stopped[j] = True
            moves.append(price / bar['close'][j] - 1)
        step = math.fsum(h * r for h, r in zip(held, moves)) - math.fsum(h * f for h, f in zip(held, end['funding']))
        if not math.isfinite(step):
            raise ValueError('the move exceeds the range of the calculation')
        if equity <= 0 or step <= -1:
            return curve + [0.0] * (len(bars) - len(curve))
        equity *= 1 + step
        if not math.isfinite(equity):
            raise ValueError('the prices or payments exceed the range of the calculation')
        curve.append(equity)
        # Keep the order of operations. Rounding a full frozen holding down can open a spurious short.
        held = [h * (1 + r) / (1 + step) if not paid and not stop else 0.0
                for h, r, paid, stop in zip(held, moves, payout, stopped)]
        target = [0.0 if paid else x for x, paid in zip(target, payout)]
    if require_valued and any(h and not on for h, on in zip(held, bars[-1].get('tradable', ()))):
        raise ValueError('an open position has no executable price at the final close')
    return curve


def replay(doc: dict, *, require_valued: bool = False) -> dict:
    """Equity at each close, before any orders there. Both cost levels start with one unit of capital."""
    try:
        _check(doc)
        bars = doc['bars']
        curves = []
        for rate in (standard.FEE_BPS, standard.STRESS_FEE_BPS):
            fees = [rate / 10_000 + extra / 10_000 for extra in doc['extra_fee_bps']]
            curves.append({'fee_bps': rate, 'equity': _curve(bars, doc['posts'], fees, require_valued)})
        return {'ms': [bar['ms'] for bar in bars], 'curves': curves}
    except OverflowError:
        raise ValueError('a number is too large for the calculation') from None
