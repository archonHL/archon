"""Replay the published market rules on the original clocks. No accounts, store or network."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from functools import cached_property
from datetime import datetime, timezone
from typing import Callable, Sequence

import numpy as np

from . import _breakout as breakout
from . import _trend as trend
from . import record
from . import windows as stores
from ._prices import (
    BTC,
    VOL_BLOCK,
    StandardError,
    _SlotVol,
    _at_close,
    _bars,
    _book_vol,
    _breadth_scale,
    _byte_view,
    _capped,
    _charge,
    _digest,
    _due,
    _ends,
    _gated,
    _halflife,
    _headed,
    _inverse,
    _own_paths,
    _partial_trade,
    _period,
    _queue,
    _rank_ties,
    _rolling,
    _sleeve_allocation,
    _window_volatility,
    btc_fall_pct,
    btc_trend,
    burst_exposure,
    dips_exposure,
    flush_exposure,
    from_row,
    revert_exposure,
    universe,
    xs_exposure,
)
from .definition import (
    CLASSES,
    FLOW_BASE_DAYS,
    MAX_LEVERAGE,
    SCALE_BAND,
    SCALE_DAYS,
    SCALE_LEAST,
    SCALE_MOST,
    Procedure,
)
from .panel import MASK
from .score import _Incoming, chain, daily_log, drawdown_pct, equal_book, hold_chain, return_pct, utc
from .standard import (
    FEE_BPS,
    FIT_DAYS,
    LIQUIDATION,
    STRESS_FEE_BPS,
    YEAR_DAYS,
)
from .windows import DAY_MS


@dataclass
class Panel:
    names: list[str]
    grid: np.ndarray
    close: np.ndarray
    funding: np.ndarray
    first: np.ndarray
    last: np.ndarray
    funded: np.ndarray
    interval: str
    venue: str
    extra_fee_bps: float | np.ndarray = 0.0
    volume: np.ndarray | None = None
    taker: np.ndarray | None = None
    classes: list | None = None

    trading: np.ndarray | None = None
    observed: np.ndarray | None = None
    events: dict[int, tuple[int, float]] = field(default_factory=dict)
    funding_known = None
    replayed = None
    strict = False

    @cached_property
    def paid_at(self) -> np.ndarray:
        at = np.full(len(self.names), -1, int)
        for j, (stamp, _) in self.events.items():
            if self.grid[0] - stores.width_ms(self.interval) < stamp <= self.grid[-1]:
                at[j] = self.grid.searchsorted(stamp)
        return at

    @cached_property
    def payouts(self) -> dict[int, np.ndarray]:
        prices = {}
        for j in np.flatnonzero(self.paid_at >= 0):
            t = int(self.paid_at[j])
            if t not in prices:
                prices[t] = np.zeros(len(self.names))
            prices[t][j] = self.events[j][1]
        return prices

    def settled(self, t: int, members: np.ndarray) -> np.ndarray | None:
        return self.payouts[t][members] if t in self.payouts else None

    def unpriced(self, a: int, b: int, bought: np.ndarray) -> np.ndarray:
        """Which names in an equal hold still need a price at b. A payout after entry leaves cash."""
        if self.trading is None:
            return np.empty(0, dtype=int)
        at = self.paid_at[bought]
        return bought[~self.trading[b, bought] & ~((a < at) & (at <= b))]

    def require_resize(self, t: int, columns: np.ndarray) -> None:
        """A simultaneous transfer cannot close or move inventory that has no executable mark."""
        if self.observed is not None:
            missing = columns[~self.observed[t, columns]]
            if len(missing):
                raise StandardError(f'{self.names[int(missing[0])]} cannot be resized at {utc(self.grid[t])}; '
                                    'unresolved valuation without an executable close')

    def fees(self, fee: float, cols, costs=None, row=None):
        if costs:
            raise StandardError('only fixed charges are supported')
        extra = self.extra_fee_bps
        if np.ndim(extra) == 0:
            return fee + extra / 10_000
        return fee + extra[cols] / 10_000

    def digest(self) -> str:
        return _digest(self.market_bytes())

    def market_bytes(self):
        """The exact byte stream named by panel_sha256, in store order."""
        yield json.dumps([self.venue, self.interval, self.names]).encode()
        for a in (self.grid, self.close, self.funding):
            yield _byte_view(np.ascontiguousarray(a))
        if self.trading is not None:
            yield MASK
            yield _byte_view(np.ascontiguousarray(self.trading))
            for j in np.flatnonzero(self.paid_at >= 0):
                yield json.dumps([self.names[j], *self.events[j]]).encode()

    def inputs_digest(self, fields: Sequence[str]) -> str:
        """The extra inputs declared by Procedure.panel_inputs, in market order on this panel.

        Frame each field by its name, representation, shape and byte length. Numerical values use little-endian
        float64 in row-major order. Uniform charges have the same representation as equivalent per-market fees.
        """
        return _digest(self.input_bytes(fields))

    def input_bytes(self, fields: Sequence[str]):
        """The exact byte stream named by inputs_sha256, including its field headers."""
        yield b'archon-panel-inputs-v1\0'
        for name in sorted(fields):
            value = getattr(self, name)
            if name == 'extra_fee_bps':
                value = np.broadcast_to(value, (len(self.names),))
            if value is None or name == 'classes':
                raw = json.dumps(value, separators=(',', ':')).encode()
                header = [name, 'json', len(raw)]
            else:
                array = np.ascontiguousarray(value, dtype='<f8')
                raw = _byte_view(array)
                header = [name, 'f8le', array.shape, len(raw)]
            yield json.dumps(header, separators=(',', ':')).encode() + b'\0'
            yield raw


def gate_open(proc: Procedure, panel: Panel, allowed: np.ndarray, lo: int = 0) -> np.ndarray | None:
    if not proc.gates:
        return None
    T, M = panel.close.shape
    G = np.ones((T - lo, M))
    for g in proc.gates:
        bars = _bars(g['days'], proc.interval)
        if g['kind'] == 'btc_sma':
            G *= (btc_trend(panel, bars)[lo:] > 0)[:, None]
        elif g['kind'] == 'btc_fall':
            G *= (btc_fall_pct(panel, bars)[lo:] <= g['max_fall_pct'])[:, None]
        elif g['kind'] == 'breadth':
            with np.errstate(invalid='ignore'):
                G *= (breadth(panel, bars, allowed, lo) * 100 >= g['min_pct'])[:, None]
        else:
            paid, _ = _running(panel, 'funding', lambda r: panel.funding[r:])
            trail, s = np.full(G.shape, np.inf), max(lo, bars)
            if bars < T:
                trail[s - lo :] = paid[s:T] - paid[s - bars : T - bars]
            known = np.arange(lo, T)[:, None] - bars >= panel.funded[None, :]
            permitted = known & (trail / g['days'] * YEAR_DAYS * 100 <= g['max_apr_pct'])
            G *= permitted
    return G


def members_at(proc: Procedure, panel: Panel, i0: int, later: bool = True) -> np.ndarray:
    if proc.sleeves:
        held = np.zeros(len(panel.names), bool)
        for _, sleeve in proc.sleeves:
            held[members_at(sleeve, panel, i0, later)] = True
        return np.flatnonzero(held)
    at_close = _at_close(panel, np.arange(len(panel.names)), i0)
    seed = np.maximum(panel.first + proc.warm_bars, panel.funded)
    eligible = (seed <= i0) & at_close
    allowed = universe(proc, panel)
    if proc.family == 'listing':
        if panel.venue not in (record.HYPERLIQUID, record.HYPERLIQUID_ALL):
            raise StandardError('listing requires a Hyperliquid daily archive')
        if later:
            young = seed < panel.first + max(_bars(c['days'], proc.interval) for c in proc.grid)
            eligible |= (seed > i0) & (seed <= panel.last) & young
    out = np.flatnonzero(allowed & eligible)
    if proc.liquid and len(out) > proc.liquid['markets']:
        if panel.volume is None:
            raise StandardError('the liquid rule reads traded value, which this panel does not hold')
        n = _bars(proc.liquid['days'], proc.interval)
        mean = panel.volume[max(i0 - n + 1, 0) : i0 + 1, out].mean(axis=0)
        out = np.sort(out[np.lexsort((out, -mean))[: proc.liquid['markets']]])
    return out


def leaves(proc: Procedure) -> list[Procedure]:
    return [leaf for _, child in proc.sleeves for leaf in leaves(child)] if proc.sleeves else [proc]


def first_row(proc: Procedure, panel: Panel) -> int:
    try:
        held = np.logical_or.reduce([universe(leaf, panel) for leaf in leaves(proc)])
    except StandardError:
        return 0  # the judge says why, on the whole panel
    if BTC in panel.names:
        held[panel.names.index(BTC)] = True
    if not held.any():
        return 0  # nothing to trade: the judge refuses it, on the whole panel
    start = min(len(panel.grid) - 1, max(int(panel.first[held].min()) - 2 * proc.lookback, 0))
    day = datetime.fromtimestamp(panel.grid[start] / 1000, tz=timezone.utc)
    half = datetime(day.year, 1 if day.month < 7 else 7, 1, tzinfo=timezone.utc)
    return int(np.searchsorted(panel.grid, int(half.timestamp() * 1000)))


def _positions(proc, params, panel, i0, i1, members, fee, memo, incoming=None):
    held = np.zeros((i1 - i0 + 1, len(members)))
    return window_book(proc, params, panel, i0, i1, members, fee, memo, held, incoming=incoming), held


def _sleeve_part(proc, params, panel, i0, i1, members, fee, memo, history, *, settle=False, segment=None):
    incoming = _Incoming() if settle else None
    curve, held = _positions(proc, params, panel, i0, i1, members, fee, memo, incoming)
    if segment is not None:
        curve = segment  # The walk's chosen curve includes the cost of switching cells.
    full = np.zeros((i1 - i0 + 1, len(panel.names)))
    full[:, members] = held
    if incoming is not None:
        incoming.changes = {r: (members[cols], weights) for r, (cols, weights) in incoming.changes.items()}
    return curve, full, history, incoming


def _fixed(proc: Procedure, panel: Panel, i0: int, i1: int, fee: float, memo: dict, *, settle=False) -> dict:
    out, kept = {}, memo.setdefault('fixed', {})
    for name, sleeve in proc.sleeves:
        if len(sleeve.grid) != 1:
            raise StandardError(f'outside the walk-forward a portfolio trades one cell of each sleeve; pin {name}')
    rows = {
        name: c if (c := first_row(sleeve, panel)) <= i0 else 0
        for name, sleeve in proc.sleeves
    }
    held = {(sleeve.hash, rows[name]) for name, sleeve in proc.sleeves}
    for key in [k for k in kept if k[0] != 'paths' and k not in held]:
        del kept[key]
    version = memo['replay_version']
    for name, sleeve in proc.sleeves:
        c = rows[name]
        part, j0, j1 = from_row(panel, c), i0 - c, i1 - c
        paths = _own_paths(memo, panel, sleeve.interval) if c == 0 else kept.setdefault(('paths', c), {})
        mem = members_at(sleeve, part, j0)
        sub = {**kept.get((sleeve.hash, c), {}), 'paths': paths, 'replay_version': version}
        made = _sleeve_part(sleeve, sleeve.grid[0], part, j0, j1, mem, fee, sub, np.zeros(0), settle=settle)
        out[name] = made
        kept[sleeve.hash, c] = {k: v for k, v in sub.items() if not isinstance(k, tuple)}
    return out


def window_book(
    proc: Procedure,
    params: dict,
    panel: Panel,
    i0: int,
    i1: int,
    members: np.ndarray,
    fee: float,
    memo: dict,
    held: np.ndarray | None = None,
    *,
    incoming: _Incoming | None = None,
) -> np.ndarray:
    if proc.tranches:
        return tranched(proc, params, panel, i0, i1, members, fee, memo, held)
    if proc.sleeves and proc.gates:
        return gated(proc, params, panel, i0, i1, members, fee, memo, held, incoming=incoming)
    if 'top_per_side' in proc.construction:
        return concentrated(proc, params, panel, i0, i1, members, fee, memo, held, incoming=incoming)
    if 'book_vol_pct' in proc.construction:
        return scaled(proc, params, panel, i0, i1, members, fee, memo, held, incoming=incoming)
    kind = proc.construction['kind']
    if kind == 'sleeves':
        parts = memo.get(('parts', fee))
        found = (
            {n: parts[n][i0] for n, _ in proc.sleeves}
            if parts is not None else _fixed(proc, panel, i0, i1, fee, memo, settle=incoming is not None)
        )
        return portfolio(proc, params, panel, i0, i1, members, fee, found, held, incoming=incoming)
    X = exposure(proc, params, panel, i0, i1, members, memo)
    vol, share = memo['vol'], memo['breadth']
    if kind == 'equal':
        return equal_book(panel, X, i0, i1, members, fee, held, proc.short_rules.get('cap_pct', 0) / 100,
                          incoming=incoming)
    if kind == 'slots':
        return slots(proc, panel, X, i0, i1, members, fee, held, incoming=incoming)
    if kind == 'legs':
        return legs(proc, panel, X, i0, i1, members, fee, held)
    if kind == 'slot_vol_target':
        return slot_weights(proc, panel, X, i0, i1, members, fee, vol, share, held, incoming=incoming)
    return weights(proc, panel, X, i0, i1, members, fee, vol, held, incoming=incoming)


def gated(
    proc: Procedure,
    params: dict,
    panel: Panel,
    i0: int,
    i1: int,
    members: np.ndarray,
    fee: float,
    memo: dict,
    held: np.ndarray | None = None,
    *,
    incoming: _Incoming | None = None,
) -> np.ndarray:
    if 'book_open' not in memo:  # no window or cost changes it
        memo['book_open'] = gate_open(proc, panel, members)[:, 0] > 0
    settled = _Incoming() if proc.replay else None
    C, H = _positions(proc.ungated, params, panel, i0, i1, members, fee, memo, settled)
    on, fees = memo['book_open'][i0 : i1 + 1], panel.fees(fee, members)
    P, F, flat = panel.close[i0 : i1 + 1, members], panel.funding[i0:i1, members], np.zeros(len(members))
    open_now, equity, out = False, 1.0, [1.0]
    for r in range(len(C)):
        if settled is not None and C[r] == 0:
            # Cash outside the gate survives a complete loss inside it.
            if held is not None:
                held[r:] = 0.0
            return np.array(out + [equity] * (len(C) - 1 - r))
        into = settled.at(r, H[r]) if settled is not None and r in settled.losses else None
        open_next = on[r]
        if r and open_next != open_now:  # The book pays its own entry at i0.
            payout = panel.payouts.get(i0 + r)
            paid = payout[members] if payout is not None else None
            if panel.observed is not None:
                moving = H[r] if open_next else H[r - 1]
                if into is not None:
                    moving = np.logical_or(moving, into) if open_next else into
                if paid is not None:
                    moving = np.where(paid, 0, moving)
                if not panel.observed[i0 + r, members[moving != 0]].all():
                    open_next = open_now
            if open_next != open_now:
                if into is None:
                    into, _ = _drift(H[r - 1], 1.0, np.nan_to_num(P[r] / P[r - 1] - 1), F[r - 1], P, r - 1, flat,
                                     settled=paid)
                equity *= 1 - _charge(np.abs(into), fees)
        if held is not None:
            held[r] = H[r] if open_next else 0.0
            if incoming is not None:
                if open_now and r in settled.losses:
                    incoming.losses.add(r)
                incoming.record(r, settled.at(r, H[r]) if open_now else flat, held[r])
        open_now = open_next
        if r == len(C) - 1:
            break
        if open_now and C[r] > 0:  # a book wiped out before it was entered holds nothing, and its cash stays
            equity *= C[r + 1] / C[r]
        if equity <= 0:
            return np.array(out + [0.0] * (len(C) - 1 - r))
        out.append(equity)
    return np.array(out)


def portfolio(
    proc: Procedure,
    params: dict,
    panel: Panel,
    i0: int,
    i1: int,
    members: np.ndarray,
    fee: float,
    parts: dict,
    held: np.ndarray | None = None,
    *,
    incoming: _Incoming | None = None,
) -> np.ndarray:
    c = proc.construction
    names = [n for n, _ in proc.sleeves]
    C = np.stack([parts[n][0] for n in names], axis=1)
    H = np.stack([parts[n][1][:, members] for n in names], axis=0)  # sleeve x row x member
    days = [list(parts[n][2]) for n in names]
    if incoming is not None:
        settled = [parts[n][3] for n in names]
        incoming.losses.update(r for rows in settled for r in rows.losses)
        changed = {r for rows in settled for r in rows.changes}
    gross = np.array([p.trade_gross for _, p in proc.sleeves])
    target = params['target_vol_pct'] / 100
    g = panel.grid
    V, equity, mark, reserve, out = np.zeros(len(names)), 1.0, 0, 0.0, [1.0]
    masked = panel.trading is not None
    with np.errstate(divide='ignore', invalid='ignore'):
        # A new allocation to a liquidated component stays in cash until the next book.
        flat = (C[:-1] == 0) & (C[1:] == 0) if masked else 0.0
        steps = np.where(C[:-1] > 0, C[1:] / C[:-1], flat)
    losses = (steps == 0).any(axis=1)
    f = None  # Every reset pays the rates in force at i0. An untouched book needs no quote.
    for t in range(i0, i1 + 1):
        r = t - i0
        if r and g[t] % DAY_MS == 0:
            with np.errstate(divide='ignore', invalid='ignore'):
                for d, lr in zip(days, np.log(np.maximum(C[r], 1e-12) / np.maximum(C[mark], 1e-12))):
                    d.append(float(lr))
            mark = r
        rebalance = _due(panel, t, i0, c['rebalance'])
        before = None
        if r and incoming is not None and (rebalance or r in changed):
            # A loss in a sibling can make the parent gate need these pre-trade balances.
            prior = H[:, r].copy()
            for j, rows in enumerate(settled):
                if r in rows.changes:
                    prior[j] = rows.at(r, parts[names[j]][1][r])[members]
            before = V @ prior / equity
        if rebalance:
            a, k = _sleeve_allocation(days, c, target)
            full_gross = float(a @ gross)
            if masked:
                # Take the difference per sleeve to preserve exact zero when fully invested.
                reserve_share = max(1 - k, float(a @ (gross - c['max_gross'])) / full_gross)
            k = min(k, c['max_gross'] / full_gross)
            new = k * a * equity
            live = None
            if r and masked:
                live = ((H[:, r] == 0) | panel.observed[t, members]).all(axis=1)
            if live is None or live.all():
                if r:
                    if f is None:
                        f = panel.fees(fee, members)
                    equity -= (
                        f * float(np.abs(new - V) @ np.abs(H[:, r]).sum(axis=1))
                        if np.ndim(f) == 0
                        else float(np.abs(new - V) @ (np.abs(H[:, r]) @ f))
                    )
                V = k * a * equity
                if masked:
                    reserve = reserve_share * equity
            elif live.any():
                # A frozen holding keeps its capital. Only executable sleeves can resize.
                same = reserve == reserve_share * equity and np.array_equal(V * a[0], a * V[0])
                if not same:
                    if f is None:
                        f = panel.fees(fee, members)
                    costs = f * np.abs(H[:, r]).sum(axis=1) if np.ndim(f) == 0 else np.abs(H[:, r]) @ f
                    equity = math.fsum((reserve, *V))
                    V, equity, capped = _partial_trade(k * a, V, costs, live, c['max_gross'], equity, gross)
                    if capped:
                        reserve = math.fsum(V * (gross - c['max_gross'])) / c['max_gross']
                    else:
                        reserve = math.fsum((reserve_share * equity, *(k * a * equity - V)))
        if held is not None:
            held[r] = np.tensordot(V, H[:, r], axes=1) / equity if equity > 0 else 0.0
            if before is not None:
                incoming.record(r, before, held[r])
        if t == i1:
            break
        step = steps[r]
        remaining = V * step
        if masked and losses[r]:
            if incoming is not None:
                incoming.losses.add(r + 1)
            equity = math.fsum((reserve, *remaining))
        else:
            equity += float(V @ (step - 1))
        if equity <= 0:
            return np.array(out + [0.0] * (i1 - t))
        V = remaining
        out.append(equity)
    return np.array(out)


def _packed(X: np.ndarray) -> np.ndarray:
    # Keep all fractional positions. Store exact unit positions in one byte.
    if X.dtype == np.int8:
        return X
    with np.errstate(invalid='ignore'):
        small = X.astype(np.int8)
    return small if np.array_equal(small, X) else X


def rule_path(
    proc: Procedure, params: dict, panel: Panel, memo: dict, members: Sequence[int] | None = None
) -> np.ndarray:
    """One shared rule path, ``_packed``. A market-by-market rule fills columns as its callers need them."""
    cell = json.dumps(params, sort_keys=True)
    paths = memo.setdefault('paths', {})
    if rule := RULES.get(proc.family):
        # These rules compute the entire panel. Keep only the latest cell per family across sleeves.
        identity = (proc.hash, cell)
        saved = paths.get(proc.family)
        if saved is None or saved[0] != identity:
            saved = paths[proc.family] = (identity, _packed(rule(proc, params, panel)))
        return saved[1]
    key = (proc.family, cell, proc.warm_bars, proc.sides)
    path, known = paths[key] if key in paths else (None, set())
    wanted = {j for j, name in enumerate(panel.names) if not proc.markets or name in proc.markets}
    if members is not None:
        wanted.update(members)
    missing = wanted - known
    if missing or path is None:
        full = np.zeros(panel.close.shape) if path is None else path.astype(float)
        market_exposure(proc, params, panel, sorted(missing), full)
        path, known = paths[key] = _packed(full), known | missing
    # A gated copy must be refreshed if a later explicit member override needs another column.
    memo.setdefault('path_members', {})[cell] = known.copy()
    return path


def flow_exposure(
    proc: Procedure, params: dict, panel: Panel, i0: int, i1: int, members: np.ndarray, head: np.ndarray | None = None
) -> np.ndarray:
    if panel.volume is None:
        raise StandardError('flow reads traded value, which this panel does not hold')
    signal, L, every, q = (params['signal'], params['bars'], params['every'], params['q'])
    base, width, M = (_bars(FLOW_BASE_DAYS, proc.interval), stores.width_ms(proc.interval), len(panel.names))
    value = np.vstack([np.zeros((1, M)), np.cumsum(panel.volume, axis=0)])
    if signal.startswith('ti'):
        if panel.taker is None or np.isnan(panel.taker[:, members]).all():
            raise StandardError('the ti signals read taker-buy value, which this store does not record')
        taker = np.nan_to_num(panel.taker)
        bought = np.vstack([np.zeros((1, M)), np.cumsum(taker, axis=0)])
    X, x, at = _headed(panel, i0, i1, head)
    for t in range(at, i1 + 1):
        if t == i0 or panel.grid[t] // width % every == 0:
            j = members[_at_close(panel, members, t) & (t - L - base >= panel.first[members])]
            recent = value[t + 1, j] - value[t + 1 - L, j]
            before = (value[t + 1 - L, j] - value[t + 1 - L - base, j]) / base
            ok = (recent > 0) & (before > 0)
            if signal.startswith('ti'):
                ok &= ~np.isnan(panel.taker[t, j])
            j, recent, before = (j[ok], recent[ok], before[ok])
            av = np.log(recent / (L * before))
            if signal == 'condrev':
                j = j[av < np.median(av)] if len(j) else j
                score = np.log(panel.close[t, j] / panel.close[t - L, j])
            elif signal.startswith('ti'):
                share = (bought[t + 1, j] - bought[t + 1 - L, j]) / recent
                score = -share if signal == 'ti+' else share
            else:
                score = -av if signal == 'av+' else av
            x = _ends(j, score, q, M, rank_ties=_rank_ties(proc, panel))
        X[t - i0] = x
    return X


def carry_exposure(
    proc: Procedure, params: dict, panel: Panel, i0: int, i1: int, members: np.ndarray, head: np.ndarray | None = None
) -> np.ndarray:
    n, M = (_bars(params['days'], proc.interval), len(panel.names))
    paid, _ = _running(panel, 'funding', lambda r: panel.funding[r:])
    X, x, at = _headed(panel, i0, i1, head)
    for t in range(at, i1 + 1):
        if _due(panel, t, i0, 'week'):
            j = members[_at_close(panel, members, t) & (t - n >= panel.funded[members])]
            x = _ends(j, paid[t, j] - paid[t - n, j], params['q'], M, rank_ties=_rank_ties(proc, panel))
        X[t - i0] = x
    return X


def legs(
    proc: Procedure,
    panel: Panel,
    X: np.ndarray,
    i0: int,
    i1: int,
    members: np.ndarray,
    fee: float,
    held: np.ndarray | None = None,
) -> np.ndarray:
    P, F = (panel.close[i0 : i1 + 1, members], panel.funding[i0:i1, members])
    ret = np.nan_to_num(P[1:] / P[:-1] - 1)
    n = len(members)
    at_close = 'rank_ties' in proc.construction
    h, target, entry, equity, out = (np.zeros(n), np.zeros(n), np.zeros(n), 1.0, [1.0])
    rows = i1 - i0 + 1
    live_all = _trading(panel, members, np.arange(i0, i1 + 1)[:, None], at_close=at_close)
    X = np.ascontiguousarray(X[:rows, members])
    fees = panel.fees(fee, members)
    shorting = bool((X < 0).any())

    def targets(x: np.ndarray, live: np.ndarray) -> np.ndarray:
        x = np.where(live, x, 0.0)
        side = np.sign(x)
        longs, shorts = ((side > 0).sum(axis=-1, keepdims=True), (side < 0).sum(axis=-1, keepdims=True))
        return _capped(
            proc, np.where(side > 0, 0.5 / np.maximum(longs, 1), np.where(side < 0, -0.5 / np.maximum(shorts, 1), 0.0))
        )

    every = targets(X, live_all)
    changes = (every != np.vstack([target, every[:-1]])).any(axis=1).tolist()
    for t, changed in enumerate(changes, i0):
        if changed:
            new = every[t - i0]
            if t > i0:
                target = every[t - i0 - 1]
            moved = new != target
            if np.count_nonzero(moved):
                book = np.where(moved, new, h)
                filled, remaining = _weight_trade(panel, book, h, fees)
                equity *= remaining
                if shorting:
                    entry = np.where((filled < 0) & (h >= 0), P[t - i0], entry)
                h, target = (filled, new)
        if held is not None:
            held[t - i0] = h
        if t == i1:
            break
        h, equity = _drift(h, equity, ret[t - i0], F[t - i0], P, t - i0, entry if shorting else None)
        if equity <= 0:
            return np.array(out + [0.0] * (i1 - t))
        out.append(equity)
    return np.array(out)


def exposure(
    proc: Procedure, params: dict, panel: Panel, i0: int, i1: int, members: np.ndarray, memo: dict
) -> np.ndarray:
    """One cell's exposure as traded from each boundary i0..i1, per market of the panel: gated, a bar late with
    ``lag``, and under the short rules.

    ``memo`` keeps what no cost changes (signals, gates, volatility, breadth) across cells,
    windows and both cost levels. Volatility reads only the panel's closes, so it is kept with the rule paths
    (``memo['paths']``), which every procedure on the same panel shares.
    """
    if 'universe' not in memo:
        con = proc.construction
        memo['universe'] = universe(proc, panel)
        G = gate_open(proc, panel, memo['universe'])
        memo['gates'] = None if G is None else _packed(G)
        memo['vol'] = None
        memo['breadth'] = (
            breadth(panel, _bars(con['breadth_days'], proc.interval), memo['universe'])
            if con.get('breadth_days')
            else None
        )
    if 'vol_days' in proc.construction and i0 < memo.get('vol_start', len(panel.grid)):
        memo['vol_start'], memo['vol'] = _window_volatility(proc, panel, i0, memo.setdefault('paths', {}))
    cell, G = json.dumps(params, sort_keys=True), memo['gates']
    ranked = {'xsmom': xs_exposure, 'flow': flow_exposure, 'carry': carry_exposure, 'residual': residual_exposure}
    if proc.family in ranked:
        if (cell, i0, i1) not in memo:  # a book that ends on a boundary also enters the window starting there
            memo[cell, i0, i1] = _gated(
                ranked[proc.family](proc, params, panel, i0, i1, members), None if G is None else G[i0 : i1 + 1]
            )
        X = memo[cell, i0, i1]
    else:
        if cell not in memo or (
            proc.family not in RULES and not set(members) <= memo.get('path_members', {}).get(cell, set())
        ):
            memo[cell] = _packed(_gated(rule_path(proc, params, panel, memo, members), G))
        X = memo[cell][i0 : i1 + 1].astype(float)
    return _as_traded(proc, panel, X, i0, i1, members)


def short_rules(proc: Procedure, panel: Panel, X: np.ndarray, i0: int) -> np.ndarray:
    rules = proc.short_rules
    if not rules or not (X < 0).any():
        return X
    T = len(X)
    t = np.arange(T)[:, None]
    X = np.where((X < 0) & (i0 + t - panel.first[None, :] < _bars(rules['min_age_days'], proc.interval)), 0.0, X)
    P = panel.close[i0 : i0 + T]
    neg = X < 0
    begun = np.maximum.accumulate(
        np.where(neg & ~np.vstack([np.zeros((1, neg.shape[1]), bool), neg[:-1]]), t, 0), axis=0
    )
    with np.errstate(invalid='ignore'):
        hit = neg & (P >= (1 + rules['squeeze_pct'] / 100) * np.take_along_axis(P, begun, axis=0))
    stopped = np.maximum.accumulate(np.where(hit, t, -1), axis=0) >= begun
    return np.where(neg & stopped, 0.0, X)


RULES = {'burst': burst_exposure, 'revert': revert_exposure, 'flush': flush_exposure, 'dips': dips_exposure}


@dataclass(frozen=True)
class Book:
    i0: int
    i1: int
    members: np.ndarray
    curve: np.ndarray
    hold: np.ndarray
    held: np.ndarray


def book(proc, cell, panel, start_ms, end_ms, *, version, fee_bps=None, hold_unresolved=None):
    masked = version == stores.NEW_REPLAY
    if (type(version) is not int or version not in (1, 2, stores.NEW_REPLAY)
            or masked != bool(proc.replay) or masked != (panel.trading is not None)):
        raise ValueError('unsupported replay or market clock')
    memo = {'replay_version': version}
    fee = (FEE_BPS if fee_bps is None else fee_bps) / 10_000
    one = proc.pinned(cell)
    g = panel.grid
    i0 = int(np.searchsorted(g, start_ms))
    i1 = len(g) - 1 if end_ms is None else int(np.searchsorted(g, end_ms, 'right')) - 1
    if i1 < i0:
        raise ValueError(f'the store holds no bar from {utc(start_ms)}' + (f' to {utc(end_ms)}' if end_ms else ''))
    if version == 1:
        own = members = members_at(one, panel, i0)
        held = np.zeros((i1 - i0 + 1, len(own)))
        curve = window_book(one, one.grid[0], panel, i0, i1, own, fee, memo, held)
        holds = [(i0, i1, bought(one, panel, i0, own))]
    else:
        members, curve, held, holds = continued(one, panel, i0, i1, fee, memo)
        if masked and curve[-1] > 0:
            panel.require_resize(i1, members[held[-1] != 0])
    return Book(i0, i1, members, curve, hold_chain(panel, holds, fee, one.costs, unresolved=hold_unresolved), held)


def replayed_from(panel: Panel, i0: int) -> int:
    """Allow one extra day when the scoring window begins between UTC midnights."""
    return int(np.searchsorted(panel.grid, panel.grid[i0] - (SCALE_DAYS + 1) * DAY_MS))


def scaled(
    proc: Procedure,
    params: dict,
    panel: Panel,
    i0: int,
    i1: int,
    members: np.ndarray,
    fee: float,
    memo: dict,
    held: np.ndarray | None = None,
    *,
    incoming: _Incoming | None = None,
) -> np.ndarray:
    base, g = (proc.unscaled, panel.grid)
    settled = _Incoming() if incoming is not None else None
    C, H = _positions(base, params, panel, i0, i1, members, fee, memo, settled)
    iw = replayed_from(panel, i0)
    seeded = bought(proc, panel, i0, members)
    if len(seeded):
        iw = max(iw, int(panel.first[seeded].max()))
    days = []

    def replayed_days() -> list[float]:
        past = base
        shared = {k: v for k, v in memo.items() if not isinstance(k, tuple)}
        lr = list(daily_log(g[iw : i0 + 1], window_book(past, params, panel, iw, i0, members, fee, shared))[0])
        memo.update(((k, v) for k, v in shared.items() if not isinstance(k, tuple)))
        return lr

    if iw < i0:
        days = replayed_days()
    return _scaled_book(proc, panel, i0, i1, members, fee, C, H, days, bool(proc.replay), held,
                        incoming=incoming, settled=settled)


def concentrated(
    proc: Procedure,
    params: dict,
    panel: Panel,
    i0: int,
    i1: int,
    members: np.ndarray,
    fee: float,
    memo: dict,
    held: np.ndarray | None = None,
    *,
    incoming: _Incoming | None = None,
) -> np.ndarray:
    H = np.zeros((i1 - i0 + 1, len(members)))
    window_book(proc.unconcentrated, params, panel, i0, i1, members, fee, memo, H)
    n = proc.construction['top_per_side']
    W = np.array([top_weights(np.where(_trading(panel, members, i0 + r), H[r], 0.0), n) for r in range(len(H))])
    return traded_to(panel, W, i0, i1, members, fee, held, costs=proc.costs, incoming=incoming)


def _halves(proc: Procedure, panel: Panel, *, include_entry: bool = False) -> list[tuple[int, int, np.ndarray]]:
    """Half-year windows (i0, i1, members) from the first one with a market past its warm-up to the last bar.

    Members are fixed at the first close on or after each boundary (``members_at``). A live decision can
    enter a window on the final row. A fit needs at least one subsequent return.
    """
    g = panel.grid
    years = range(
        datetime.fromtimestamp(g[0] / 1000, tz=timezone.utc).year,
        datetime.fromtimestamp(g[-1] / 1000, tz=timezone.utc).year + 1,
    )
    halves = [int(datetime(y, m, 1, tzinfo=timezone.utc).timestamp() * 1000) for y in years for m in (1, 7)]
    # Several missed boundaries can map to the same close. Enter just once.
    starts = sorted({0, *(int(np.searchsorted(g, t)) for t in halves if g[0] < t <= g[-1])})
    out = []
    for i0, i1 in zip(starts, [*starts[1:], len(g) - 1]):
        if i0 == i1 and not include_entry:
            break
        # Later listings reserve columns in a running book. They cannot start its fitting year.
        if not out and proc.lists and not len(members_at(proc, panel, i0, later=False)):
            continue
        held = members_at(proc, panel, i0)
        if out or len(held):
            out.append((i0, i1, held))
    return out


def first_test(wins: list, grid) -> int | None:
    """The index of the first window that starts FIT_DAYS after the first eligible market, or None."""
    return next((w for w, (i0, _, _) in enumerate(wins) if grid[i0] >= grid[wins[0][0]] + FIT_DAYS * DAY_MS), None)


def _test_starts(proc: Procedure, panel: Panel) -> set[int]:
    """The boundaries the test windows of ``proc``'s walk-forward start at (``_select``): a portfolio's are the ones
    every sleeve it is ``fitted`` to has too. Membership only: no price is read."""
    wins = _halves(proc, panel)
    if not proc.sleeves:
        first = first_test(wins, panel.grid) if wins else None
        return set() if first is None else {i0 for i0, _, _ in wins[first:]}
    common = {i0 for i0, _, _ in wins}
    for _, sleeve in proc.sleeves:
        c = first_row(sleeve, panel)
        common &= {c + i0 for i0 in _test_starts(sleeve, from_row(panel, c))}
    return common


def tested_from(proc: Procedure, panel: Panel) -> int | None:
    """The boundary the out-of-sample record of ``proc`` starts at, or None while there is none."""
    return min(_test_starts(proc, panel), default=None)


def _history(proc: Procedure, sleeve: Procedure, panel: Panel, i0: int) -> list[tuple[int, int]]:
    """The windows a portfolio's ``sleeve`` reads its history over at boundary i0 (``started``): its test windows
    (from ``tested_from``) that reach into the last ``vol_days`` or ``risk_days`` the combiner reads, the last cut at
    i0."""
    g, c = panel.grid, proc.construction
    tested = tested_from(sleeve, panel)
    since = g[i0] - (max(c['vol_days'], c['risk_days']) + 1) * DAY_MS
    return [
        (w0, min(w1, i0))
        for w0, w1, _ in _halves(sleeve, panel)
        if tested is not None and tested <= w0 < i0 and g[w1] > since
    ]


def _spans(one, panel, i0, i1):
    live = panel.trading is not None
    spans = _halves(one, panel, include_entry=live)
    wins = [(w0, w1) for w0, w1, _ in spans if w0 < i1 or w0 == i0 or (live and w0 == i1)]
    first = max((k for k, (w0, _) in enumerate(wins) if w0 <= i0), default=None)
    if first is None:
        return [(i0, wins[0][0] if wins else i1)] + [(w0, min(w1, i1)) for w0, w1 in wins]
    return [(w0, min(w1, i1)) for w0, w1 in wins[first:]]


def _started(proc, panel, i0, i1, fee, memo, *, settle=False):
    settle = settle or bool(proc.replay and proc.gates)
    out = {}
    for name, sleeve in proc.sleeves:
        sub = {'paths': memo.setdefault('paths', {}), 'replay_version': memo['replay_version']}

        def prepare(a, b):
            if sleeve.sleeves:
                nested = _started(sleeve, panel, a, b, fee, sub, settle=settle)
                sub['parts', fee] = {n: {a: part} for n, part in nested.items()}
            return members_at(sleeve, panel, a)

        segs, at = [], []
        for w0, end in _history(proc, sleeve, panel, i0):
            mem = prepare(w0, end)
            curve = window_book(sleeve, sleeve.grid[0], panel, w0, end, mem, fee, sub)
            segs.append(curve)
            at.append(panel.grid[w0 + bool(at) : end + 1])
        days = daily_log(np.concatenate(at), chain(segs))[0] if segs else np.zeros(0)
        mem = prepare(i0, i1)
        out[name] = _sleeve_part(sleeve, sleeve.grid[0], panel, i0, i1, mem, fee, sub, days, settle=settle)
    return out


def continued(one, panel, i0, i1, fee, memo):
    spans = _spans(one, panel, i0, i1)
    admitted = [members_at(one, panel, w0) for w0, _ in spans]
    cols = np.unique(np.concatenate(admitted)).astype(int)
    b0, at = spans[0][0], {int(c): k for k, c in enumerate(cols)}
    held, segs, holds = np.zeros((i1 - b0 + 1, len(cols))), [], []
    memo.setdefault('paths', {})
    for (w0, w1), mem in zip(spans, admitted):
        if panel.trading is not None and segs and segs[-1][-1] == 0:
            segs.append(np.zeros(w1 - w0 + 1))
        else:
            sub = memo
            if one.sleeves:
                sub = dict(memo)
                sub['parts', fee] = {n: {w0: p} for n, p in _started(one, panel, w0, w1, fee, sub).items()}
            h = np.zeros((w1 - w0 + 1, len(mem)))
            seg = window_book(one, one.grid[0], panel, w0, w1, mem, fee, sub, h)
            segs.append(sold_late(panel, seg, w0, cols, held[w0 - b0], fee, one.costs))
            held[w0 - b0 :] = 0.0
            held[w0 - b0 : w1 - b0 + 1, [at[int(j)] for j in mem]] = h
        seed = max(w0, i0)
        owned = bought(one, panel, w0, mem)
        live = panel.trading[seed, owned] if panel.trading is not None else ~np.isnan(panel.close[seed, owned])
        holds.append((seed, w1, owned[live]))
    curve, held = chain(segs)[i0 - b0 :], held[i0 - b0 :]
    if panel.trading is not None:
        if curve[0] == 0:
            raise StandardError('the portfolio has zero opening capital')
        held[curve == 0] = 0.0
    return cols, curve / curve[0], held, holds


def fixed_charges(venue, names, extra) -> bool:
    """The original combined store charged each prefixed market the same extra fee."""
    if venue == record.HYPERLIQUID:
        return not np.any(extra) and all(':' not in name for name in names)
    return venue == record.HYPERLIQUID_ALL and all(
        amount == (stores.HIP3_EXTRA_FEE_BPS if ':' in name else 0)
        for name, amount in zip(names, np.broadcast_to(extra, len(names)))
    )


def _load(names, grid, interval, venue, prices, fields, inputs, execution=None):
    """Allocate aligned arrays even when the length of the preceding JSON isn't divisible by eight."""
    rows, cols = len(grid), len(names)
    if venue not in (record.HYPERLIQUID, record.HYPERLIQUID_ALL) or sorted(fields) != inputs:
        raise ValueError('unsupported venue or strategy inputs')
    values = {}
    for name, (encoding, shape, data) in fields.items():
        if name == 'classes':
            value = json.loads(data.tobytes())
            if (
                encoding != 'json'
                or shape
                or not isinstance(value, list)
                or len(value) != cols
                or any(v is not None and v not in CLASSES for v in value)
            ):
                raise ValueError('expected an asset class or null for each market')
        else:
            dims = [cols] if name == 'extra_fee_bps' else [rows, cols]
            if (
                name not in ('extra_fee_bps', 'volume', 'taker')
                or encoding != 'f8le'
                or shape != [dims]
                or len(data) != 8 * math.prod(dims)
            ):
                raise ValueError('invalid market input shape')
            value = np.frombuffer(data, dtype='<f8').copy().reshape(dims)
            if name == 'extra_fee_bps':
                if not np.isfinite(value).all() or (value < 0).any():
                    raise ValueError('invalid trading charge')
                if (value == value[0]).all():
                    value = float(value[0])
        values[name] = value
    if (grid % stores.width_ms(interval)).any():
        raise ValueError('a market close is off the registered clock')
    close, funding = np.frombuffer(prices, dtype='<f8').copy().reshape(2, rows, cols)
    valid = np.isfinite(close)
    first = valid.argmax(0)
    last = rows - 1 - valid[::-1].argmax(0)
    missing = ~valid.any(0)
    if execution is not None:
        flags, events = execution
        trading = np.frombuffer(flags, dtype='?').copy().reshape(rows, cols)
        if not fixed_charges(venue, names, values['extra_fee_bps']) or (trading & ~valid).any():
            raise ValueError('replay 5 needs priced trades and the fixed charge for each market')
        volume = values.get('volume')
        if volume is not None:
            executable = volume > 0
            # A trade and a later forced payout may share a bar. Keep the trade in the volume history.
            for j, (stamp, _) in events.items():
                executable[grid.searchsorted(stamp), j] = False
            if not np.isfinite(volume).all() or (volume < 0).any() or not np.array_equal(executable, trading):
                raise ValueError('replay 5 traded value disagrees with the trading flags and payouts')
        first[missing], last[missing] = rows, -1
        values.update(trading=trading, observed=trading, events=events)
    if (
        (execution is None and missing.any())
        or np.isinf(close).any()
        or (close[valid] <= 0).any()
        or not np.all(valid.sum(0) == np.maximum(last - first + 1, 0))
        or not np.isfinite(funding).all()
    ):
        raise ValueError('unsupported price or funding coverage')
    return Panel(names, grid, close, funding, first, last, first.copy(), interval, venue, **values)


def figures(b, fee):
    """Returns and worst falls in percentage points, including the passive comparison."""
    return {
        'fee_bps': fee,
        'return_pct': return_pct(b.curve),
        'drawdown_pct': drawdown_pct(b.curve),
        'hold_return_pct': return_pct(b.hold),
        'hold_drawdown_pct': drawdown_pct(b.hold),
    }


def registered(opened, closed, doc, header, data, at, rows, fields, execution):
    """Decode the authenticated definition and the exact market inputs of its chosen cell."""
    version = stores.bound(opened, doc)
    if (version == stores.NEW_REPLAY) != (execution is not None):
        raise ValueError('the replay and market clock disagree')
    proc = Procedure.from_json(doc, venue=header[0])
    if proc.hash != opened['procedure_hash']:
        raise ValueError('the reconstructed strategy differs from its registration')
    if (proc.replay and closed.get('market_archive') is not True
            and (proc.tranches or proc.sleeves or proc.family in ('flush', 'residual', 'listing')
                 or 'book_vol_pct' in proc.construction
                 or proc.construction['kind'] == 'inverse_vol'
                 or header[0] == record.HYPERLIQUID_ALL
                 or any(g['kind'] == 'funding' for g in proc.gates))):
        raise ValueError('the closing line does not confirm funding coverage')
    cell = opened['cell']
    one = proc.pinned(cell)
    venue, interval, names = header
    raw = memoryview(data)
    grid = np.frombuffer(raw, dtype='<i8', count=rows, offset=at).copy()
    start = at + 8 * rows
    prices = raw[start : start + 16 * rows * len(names)]
    panel = _load(names, grid, interval, venue, prices, fields, one.panel_inputs, execution)
    hashes = {'panel_sha256': panel.digest(), 'inputs_sha256': panel.inputs_digest(one.panel_inputs)}
    if any(closed['paper'][key] != value for key, value in hashes.items()):
        raise ValueError('the decoded market inputs differ from the published ones')
    return proc, panel, version, hashes


def recompute(opened, paper, proc, panel, version, hashes):
    """Use both costs on the same book definition. Only the ordinary paper was issued."""
    grid, cell = panel.grid, opened['cell']
    args = proc, cell, panel, opened['start_ms'], opened['end_ms']
    missing = []
    b = book(*args, version=version, hold_unresolved=missing)
    ordinary = {
        'first_close_utc': utc(grid[b.i0]),
        'last_close_utc': utc(grid[b.i1]),
        'bars': b.i1 - b.i0,
        'markets': len(b.members),
        **figures(b, FEE_BPS),
        **hashes,
        **({'hold_unresolved_marks': sorted(missing)} if missing and 'hold_unresolved_marks' in paper else {}),
    }
    if json.dumps(ordinary, allow_nan=False, sort_keys=True) != json.dumps(paper, allow_nan=False, sort_keys=True):
        different = sorted(
            k for k in ordinary.keys() | paper.keys() if json.dumps(ordinary.get(k)) != json.dumps(paper.get(k))
        )
        raise ValueError('replay differs from the issued result in ' + ', '.join(different))
    stress = book(*args, version=version, fee_bps=STRESS_FEE_BPS)
    return {'paper': ordinary, 'stress': figures(stress, STRESS_FEE_BPS)}


def _running(panel: Panel, name: str, rows, cols=None) -> tuple[np.ndarray, object]:
    """The running sums of ``rows(0)``, the panel's rows from the first, under a row of zeros, and which of its columns
    are ``cols``. A replay kept to carry on (``Replayed``) sums every column once and adds only new rows to the sums it
    has: the same additions in the same order, so the same floats."""
    if panel.replayed is not None:
        return panel.replayed.running(name, rows), slice(None) if cols is None else np.flatnonzero(cols)
    a = rows(0) if cols is None else rows(0)[:, cols]
    if a.dtype != float or len(a) < 2:
        return np.vstack([np.zeros((1, a.shape[1])), np.cumsum(a, axis=0)]), slice(None)
    sums = np.empty_like(a, shape=(len(a) + 1, a.shape[1]), subok=False)
    sums[0] = 0
    if a.flags.c_contiguous and a.shape[1] >= 128:
        # Keep wide rows close in memory. The last sum starts the next block so every addition stays in order.
        sums[1:] = a
        for start in range(1, len(a), 32):
            block = sums[start:start + 33]
            np.add.accumulate(block, axis=0, out=block)
    else:
        np.cumsum(a, axis=0, out=sums[1:])
    return sums, slice(None)


def breadth(panel: Panel, bars: int, allowed: np.ndarray, lo: int = 0) -> np.ndarray:
    """The share of the universe closing above its ``bars``-bar SMA at each boundary from ``lo`` on, among the markets
    trading there with that much history (NaN where none has it)."""
    c, first, last = panel.close[lo:, allowed], panel.first[allowed], panel.last[allowed]
    T = len(panel.close)
    sums, own = _running(panel, 'closes', lambda r: np.nan_to_num(panel.close[r:]), allowed)
    sma, s = np.full(c.shape, np.nan), max(lo, bars - 1)
    sma[s - lo:] = (sums[s + 1:, own] - sums[s + 1 - bars:T - bars + 1, own]) / bars
    t = np.arange(lo, T)[:, None]
    ready = (t - first[None, :] >= bars) & (t <= last[None, :])
    if panel.observed is not None:
        ready &= panel.observed[lo:, allowed]
    if panel.trading is not None:
        ready &= panel.trading[lo:, allowed]
    count = ready.sum(axis=1)
    with np.errstate(invalid='ignore', divide='ignore'):
        return np.where(count > 0, (ready & (c > sma)).sum(axis=1) / count, np.nan)


def _path(family: str, params: dict, closes: np.ndarray, start: int) -> list[float] | np.ndarray:
    if family == 'breakout':
        return breakout.exposure_path(closes, n=params['n'], start=start, as_array=True)
    if family == 'breakout-trail':
        return exposure_path(closes, n=params['n'], trail_pct=params['trail_pct'], start=start)
    if family == 'hold':
        return [1.0] * (len(closes) - start)
    if family == 'listing':
        family = 'momentum'
    if family == 'sma-cross':
        family = 'cross'
    return trend.exposure_path(family, params, closes, start=start, as_array=True)


def market_exposure(proc: Procedure, params: dict, panel: Panel, members: Sequence[int] | None = None,
                    out: np.ndarray | None = None) -> np.ndarray:
    """Exposure held from each boundary, per market, from its warm-up on, with the state carried throughout.

    The strategy uses closing prices for a long position and their negatives for a short position.
    This applies the same arithmetic to a new high and a new low, or to prices above and below
    their averages. A listing book holds nothing once its market has traded ``days`` days.
    """
    X = np.zeros(panel.close.shape) if out is None else out
    for j in range(len(panel.names)) if members is None else members:
        a, b = panel.first[j], panel.last[j]
        if panel.trading is not None and b >= a and not panel.trading[b, j]:
            # A carried mark can value inventory. No signal from the constant tail will be traded.
            rows = np.flatnonzero(panel.trading[a:b + 1, j])
            if not len(rows):
                continue
            b = a + rows[-1]
        seed = max(a + proc.warm_bars, panel.funded[j])
        if seed > b:
            continue
        closes = panel.close[a:b + 1, j]
        x = np.asarray(_path(proc.family, params, closes, seed - a))
        if proc.sides == 'long_short':
            x = x - np.asarray(_path(proc.family, params, -closes, seed - a))
        if proc.family == 'listing':
            x[max(a + _bars(params['days'], proc.interval) - seed, 0):] = 0.0
        X[seed:b + 1, j] = x if panel.trading is None else np.where(panel.trading[seed:b + 1, j], x, 0.)
    return X


def bought(proc: Procedure, panel: Panel, i0: int, members: np.ndarray) -> np.ndarray:
    """Buy only at the opening close, even for a book that can take new listings later."""
    owned = members_at(proc, panel, i0, later=False) if proc.lists else members
    if proc.sleeves:
        # A slower bar can still contain a market's final print after it stopped on the portfolio clock.
        price = panel.close[i0, owned]
        owned = owned[_at_close(panel, owned, i0) & np.isfinite(price) & (price > 0)]
    return owned


def _as_traded(proc: Procedure, panel: Panel, X: np.ndarray, i0: int, i1: int, members: np.ndarray) -> np.ndarray:
    """``exposure``'s gated rule ``X`` from each boundary i0..i1 as it is traded: a bar late with ``lag``, and under the
    short rules."""
    if panel.trading is not None:
        X = np.where(panel.trading[i0:i1 + 1], X, 0.0)
    if proc.lag and proc.family != 'pair':  # a pair trades its decisions a bar late itself (pair_exposure)
        X = np.vstack([np.zeros((1, X.shape[1])), X[:-1]])
        if panel.trading is not None:  # a signal waits a bar, the end of trading does not
            X = np.where(panel.trading[i0:i1 + 1], X, 0.0)
    if panel.funding_known is not None:
        gaps = np.isnan(X)
        if panel.strict and gaps[:, members].any():
            r, j = np.argwhere(gaps[:, members])[0]
            raise StandardError(f'{panel.names[members[j]]} has unresolved funding for its gate at {utc(panel.grid[i0 + r])}')
        if gaps.any():
            X = np.where(gaps, 0.0, X)
    return short_rules(proc, panel, X, i0)


def _live(panel: Panel, members: np.ndarray, i0: int, i1: int) -> np.ndarray:
    """``_trading`` of ``members`` at each boundary i0..i1, a row each."""
    if panel.observed is not None:
        return panel.observed[i0:i1 + 1, members]
    if panel.trading is not None:
        return panel.trading[i0:i1 + 1, members]
    return panel.last[members] >= np.minimum(np.arange(i0, i1 + 1) + 1, len(panel.grid) - 1)[:, None]


def slots(proc: Procedure, panel: Panel, X: np.ndarray, i0: int, i1: int, members: np.ndarray, fee: float,
               held: np.ndarray | None = None, *, incoming: _Incoming | None = None, guard=None, run=None) -> np.ndarray:
    """Allocate free slots by rank. Frozen holdings keep their place until they can trade or pay out."""
    K = proc.construction['slots']
    n = i1 - i0 + 1
    column = {j: k for k, j in enumerate(members.tolist())}
    # Keep live columns in member order. _queue breaks priority ties by name when a slot opens.
    live = _live(panel, members, i0, i1)
    at, which = np.nonzero((X[:n][:, members] != 0) & live)
    wanted, rows = members[which], np.searchsorted(at, np.arange(n + 1)).tolist()
    # A market once taken keeps views of its closes, funding, exposure and whether it trades, which read as plain
    # floats. The books below add those one at a time: ``sum`` compensates plain floats, which moves the last bit.
    series = {}
    q, entry, cash, out = {}, {}, 1.0, [1.0]
    fees = np.broadcast_to(panel.fees(fee, members, proc.costs, i0), len(members)).tolist()

    def taken(j: int) -> tuple:
        alive = live[:, column[j]]
        return tuple(map(memoryview, (panel.close[i0:i1 + 1, j], panel.funding[i0:i1, j], X[:n, j], alive)))
    at = i0
    if run is not None and run.state is not None:
        at, out, (q, entry, cash) = run.at, run.carry(held, incoming), run.state
        series = {j: taken(j) for j in q}
    for r in range(at - i0, n):
        t = i0 + r
        if run is not None:
            run.keep(t, q, entry, cash)
        if guard is not None:
            x = X[r].copy()
            # Only an open short can trigger a squeeze. Keep the full guard for stops that persist after exit.
            signed, basis = np.zeros((2, len(members)))
            for j, v in q.items():
                if v < 0:
                    signed[column[j]], basis[column[j]] = v, entry[j]
            x[members] = guard.wants(x[members], signed, basis, panel.close[t, members], live[r], row=t)
        if incoming is not None:
            before = np.zeros(len(members))
            for j, v in q.items():
                before[column[j]] = v * series[j][0][r] / out[-1]
        for j in list(q):
            closes, _, wants, alive = series[j]
            if panel.observed is not None and not alive[r]:
                continue
            want = wants[r] if guard is None else x[j]
            v = q[j]
            if not alive[r] or not (want > 0 < v or want < 0 > v or want == 0 == v):
                cash += v * closes[r] - abs(v * closes[r]) * fees[column[j]]
                del q[j]
        if len(q) < K:
            js = wanted[rows[r]:rows[r + 1]]
            if guard is not None:
                js = js[x[js] != 0]
            if q:
                js = np.array([j for j in js.tolist() if j not in q], dtype=int)
            if len(js):
                gross = worth = 0.0
                for j, v in q.items():
                    gross += abs(v) * series[j][0][r]
                    worth += v * series[j][0][r]
                equity = cash + worth
                sides = X[r, js] if guard is None else x[js]
                for k in _queue(proc, panel, t, js, sides)[:K - len(q)]:
                    j, want = int(js[k]), float(sides[k])
                    size = min(equity / K, equity - gross)
                    if want < 0:
                        size = min(size, proc.short_rules['cap_pct'] / 100 * equity)
                    if size <= 0:
                        break
                    gross += size
                    cost = fees[column[j]]
                    if j not in series:
                        series[j] = taken(j)
                    price = series[j][0][r]
                    if want > 0:
                        cash -= size
                        q[j] = size * (1 - cost) / price
                    else:
                        cash += size * (1 - cost)
                        q[j], entry[j] = -size / price, price
        if held is not None:
            worth = 0.0
            for j, v in q.items():
                worth += v * series[j][0][r]
            value = np.float64(cash + worth)
            for j, v in q.items():
                held[r, column[j]] = v * series[j][0][r] / value
            if incoming is not None:
                incoming.record(r, before, held[r])
        if t == i1:
            break
        if panel.strict:
            panel.require_valued(t, np.fromiter(q, dtype=int))
        paid, gone = 0.0, []
        payout = panel.payouts.get(t + 1)
        for j, v in q.items():
            closes, funding = series[j][:2]
            paid += v * closes[r] * funding[r]
            mark = payout[j] if payout is not None and payout[j] else closes[r + 1]
            if v < 0 and mark >= LIQUIDATION * entry[j]:
                gone.append(j)
        cash -= paid
        for j in gone:
            if guard is not None:
                guard.stopped[column[j]] = True
            cash += q.pop(j) * LIQUIDATION * entry[j]
        if payout is not None:
            for j in list(q):
                if payout[j]:
                    cash += q.pop(j) * payout[j]
        worth = 0.0
        for j, v in q.items():
            worth += v * series[j][0][r + 1]
        equity = cash + worth
        if incoming is not None and gone:
            incoming.losses.add(r + 1)
        if equity <= 0:
            return np.array(out + [0.0] * (i1 - t))
        out.append(equity)
    return np.array(out) if run is None else run.end(out, held, incoming)


def _trading(panel: Panel, members: np.ndarray, t, *, at_close: bool = False) -> np.ndarray:
    """Causal replay and prospective ranks trade at the observed close. Legacy books use next-bar survival.
    ``t`` is one boundary, or a column of them for a row each."""
    if at_close or panel.observed is not None or panel.trading is not None:
        return _at_close(panel, members, t)
    return panel.last[members] >= np.minimum(t + 1, len(panel.grid) - 1)


def residual_exposure(proc: Procedure, params: dict, panel: Panel, i0: int, i1: int, members: np.ndarray,
                      head: np.ndarray | None = None) -> np.ndarray:
    """residual over one window: re-ranked at its first bar and each new UTC week, by what a factor leaves of a return.

    Each member that can be held from the decision and has ``days`` of closes regresses its bar log
    returns over them on the factor's, through the origin (one beta, no intercept, so the residual
    keeps the return the factor does not explain). The factor is BTC's returns, the mean of BTC's
    and ETH's (btc_eth) or the mean of the ranked members' own (universe); BTC and ETH are not ranked
    against a factor they make up, and nothing is held while the factor lacks the history. The score
    is the residual's sum (cum, a log return) or that over its standard deviation times the square
    root of the bars (z). revert goes long the q share with the lowest score and short the q share
    with the highest (``_ends``), trend the reverse. Only closes up to the decision are read.
    """
    factor, n, score, trade, q = (params[p] for p in ('factor', 'days', 'score', 'trade', 'q'))
    n, M = _bars(n, proc.interval), len(panel.names)
    ref = {'btc': (BTC,), 'btc_eth': (BTC, 'ETH')}.get(factor, ())
    if not set(ref) <= set(panel.names):
        raise StandardError(f'the {factor} factor needs {" and ".join(ref)} in the store')
    ref = [panel.names.index(m) for m in ref]
    at_close = 'rank_ties' in proc.construction
    X, x, at = _headed(panel, i0, i1, head)
    for t in range(at, i1 + 1):
        if _due(panel, t, i0, 'week'):
            j = members[_trading(panel, members, t, at_close=at_close) & (t - n >= panel.first[members])]
            j = j[~np.isin(j, ref)]
            x = np.zeros(M)
            if len(j) and not (ref and (t - n < panel.first[ref]).any()):
                r = np.diff(np.log(panel.close[t - n:t + 1, j]), axis=0)
                f = np.diff(np.log(panel.close[t - n:t + 1, ref]), axis=0).mean(axis=1) if ref else r.mean(axis=1)
                if f @ f > 0:
                    resid = r - np.outer(f, (f @ r) / (f @ f))
                    s = resid.sum(axis=0)
                    if score == 'z':
                        sd = resid.std(axis=0)
                        s = np.divide(s, sd * math.sqrt(n), out=np.zeros_like(s), where=sd > 0)
                    x = _ends(j, s if trade == 'revert' else -s, q, M, proc.sides == 'long_short',
                              rank_ties=_rank_ties(proc, panel))
        X[t - i0] = x
    return X


def _weight_trade(panel: Panel, target: np.ndarray, held: np.ndarray, fees, *, live: np.ndarray | None = None,
                  limit: float = 1.0) -> tuple[np.ndarray, float]:
    """Trade executable columns and preserve frozen notionals through the payment of fees."""
    # A later listing can add an empty column. It cannot change the fee equation for earlier trades.
    if live is None or live.all() or (panel.trading is not None and (live | ((target == 0) & (held == 0))).all()):
        return target, 1 - _charge(np.abs(target - held), fees)
    if not live.any():
        return held, 1.0
    filled, capital, _ = _partial_trade(target, held, fees, live, limit, 1.0)
    return filled / capital, capital


def _drift(h: np.ndarray, equity: float, ret_t: np.ndarray, F_t: np.ndarray, P: np.ndarray, t: int,
           entry: np.ndarray | None, guard=None, *,
           incoming: _Incoming | None = None, row: int = 0, settled: np.ndarray | None = None) -> tuple[np.ndarray, float]:
    """Weights ``h`` held from boundary ``t`` to ``t + 1``: the weights and equity there.

    A short is liquidated on 1x isolated margin once its market closes at twice the price it
    opened at: its loss stops there, and it holds nothing until the book trades it again.
    ``entry`` is None for a book that never holds a short.
    """
    gone, r = None, ret_t
    mark = P[t + 1]
    if settled is not None:
        # Value the old quantity before any purchase at this boundary's (possibly reopened) close.
        paid = settled > 0
        mark = np.where(paid, settled, mark)
        r = ret_t.copy()
        r[paid] = np.nan_to_num(settled[paid] / P[t, paid] - 1)
    if entry is not None and np.count_nonzero(h < 0):
        with np.errstate(invalid='ignore'):
            gone = (h < 0) & (entry > 0) & (mark >= LIQUIDATION * entry)
        if not np.count_nonzero(gone):
            gone = None
        else:
            if guard is not None:
                guard.stopped |= gone
            r = np.where(gone, LIQUIDATION * entry / P[t] - 1, r)
    step = h @ r - h @ F_t
    if incoming is not None and step <= -1:
        return np.zeros_like(h), 0.0
    marked = h * (1 + r) / (1 + step)
    if gone is not None:
        marked = np.where(gone, 0.0, marked)
        if incoming is not None:
            incoming.losses.add(row)
    if settled is not None:
        # The payout is already in the price return. It leaves no position to sell and bears no exit fee.
        marked[paid] = 0.
    return marked, equity * (1 + step)


def _rebalance_closes(grid: np.ndarray, cadence: str, observed: np.ndarray | None = None) -> np.ndarray:
    """The first close, each new period and any market's first close back, using only adjacent rows."""
    due = np.ones(len(grid), dtype=bool)
    if cadence != 'bar':
        period = _period(grid, cadence)
        due[1:] = period[1:] != period[:-1]
        if observed is not None and not observed.all():
            step = max(1, VOL_BLOCK // max(1, observed.shape[1]))
            for start in range(1, len(grid), step):
                block = observed[start - 1:start + step]
                due[start:start + step] |= (block[1:] & ~block[:-1]).any(axis=1)
    return due


def weights(proc: Procedure, panel: Panel, X: np.ndarray, i0: int, i1: int, members: np.ndarray, fee: float,
                   vol: np.ndarray, held: np.ndarray | None = None, *, incoming: _Incoming | None = None,
                   guard=None, run=None) -> np.ndarray:
    c = proc.construction
    bars, cadence = _bars(c['vol_days'], proc.interval), c['rebalance']
    halflife = _halflife(c, stores.bars_per_day(proc.interval))
    start = max(0, i0 - bars) if c['kind'] == 'vol_target' else i0
    P, F = panel.close[start:i1 + 1, members], panel.funding[i0:i1, members]
    ret = np.nan_to_num(P[1:] / P[:-1] - 1)
    h, side_held, entry, equity, out = np.zeros(len(members)), None, np.zeros(len(members)), 1.0, [1.0]
    rows = i1 - i0 + 1
    ts = np.arange(i0, i1 + 1)
    X = np.ascontiguousarray(X[:rows, members])
    obs = None if panel.observed is None else np.ascontiguousarray(panel.observed[ts[:, None], members])
    inv_all = np.ascontiguousarray(_inverse(vol[i0:i1 + 1, members]))
    inv_all[~(obs if obs is not None else _trading(panel, members, ts[:, None]))] = 0.0
    fees = panel.fees(fee, members, proc.costs, i0)
    shorting = bool((X < 0).any())
    # The closes that trade whatever the book holds: the cadence's, a market seen again, and, without the
    # squeeze guard (which reads the holdings), a side that changed.
    due = _rebalance_closes(panel.grid[i0:i1 + 1], cadence, obs)
    if obs is not None:
        for t, paid in panel.payouts.items():
            if i0 < t <= i1 and (obs[t - i0] & (paid[members] > 0)).any():
                due[t - i0] = True
    if guard is None:
        side = np.sign(X)
        if obs is not None:  # an unobserved market keeps the side it last had
            seen = np.maximum.accumulate(np.where(obs, np.arange(1, rows + 1)[:, None], 0), axis=0)
            side = np.take_along_axis(np.vstack([np.zeros((1, len(members))), side]), seen, axis=0)
        due[1:] |= (side[1:] != side[:-1]).any(axis=1)
    at = i0
    if run is not None and run.state is not None:
        at, out, (h, side_held, entry, equity) = run.at, run.carry(held, incoming), run.state
    for t, rebalance in enumerate(due[at - i0:].tolist(), at):
        if run is not None:
            run.keep(t, h, side_held, entry, equity)
        x, live = X[t - i0], None if obs is None else obs[t - i0]
        if guard is not None:
            x = guard.wants(x, h, entry, P[t - start], live, row=t)
            side = np.where(live, np.sign(x), 0.0 if side_held is None else side_held)
            rebalance = rebalance or (side != side_held).any()
        if rebalance:
            inv = inv_all[t - i0]
            if c['kind'] == 'inverse_vol':
                total = inv.sum()
                target = x * inv / total if total > 0 else np.zeros(len(members))
            else:
                base = x * inv
                gross = np.abs(base).sum()
                target = base / gross if gross > 0 else base
                book_vol = _book_vol(ret, t - start, bars, target, proc.interval, halflife)
                target = target * (min(1.0, c['target_vol_pct'] / 100 / book_vol) if book_vol > 0 else 1.0)
            target = _capped(proc, target)
            target, remaining = _weight_trade(panel, target, h, fees, live=live)
            equity *= remaining
            if shorting:
                entry = np.where((target < 0) & (h >= 0), P[t - start], entry)
            if incoming is not None:
                incoming.record(t - i0, h, target)
            h = target
            if guard is not None:
                side_held = side
        if held is not None:
            held[t - i0] = h
        if t == i1:
            break
        if panel.strict:
            panel.require_valued(t, members[h != 0])
        h, equity = _drift(h, equity, ret[t - start], F[t - i0], P, t - start, entry if shorting else None, guard,
                           incoming=incoming, row=t + 1 - i0, settled=panel.settled(t + 1, members))
        if equity <= 0:
            return np.array(out + [0.0] * (i1 - t))
        out.append(equity)
    return np.array(out) if run is None else run.end(out, held, incoming)


def slot_weights(proc: Procedure, panel: Panel, X: np.ndarray, i0: int, i1: int, members: np.ndarray, fee: float,
                    vol: _SlotVol, share: np.ndarray | None, held: np.ndarray | None = None, *,
                    incoming: _Incoming | None = None, guard=None, run=None, stress: np.ndarray | None = None) -> np.ndarray | None:
    c = proc.construction
    K, bars, cadence, band = c['slots'], _bars(c['vol_days'], proc.interval), c['rebalance'], c['band_pct'] / 100
    halflife = _halflife(c, stores.bars_per_day(proc.interval))
    start = max(0, i0 - bars)
    P, F = panel.close[start:i1 + 1, members], panel.funding[i0:i1, members]
    ret = np.nan_to_num(P[1:] / P[:-1] - 1)
    h, side, entry, equity, out = np.zeros(len(members)), np.zeros(len(members)), np.zeros(len(members)), 1.0, [1.0]
    exposures, trading = X[:i1 - i0 + 1][:, members], _live(panel, members, i0, i1)
    at = i0
    if run is not None and run.state is not None:
        at, out, (h, side, entry, equity) = run.at, run.carry(held, incoming), run.state
    # The inverse at a close uses only its own row. Start at the first rebalance after a resume.
    step, stop = max(1, VOL_BLOCK // max(1, len(members))), at
    fees = None
    if stress is not None:
        high = panel.fees(STRESS_FEE_BPS / 10_000, members, proc.costs, i0)
        stress[0] = other = 1.
    due = _rebalance_closes(panel.grid[i0:i1 + 1], cadence, trading if panel.observed is not None else None)
    for t, rebalance in enumerate(due[at - i0:].tolist(), at):
        if run is not None:
            run.keep(t, h, side, entry, equity)
        x, live = exposures[t - i0], trading[t - i0]
        if guard is not None:
            x = guard.wants(x, h, entry, P[t - start], live, row=t)
        if t in panel.payouts:
            side = np.where(panel.payouts[t][members], 0., side)
        keep = np.sign(x) == side
        if panel.observed is None:
            keep &= live
        else:
            keep |= ~live
        kept = np.where(keep, side, 0.0)
        # Keeping all K slots leaves no entry, exit or flip. The schedule can still require a trade.
        free = K - np.count_nonzero(kept)
        changed = False
        if free:
            want = np.flatnonzero((kept == 0) & (x != 0) & live)
            if len(want) > free:
                want = want[_queue(proc, panel, t, members[want], x[want])[:free]]
            kept[want] = np.sign(x[want])
            changed, side = kept != side, kept
            rebalance |= changed.any()
        if rebalance:
            if callable(vol):
                inv = _inverse(vol(t)[members])
            else:
                if t >= stop:
                    first, stop = t, min(t + step, i1 + 1)
                    inverse = _inverse(vol[first:stop, members])
                inv = inverse[t - first]
            inv = inv * (side != 0)
            total = inv.sum()
            base = side * inv / total * np.count_nonzero(side) / K if total > 0 else side / K
            book_vol = _book_vol(ret, t - start, bars, base, proc.interval, halflife)
            scale = min(1.0, c['target_vol_pct'] / 100 / book_vol) if book_vol > 0 else 1.0
            if c['breadth_days']:
                scale *= _breadth_scale(share[t], c['breadth_floor_pct'], c['breadth_full_pct'])
            target = _capped(proc, base * scale)
            new = np.where(changed | (np.abs(target - h) >= band), target, h)
            if np.abs(new).sum() > 1 + 1e-12:  # a drifted full book sums to 1 give or take a rounding
                new = target
            if fees is None:
                fees = panel.fees(fee, members, proc.costs, i0)
            if stress is None:
                new, remaining = _weight_trade(panel, new, h, fees,
                                                live=None if panel.observed is None else live)
                equity *= remaining
            else:
                # All members trade at one rate. The same turnover pays each charge in market order.
                turnover = np.abs(new - h).sum()
                equity *= 1 - fees * turnover
                other *= 1 - high * turnover
                if not (equity > 0 and other > 0):
                    return None
            entry = np.where((new < 0) & (h >= 0), P[t - start], entry)
            if incoming is not None:
                incoming.record(t - i0, h, new)
            h = new
        if held is not None:
            held[t - i0] = h
        if t == i1:
            break
        if panel.strict:
            panel.require_valued(t, members[h != 0])
        h, marked = _drift(h, equity if stress is None else 1., ret[t - start], F[t - i0], P, t - start, entry, guard,
                           incoming=incoming, row=t + 1 - i0, settled=panel.settled(t + 1, members))
        if stress is None:
            equity = marked
        else:
            # Mark a unit to get the exact multiplier, without dividing rounded account values.
            equity *= marked
            other *= marked
            stress[t + 1 - i0] = other
        if equity <= 0:
            return np.array(out + [0.0] * (i1 - t))
        out.append(equity)
    return np.array(out) if run is None else run.end(out, held, incoming)


def _midnight_steps(curve, grid, i0, at, mark):
    """The return ratios at upcoming UTC midnights, from the last mark of a resumed book or its opening."""
    first = max(at - i0, 1)
    rows = np.flatnonzero(grid[i0 + first:i0 + len(curve)] % DAY_MS == 0) + first
    values = np.maximum(curve[np.r_[mark, rows]], 1e-12)
    return values[1:] / values[:-1]


def _scaled_book(proc, panel, i0, i1, members, fee, C, H, days, private_cash, held, *,
                 incoming=None, settled=None, run=None):
    """Scale the underlying curve C and positions H using only daily changes through each decision."""
    target, year = proc.construction['book_vol_pct'] / 100, math.sqrt(YEAR_DAYS)
    V, equity, mark, out, want, reserve = 0.0, 1.0, 0, [1.0], 1.0, 0.0
    g, at = panel.grid, i0
    if run is not None and run.state is not None:
        at, out, (V, equity, mark, want, reserve, days) = run.at, run.carry(held, incoming), run.state
    # The unscaled curve is already known. Each target ends at its own midnight and uses the
    # same contiguous run of daily returns. A resumed book starts from its last kept mark.
    changes = days + [float(np.log(step)) for step in _midnight_steps(C, g, i0, at, mark)]
    vols = _rolling(np.asarray(changes), SCALE_DAYS, np.std)[SCALE_DAYS - 1:]
    targets = np.clip(target / np.maximum(vols * year, 1e-9), SCALE_LEAST, SCALE_MOST)
    # Reduce each contiguous row in its original order, bounding temporary weights on long histories.
    block = max(1, VOL_BLOCK // max(1, len(members)))
    gross_rows = (gross for start in range(at - i0, len(H), block)
                  for gross in np.abs(H[start:start + block]).sum(axis=1).tolist())
    for t in range(at, i1 + 1):
        r = t - i0
        if run is not None:
            run.keep(t, V, equity, mark, want, reserve, days)
        if incoming is not None:
            if r in settled.losses or C[r] <= 0:
                incoming.losses.add(r)
            before = V / equity * settled.at(r, H[r])
        if C[r] <= 0:
            # The underlying book cannot restart; its lost allocation leaves only reserve cash.
            if held is not None:
                held[r:] = 0.0
            return np.array(out + [equity] * (i1 - t))
        if g[t] % DAY_MS == 0 or not r:
            if r:
                days.append(changes[len(days)])
                mark = r
            want = 1.0 if len(days) < SCALE_DAYS else float(targets[len(days) - SCALE_DAYS])
        gross, held_k = next(gross_rows), V / equity
        k = min(want, MAX_LEVERAGE / gross) if gross > 0 else want
        reset = not r or abs(k - held_k) >= SCALE_BAND * held_k or held_k * gross > MAX_LEVERAGE
        if panel.observed is not None and r:
            reset = reset and panel.observed[t, members[H[r] != 0]].all()
        if reset:
            new = k * equity
            if r:
                f = panel.fees(fee, members, proc.costs, i0)
                equity -= abs(new - V) * (f * gross if np.ndim(f) == 0 else float(np.abs(H[r]) @ f))
                new = k * equity
            V = new
            if private_cash:
                reserve = (1 - k) * equity
        if held is not None:
            held[r] = V * H[r] / equity if equity > 0 else 0.0
            if incoming is not None:
                incoming.record(r, before, held[r])
        if t == i1:
            break
        step = C[r + 1] / C[r] if C[r] > 0 else 0.0
        equity = reserve if private_cash and C[r + 1] == 0 else equity + V * (step - 1)
        V *= step
        if equity <= 0:
            return np.array(out + [0.0] * (i1 - t))
        out.append(equity)
    return np.array(out) if run is None else run.end(out, held, incoming)


def top_weights(w: np.ndarray, n: int) -> np.ndarray:
    out = np.zeros_like(w)
    for sign, mask in ((1.0, w > 0), (-1.0, w < 0)):
        side, = mask.nonzero()
        if not len(side):
            continue
        sizes = np.abs(w[side])
        keep = (-sizes).argsort(kind='stable')[:n]
        largest = sizes[keep]
        out[side[keep]] = np.minimum(largest * sizes.sum() / largest.sum(), 1.0) * sign
    return out


def traded_to(panel: Panel, W: np.ndarray | Callable, i0: int, i1: int, members: np.ndarray, fee: float,
              held: np.ndarray | None = None, *, costs: int | None = None, guard=None,
              band: float = 0.0, incoming: _Incoming | None = None, run=None) -> np.ndarray:
    """A book holding the weights ``W`` (one row per boundary i0..i1, one column per member) from each close: every
    member traded to its weight at every close, the fee on the weight traded, funding on the weight held, shorts
    liquidated as in every book (``_drift``). ``W`` may work a close's weights out from its row, what the book comes to
    it holding and the close at which each market it was short until then was entered, 0 for the rest: one liquidated on
    the way has a price and no weight. ``held`` is what it holds, ``W`` with no ``band``. With a ``band``
    (a share of the book) a held weight on the side of its target is kept until the target is ``band`` or more away; an
    entry, an exit or a flip always trades, and kept weights that drift the book above a gross of 1 are scaled
    back to it."""
    P, F = panel.close[i0:i1 + 1, members], panel.funding[i0:i1, members]
    ret = np.nan_to_num(P[1:] / P[:-1] - 1)
    fees = panel.fees(fee, members, costs, i0)
    h, entry, equity, out, at = np.zeros(len(members)), np.zeros(len(members)), 1.0, [1.0], i0
    shorting = callable(W) or bool((W < 0).any())
    observed = panel.observed
    if (run is None and guard is None and not band and not callable(W) and W.size <= VOL_BLOCK
            and observed is not None and observed[i0:i1 + 1, members].all()):
        # Every order fills. Each uninterrupted short can only enter at one of its own closes.
        observed = None
        if shorting and not panel.payouts:
            cols, rows = np.nonzero((W[:-1] < 0).T)
            if len(rows):
                starts = np.r_[0, 1 + np.flatnonzero((np.diff(rows) != 1) | (np.diff(cols) != 0))]
                low = np.minimum.reduceat(P[rows, cols], starts)
                high = np.maximum.reduceat(P[rows + 1, cols], starts)
                # Keep tracking entries if even one run could liquidate at its cheapest entry.
                shorting = not (high < LIQUIDATION * low).all()
    if run is not None and run.state is not None:
        at, out, (h, entry, equity) = run.at, run.carry(held, incoming), run.state
    for t in range(at, i1 + 1):
        if run is not None:
            run.keep(t, h, entry, equity)
        target = W(t - i0, h, entry) if callable(W) else W[t - i0]
        live = None if observed is None else observed[t, members]
        if guard is not None:
            target = guard.wants(target, h, entry, P[t - i0], live, row=t)
        if band:
            target = np.where((np.sign(target) == np.sign(h)) & (np.abs(target - h) < band), h, target)
            if (gross := np.abs(target).sum()) > 1:
                target = target / gross
        limit = 1.0 if live is None else max(1.0, float(np.abs(target).sum()))
        target, remaining = _weight_trade(panel, target, h, fees, live=live, limit=limit)
        equity *= remaining
        if shorting:
            entry = np.where(target < 0, np.where(h >= 0, P[t - i0], entry), 0.0)
        if incoming is not None:
            incoming.record(t - i0, h, target)
        h = target
        if held is not None:
            held[t - i0] = h
        if t == i1:
            break
        if panel.strict:
            panel.require_valued(t, members[h != 0])
        h, equity = _drift(h, equity, ret[t - i0], F[t - i0], P, t - i0, entry if shorting else None, guard,
                           incoming=incoming, row=t + 1 - i0, settled=panel.settled(t + 1, members))
        if equity <= 0:
            return np.array(out + [0.0] * (i1 - t))
        out.append(equity)
    return np.array(out) if run is None else run.end(out, held, incoming)


def _paid_slots(proc: Procedure, params: dict, panel: Panel, i0: int, i1: int, members: np.ndarray,
                memo: dict, held: np.ndarray) -> bool:
    """Fully tradable slots share positions only if both balances survive every charge and mark."""
    X = exposure(proc, params, panel, i0, i1, members, memo)
    stress = np.empty(i1 - i0 + 1)
    base = slot_weights(proc, panel, X, i0, i1, members, FEE_BPS / 10_000,
                        memo['vol'], memo['breadth'], held, stress=stress)
    if base is None or not all((c > 0).all() and np.isfinite(c).all() for c in (base, stress)):
        return False
    if save := memo.get('for_sizing'):
        save(proc, params, i0, i1, members, held, base, stress)
    return True


def _turn_marks(panel, i0, i1, members):
    """Return offsets of the scalar marks on other markets' settlement dates. None requires an individual walk."""
    if panel.replayed is not None:
        return None
    if panel.observed is not None and not panel.observed[i0:i1 + 1, members].all():
        return None
    if panel.trading is not None and panel.trading is not panel.observed and not panel.trading[i0:i1 + 1, members].all():
        return None
    marks = []
    for t, paid in panel.payouts.items():
        if i0 < t <= i1:
            if paid[members].any():
                return None
            marks.append(t - i0 - 1)
    return marks


def _turn_stops(short, P, K, squeeze):
    """Follow every tranche's shorts from their original entry to their first stop. ``short`` marks the whole
    book's shorts by the row a tranche starts from. A short retained at a turn keeps its entry and one stopped
    earlier enters again. Returns the shorts refused at their own turn, then the row, market and age of each
    stop between turns. None if a close could liquidate one instead."""
    rows = len(short)
    peak = np.full(short.shape, -np.inf)  # the highest close before the next turn
    for age in range(1, min(K, rows)):
        np.maximum(peak[:-age], P[age:], out=peak[:-age])
    opened, refused = np.zeros_like(short), np.zeros_like(short)
    entry, ages = np.empty(short.shape), np.full(short.shape, K, dtype=np.int32)
    stops = []
    # All tranches start together at row zero, even those whose first turn comes later.
    for lo, hi in ((0, 1), (1, K), *((r, r + K) for r in range(K, rows, K))):
        at = np.arange(lo, min(hi, rows))
        px, wants = P[at], short[at]
        if lo:
            last = np.maximum(at - K, 0)
            kept = opened[last] & (ages[last] >= (at - last)[:, None])
            begun = entry[last]
            if (kept & (px >= LIQUIDATION * begun)).any():
                return None
            refused[at] = kept & wants & (px >= squeeze * begun)
            entry[at] = np.where(kept & wants, begun, px)
        else:
            entry[at] = px
        opened[at] = wants & ~refused[at]
        r, c = np.nonzero(opened[at] & (peak[at] >= min(squeeze, LIQUIDATION) * entry[at]))
        if len(r):
            r += lo
            closes = P[np.minimum(r[:, None] + np.arange(1, K), rows - 1), c[:, None]]
            first = (closes >= min(squeeze, LIQUIDATION) * entry[r, c][:, None]).argmax(axis=1)
            if (closes[np.arange(len(r)), first] >= LIQUIDATION * entry[r, c]).any():
                return None
            ages[r, c] = first + 1
            stops.append((r, c, first + 1))
    return refused, [np.concatenate(x) for x in zip(*stops)]


def _turn_curves(H, P, F, ret, turn, K, squeeze, short_cap, most, fees, stress, marks):
    """Price complete turns together. A tranche resets to the whole book at its turn. Before its next
    reset its caps and marks depend only on that starting row and on when each short stops (``_turn_stops``).
    Decline the entire window on a possible liquidation or loss of capital at either charge."""
    rows, width = H.shape
    if rows <= K or not np.array_equal(turn, (np.arange(rows) + turn[0]) % K):
        return None
    if not ((P > 0).all() and np.isfinite(P).all() and (ret > -1).all()):
        return None

    def cap(h):
        target = np.maximum(h, -short_cap)
        gross = np.abs(target).sum(axis=1)
        over = gross > most
        if np.count_nonzero(over):
            target[over] *= (most / gross[over])[:, None]
        return target

    # A stop is taken out before the caps, as in the walk of each row.
    short, stops, open_h = (H < 0) & (short_cap > 0), (), H
    cols = np.flatnonzero(short.any(axis=0))
    if len(cols):
        if (found := _turn_stops(short[:, cols], P[:, cols], K, squeeze)) is None:
            return None
        refused, stops = found
        if refused.any():
            open_h = H.copy()
            r, c = np.nonzero(refused)
            open_h[r, cols[c]], short[r, cols[c]] = 0., False
    opening = cap(open_h)
    if not np.array_equal(opening < 0, short):
        return None

    def place(table, age, values):
        # The first opening also serves every tranche still waiting for its first turn.
        table[age, turn[age + 1:K]] = values[0]
        table[np.arange(age, len(table)), turn[:len(values)]] = values

    due, factors = np.empty((rows, K)), np.empty((2 * rows, K))
    factors[0] = 1 / K
    before = np.empty_like(opening)
    before[0] = 0.
    h = opening
    for age in range(K):
        if age:
            wanted = h
            if stops and (now := stops[2] == age).any():
                r, c = stops[0][now], cols[stops[1][now]]
                wanted = h.copy()
                wanted[r, c], short[r, c] = 0., False
            target = cap(wanted)
            place(due, age, np.abs(target - h).sum(axis=1))
            h = target
        growth = 1 + (np.vecdot(h[:-1], ret[age:]) - np.vecdot(h[:-1], F[age:]))
        # _drift copies the price vector on a settlement bar, even if none of these markets pays.
        # Keep its contiguous dot and the funding vector's original stride.
        for r in marks:
            if r >= age:
                position = h[r - age]
                growth[r - age] = 1 + (position @ ret[r].copy() - position @ F[r])
        if not (growth > 0).all() or not np.isfinite(growth).all():
            return None
        place(factors[2::2], age, growth)
        # Large products can inherit the returns' column stride. Caps and fees sum contiguous market rows.
        h = np.multiply(h[:-1], 1 + ret[age:], order='C')
        h /= growth[:, None]
        if len(cols) and not np.array_equal(h < 0, short[:len(h)]):
            return None
        if age + 1 == K:
            before[K:] = h
        else:
            before[age + 1] = h[0]
    place(due, 0, np.abs(opening - before).sum(axis=1))

    def price(rate):
        # Accumulate in time order down each tranche, charging its own turnover before each mark.
        factors[1::2] = 1 - rate * due
        paid = np.multiply.accumulate(factors, axis=0)
        if (paid > 0).all() and np.isfinite(paid).all():
            curve = paid[::2].sum(axis=1)
            curve[0] = 1.
            return curve
        return None

    base = price(fees)
    other = price(stress) if stress is not None else None
    if base is not None and (stress is None or other is not None):
        return base, other
    return None


def tranched(proc: Procedure, params: dict, panel: Panel, i0: int, i1: int, members: np.ndarray, fee: float, memo: dict, held: np.ndarray | None=None) -> np.ndarray:
    K, rows = (proc.tranches, i1 - i0 + 1)
    whole = proc.untranched
    fees = panel.fees(fee, members, proc.costs, i0)
    batch = not panel.strict and hasattr(np, 'vecdot')
    uniform = np.ndim(fees) == 0
    curves = memo.get('tranche_stress') if held is None and batch and uniform else None
    H, key, stress = (np.zeros((rows, len(members))), None, None)
    marks = _turn_marks(panel, i0, i1, members) if curves is not None else None
    if curves is not None:
        if fee == FEE_BPS / 10000 and 2 * (rows * K + len(proc.grid) * len(panel.grid)) <= 1 << 20:
            stress = panel.fees(STRESS_FEE_BPS / 10000, members, proc.costs, i0)
        if marks is not None and proc.construction['kind'] == 'slot_vol_target' and ('book_vol_pct' not in proc.construction):
            cell = (i0, i1, members.tobytes(), json.dumps(params, sort_keys=True))
            if fee == STRESS_FEE_BPS / 10000 and (curve := curves.pop(cell, None)) is not None:
                return curve
            if stress is not None:
                if _paid_slots(whole, params, panel, i0, i1, members, memo, H):
                    key = cell
                else:
                    H.fill(0)
    if key is None:
        window_book(whole, params, panel, i0, i1, members, fee, memo, H)
        if curves is not None:
            key = (i0, i1, members.tobytes(), hashlib.sha256(H).digest())
            if fee == STRESS_FEE_BPS / 10000 and (curve := curves.pop(key, None)) is not None:
                return curve
    squeeze, lim = (1 + whole.limits['squeeze_pct'] / 100, proc.limits)
    most, short_cap = (min(lim['max_gross'], MAX_LEVERAGE), lim['short_cap'])
    P, F = (panel.close[i0:i1 + 1, members], panel.funding[i0:i1, members])
    ret = np.nan_to_num(P[1:] / P[:-1] - 1)
    turn = panel.grid[i0:i1 + 1] // stores.width_ms(proc.interval) % K
    if marks is not None and 0 < H.size <= 2 * VOL_BLOCK and (rows * K <= VOL_BLOCK):
        if (pair := _turn_curves(H, P, F, ret, turn, K, squeeze, short_cap, most, fees, stress, marks)):
            if pair[1] is not None:
                curves[key] = pair[1]
            return pair[0]
    factors = None
    if stress is not None:
        factors = np.empty((2 * rows, K))
        factors[0] = 1 / K
    h, entry, equity, out = (np.zeros((K, len(members))), np.zeros((K, len(members))), np.full(K, 1 / K), [1.0])
    for r in range(rows):
        targets = h.copy()
        targets[turn[r] if r else slice(None)] = H[r]
        if short_cap:
            with np.errstate(invalid='ignore'):
                squeezed = (h < 0) & (targets < 0) & (P[r] >= squeeze * entry)
            targets[squeezed] = 0.0
        live = None if panel.observed is None else panel.observed[i0 + r, members]
        full = live is None or live.all()
        if panel.trading is not None and (not (full and panel.trading is panel.observed)):
            targets[:, ~panel.trading[i0 + r, members]] = 0.0
        np.maximum(targets, -short_cap, out=targets)
        gross = np.abs(targets).sum(axis=1)
        over = gross > most
        if np.count_nonzero(over):
            targets[over] *= (most / gross[over])[:, None]
        trade = equity > 0
        if uniform and full and trade.all():
            turnover = np.abs(targets - h).sum(axis=1)
            equity *= 1 - fees * turnover
            if factors is not None:
                factors[2 * r + 1] = 1 - stress * turnover
            if short_cap:
                np.copyto(entry, P[r], where=(targets < 0) & (h >= 0))
            h = targets
        else:
            factors = None
            if r and full:
                changed = (targets != h).any(axis=1)
                changed[turn[r]] = True
                trade &= changed
            for q in np.flatnonzero(trade):
                target, remaining = _weight_trade(panel, targets[q], h[q], fees, live=live, limit=most)
                equity[q] *= remaining
                entry[q] = np.where((target < 0) & (h[q] >= 0), P[r], entry[q])
                h[q] = target
        if held is not None:
            total = equity.sum()
            held[r] = equity @ h / total if total > 0 else 0.0
        if r == rows - 1:
            break
        settled = panel.settled(i0 + r + 1, members)
        with np.errstate(invalid='ignore'):
            liquidated = short_cap and ((h < 0) & (entry > 0) & (P[r + 1] >= LIQUIDATION * entry)).any()
        if batch and settled is None and (not liquidated) and (equity > 0).all():
            growth = 1 + (np.vecdot(h, ret[r]) - np.vecdot(h, F[r]))
            h *= 1 + ret[r]
            h /= growth[:, None]
            equity *= growth
            if factors is not None:
                factors[2 * r + 2] = growth
        else:
            factors = None
            for q in np.flatnonzero(equity > 0):
                if panel.strict:
                    panel.require_valued(i0 + r, members[h[q] != 0])
                h[q], equity[q] = _drift(h[q], equity[q], ret[r], F[r], P, r, entry[q], settled=settled)
        wiped = equity <= 0
        if np.count_nonzero(wiped):
            h[wiped], equity[wiped] = (0.0, 0.0)
        out.append(float(equity.sum()))
    if factors is not None:
        np.multiply.accumulate(factors, axis=0, out=factors)
        if (factors > 0).all() and np.isfinite(factors).all():
            curve = factors[::2].sum(axis=1)
            curve[0] = 1.0
            curves[key] = curve
    return np.array(out)


def late_sale(panel: Panel, j: int, a: int, end: int, fee: float, costs: int) -> tuple | None:
    """How market ``j``, held into row ``a`` with no close there, leaves the book by row ``end``: at its next close or its
    payout. The row, its price over the one it is carried at, the funding a unit pays until then and the fee."""
    sold = panel.trading[a + 1:end + 1, j].copy()
    if a < panel.paid_at[j] <= end:
        sold[panel.paid_at[j] - a - 1] = True
    if not sold.any():
        return None
    r = a + 1 + int(np.argmax(sold))
    price = panel.close[r, j] / panel.close[a, j]
    charged = panel.trading[r, j]  # a venue's payout bears no trade fee
    return r, price, panel.funding[a:r, j].sum(), charged * panel.fees(fee, j, costs, a) * price


def sold_late(panel: Panel, seg: np.ndarray, a: int, members: np.ndarray, held: np.ndarray, fee: float,
              costs: int, *, open_end: bool = False) -> np.ndarray:
    """``seg``, a fresh book's curve from row ``a``, with the sales the book before it still owed there.

    ``held`` is that book's last weight in each of ``members``. A market with no close at ``a`` cannot be sold at the
    change (``late_sale``). Until it is, its share of the capital stays with it at its last price and the new book runs
    on the rest. The sale then pays its price change, funding and fee, and the new book buys what that frees at the same
    fee. So every row reads closes up to itself. A short pays its whole loss: the price it opened at is not known here. A
    curve that ends before the sale has no figure (``Panel.require_resize``) unless ``open_end``, as in a live book.
    """
    if panel.trading is None:
        panel.require_resize(a, members[held != 0])
        return seg
    stuck = np.flatnonzero((held != 0) & ~panel.trading[a, members])
    if not len(stuck):
        return seg
    end, sales = a + len(seg) - 1, {}
    for k in stuck:
        sale = late_sale(panel, members[k], a, end, fee, costs)
        if sale is None and not open_end:
            panel.require_resize(a, members[[k]])
        r, price, paid, charge = sale or (end + 1, 1.0, 0.0, 0.0)
        owed, buying, size = sales.get(r, (0.0, 0.0, 0.0))
        w = abs(held[k])
        sales[r] = (owed + held[k] * (price - 1 - paid) - w * charge,
                    buying + w * panel.fees(fee, members[k], costs, a), size + w)
    capital = max(1.0, np.abs(held).sum())
    share = 1 - np.abs(held[stuck]).sum() / capital
    grown = np.divide(seg[1:], seg[:-1], out=np.ones(len(seg) - 1), where=seg[:-1] > 0)
    out = np.empty(len(seg))
    out[0], at = seg[0], 0
    for r in sorted(sales):
        stop = min(r - a, end - a)
        out[at + 1:stop + 1] = out[at] * (1 + share * (np.cumprod(grown[at:stop]) - 1))
        if r > end:
            return out
        owed, buying, size = sales[r]
        out[stop] = max(out[stop] * (1 - buying) + owed, 0.0)
        share, at = share + size / capital, stop
    out[at + 1:] = out[at] * np.cumprod(grown[at:])
    return out


def exposure_path(closes: Sequence[float], *, n: int, trail_pct: float, start: int) -> list[float]:
    """From a flat seed, enter at a channel high and exit below the SMA or at the closing trail.

    Reconstruct from the market's original seed to retain the peak across windows.
    An exit resets the peak and cannot re-enter until a later close qualifies as a channel high.
    """
    if isinstance(trail_pct, bool) or not math.isfinite(trail_pct) or not 0 < trail_pct < 100:
        raise breakout.RuleError('trail_pct must be above 0 and below 100')
    if n < 2 or start < n - 1:
        raise breakout.RuleError('a trailing breakout needs n >= 2 and a start outside its warmup')
    if start >= len(closes):
        return []
    c = np.asarray(closes, dtype=float)
    enter, leave = breakout.triggers(c, start, n)  # ``signal_at``'s two decisions, for every bar at once
    keep = 1 - trail_pct / 100
    path: list[float] = []
    peak: float | None = None
    for close, enters, leaves in zip(c[start:].tolist(), enter.tolist(), leave.tolist()):
        if peak is None:
            if enters:
                peak = close
        else:
            if close > peak:
                peak = close
            if leaves or close <= peak * keep:
                peak = None
        path.append(0.0 if peak is None else 1.0)
    return path
