"""Replay the published market rules on the original clocks. No accounts, store or network."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Sequence

import numpy as np

from . import _breakout as breakout
from . import _trend as trend
from . import record
from . import windows as stores
from ._prices import (
    BTC,
    StandardError,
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
    _period,
    _queue,
    _std,
    btc_trend,
    burst_exposure,
    from_row,
    stretch,
    volatility,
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
from .score import chain, daily_log, drawdown_pct, return_pct, utc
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

    # The shared row slicer checks for optional observation clocks.
    observed = trading = funding_known = None

    def fees(self, fee: float, cols):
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


def _path(family: str, params: dict, closes: np.ndarray, start: int) -> list[float]:
    if family == 'breakout':
        return breakout.exposure_path(closes, n=params['n'], start=start)
    if family == 'hold':
        return [1.0] * (len(closes) - start)
    return trend.exposure_path(family, params, closes, start=start)


def universe(proc: Procedure, panel: Panel) -> np.ndarray:
    if proc.markets and (missing := sorted(set(proc.markets) - set(panel.names))):
        raise StandardError(f'the store holds none of {missing}, which the procedure names')
    allowed = np.isin(panel.names, proc.markets) if proc.markets else np.ones(len(panel.names), bool)
    if proc.classes:
        kept = np.array([c in proc.classes for c in panel.classes or ()], bool)
        if not kept.any():
            raise StandardError(f'the store labels no market {" or ".join(proc.classes)}')
        allowed &= kept
    return allowed


def gate_open(proc: Procedure, panel: Panel, allowed: np.ndarray, lo: int = 0) -> np.ndarray | None:
    if not proc.gates:
        return None
    T, M = panel.close.shape
    G = np.ones((T - lo, M))
    for g in proc.gates:
        bars = _bars(g['days'], proc.interval)
        if g['kind'] == 'btc_sma':
            G *= (btc_trend(panel, bars)[lo:] > 0)[:, None]
        elif g['kind'] == 'breadth':
            with np.errstate(invalid='ignore'):
                G *= (breadth(panel, bars, allowed, lo) * 100 >= g['min_pct'])[:, None]
        else:
            paid = _running(panel.funding)
            trail, s = np.full(G.shape, np.inf), max(lo, bars)
            if bars < T:
                trail[s - lo :] = paid[s:T] - paid[s - bars : T - bars]
            known = np.arange(lo, T)[:, None] - bars >= panel.funded[None, :]
            permitted = known & (trail / g['days'] * YEAR_DAYS * 100 <= g['max_apr_pct'])
            G *= permitted
    return G


def _running(rows: np.ndarray) -> np.ndarray:
    return np.vstack([np.zeros((1, rows.shape[1])), np.cumsum(rows, axis=0)])


def _weight_trade(target: np.ndarray, held: np.ndarray, fees) -> tuple[np.ndarray, float]:
    return target, 1 - _charge(np.abs(target - held), fees)


def members_at(proc: Procedure, panel: Panel, i0: int) -> np.ndarray:
    if proc.sleeves:
        held = np.zeros(len(panel.names), bool)
        for _, sleeve in proc.sleeves:
            held[members_at(sleeve, panel, i0)] = True
        return np.flatnonzero(held)
    at_close = _at_close(panel, np.arange(len(panel.names)), i0)
    seed = np.maximum(panel.first + proc.warm_bars, panel.funded)
    eligible = (seed <= i0) & at_close
    allowed = universe(proc, panel)
    out = np.flatnonzero(allowed & eligible)
    if proc.liquid and len(out) > proc.liquid['markets']:
        if panel.volume is None:
            raise StandardError('the liquid rule reads traded value, which this panel does not hold')
        n = _bars(proc.liquid['days'], proc.interval)
        mean = panel.volume[max(i0 - n + 1, 0) : i0 + 1, out].mean(axis=0)
        out = np.sort(out[np.lexsort((out, -mean))[: proc.liquid['markets']]])
    return out


def first_row(proc: Procedure, panel: Panel) -> int:
    def leaves(p: Procedure) -> list[Procedure]:
        return [leaf for _, s in p.sleeves for leaf in leaves(s)] if p.sleeves else [p]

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


def _positions(proc, params, panel, i0, i1, members, fee, memo):
    held = np.zeros((i1 - i0 + 1, len(members)))
    return window_book(proc, params, panel, i0, i1, members, fee, memo, held), held


def _sleeve_part(proc, params, panel, i0, i1, members, fee, memo, history):
    curve, held = _positions(proc, params, panel, i0, i1, members, fee, memo)
    full = np.zeros((i1 - i0 + 1, len(panel.names)))
    full[:, members] = held
    return curve, full, history


def _fixed(proc: Procedure, panel: Panel, i0: int, i1: int, fee: float, memo: dict) -> dict:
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
        made = _sleeve_part(sleeve, sleeve.grid[0], part, j0, j1, mem, fee, sub, np.zeros(0))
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
) -> np.ndarray:
    if proc.sleeves and proc.gates:
        return gated(proc, params, panel, i0, i1, members, fee, memo, held)
    if 'top_per_side' in proc.construction:
        return concentrated(proc, params, panel, i0, i1, members, fee, memo, held)
    if 'book_vol_pct' in proc.construction:
        return scaled(proc, params, panel, i0, i1, members, fee, memo, held)
    kind = proc.construction['kind']
    if kind == 'sleeves':
        parts = memo.get(('parts', fee))
        found = (
            {n: parts[n][i0] for n, _ in proc.sleeves} if parts is not None else _fixed(proc, panel, i0, i1, fee, memo)
        )
        return portfolio(proc, params, panel, i0, i1, members, fee, found, held)
    X = exposure(proc, params, panel, i0, i1, members, memo)
    vol, share = memo['vol'], memo['breadth']
    if kind == 'equal':
        return equal_book(panel, X, i0, i1, members, fee, held, proc.short_rules.get('cap_pct', 0) / 100)
    if kind == 'slots':
        return slots(proc, panel, X, i0, i1, members, fee, held)
    if kind == 'legs':
        return legs(proc, panel, X, i0, i1, members, fee, held)
    if kind == 'slot_vol_target':
        return slot_weights(proc, panel, X, i0, i1, members, fee, vol, share, held)
    return weights(proc, panel, X, i0, i1, members, fee, vol, held)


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
) -> np.ndarray:
    if 'book_open' not in memo:  # no window or cost changes it
        memo['book_open'] = gate_open(proc, panel, members)[:, 0] > 0
    C, H = _positions(proc.ungated, params, panel, i0, i1, members, fee, memo)
    on, fees = memo['book_open'][i0 : i1 + 1], panel.fees(fee, members)
    P, F, flat = panel.close[i0 : i1 + 1, members], panel.funding[i0:i1, members], np.zeros(len(members))
    open_now, equity, out = False, 1.0, [1.0]
    for r in range(len(C)):
        into = None
        open_next = on[r]
        if r and open_next != open_now:  # the book pays its own entry at i0, as every book does
            if into is None:
                into, _ = _drift(H[r - 1], 1.0, np.nan_to_num(P[r] / P[r - 1] - 1), F[r - 1], P, r - 1, flat)
            equity *= 1 - _charge(np.abs(into), fees)
        if held is not None:
            held[r] = H[r] if open_next else 0.0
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
) -> np.ndarray:
    c = proc.construction
    names = [n for n, _ in proc.sleeves]
    C = np.stack([parts[n][0] for n in names], axis=1)
    H = np.stack([parts[n][1][:, members] for n in names], axis=0)  # sleeve x row x member
    days = [list(parts[n][2]) for n in names]
    gross = np.array([p.trade_gross for _, p in proc.sleeves])
    target = params['target_vol_pct'] / 100
    floor, risk_floor = c.get('floor_vol_pct', 0) / 100, c.get('risk_floor_pct', 0) / 100
    halflife = _halflife(c, 1)  # the sleeves' returns are daily
    year = math.sqrt(YEAR_DAYS)
    g = panel.grid
    V, equity, mark, out = np.zeros(len(names)), 1.0, 0, [1.0]
    tail = C
    with np.errstate(divide='ignore', invalid='ignore'):
        steps = np.where(tail[:-1] > 0, tail[1:] / tail[:-1], 0.0)
    f = None  # Every reset pays the rates in force at i0. An untouched book needs no quote.
    for t in range(i0, i1 + 1):
        r = t - i0
        if r and g[t] % DAY_MS == 0:
            with np.errstate(divide='ignore', invalid='ignore'):
                for d, lr in zip(days, np.log(np.maximum(C[r], 1e-12) / np.maximum(C[mark], 1e-12))):
                    d.append(float(lr))
            mark = r
        rebalance = _due(panel, t, i0, c['rebalance'])
        if rebalance:
            n = min(len(d) for d in days)
            a, k = np.full(len(names), 1 / len(names)), 1.0
            if n >= c['min_days']:
                inv = 1 / np.maximum([_std(np.array(d[-c['vol_days'] :]), halflife) * year for d in days], floor)
                a = inv / inv.sum()
                if target:
                    span = min(n, c['risk_days'])  # the days every sleeve has
                    mixed = np.array([d[-span:] for d in days]).T @ a
                    k = target / max(float(_std(mixed, halflife)) * year, risk_floor)
            full_gross = float(a @ gross)
            k = min(k, c['max_gross'] / full_gross)
        if rebalance:
            new = k * a * equity
            if r:
                if f is None:
                    f = panel.fees(fee, members)
                equity -= (
                    f * float(np.abs(new - V) @ np.abs(H[:, r]).sum(axis=1))
                    if np.ndim(f) == 0
                    else float(np.abs(new - V) @ (np.abs(H[:, r]) @ f))
                )
            V = k * a * equity
        if held is not None:
            held[r] = np.tensordot(V, H[:, r], axes=1) / equity if equity > 0 else 0.0
        if t == i1:
            break
        step = steps[r]
        remaining = V * step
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


def market_exposure(
    proc: Procedure, params: dict, panel: Panel, members: Sequence[int] | None = None, out: np.ndarray | None = None
) -> np.ndarray:
    X = np.zeros(panel.close.shape) if out is None else out
    for j in range(len(panel.names)) if members is None else members:
        a, b = (panel.first[j], panel.last[j])
        seed = max(a + proc.warm_bars, panel.funded[j])
        if seed > b:
            continue
        closes = panel.close[a : b + 1, j]
        x = np.array(_path(proc.family, params, closes, seed - a))
        if proc.sides == 'long_short':
            x = x - np.array(_path(proc.family, params, -closes, seed - a))
        if proc.family == 'listing':
            x[max(a + _bars(params['days'], proc.interval) - seed, 0) :] = 0.0
        X[seed : b + 1, j] = x
    return X


def revert_exposure(proc: Procedure, params: dict, panel: Panel) -> np.ndarray:
    entry, out, hold = (params['entry'], params['exit'], params['hold'])
    T, M = panel.close.shape
    seed = np.maximum(panel.first + proc.warm_bars, panel.funded)
    lo, at, side, since, wait = (0, int(seed.min()) if M else T, np.zeros(M), np.zeros(M, int), np.zeros(M))
    t = np.arange(lo, T)[:, None]
    live = (t >= seed[None, :]) & (t <= panel.last[None, :])
    deciding = live
    back = max(0, lo - params['n'])
    score = np.where(deciding, stretch(params, from_row(panel, back))[lo - back :], np.nan)
    if params['scope'] == 'relative':
        mine = score[:, universe(proc, panel)]
        mid, rows = (np.full(T - lo, np.nan), np.isfinite(mine).any(axis=1))
        mid[rows] = np.nanmedian(mine[rows], axis=1)
        score = score - mid[:, None]
    score = np.where(deciding, score, 0.0)
    two = proc.sides == 'long_short'
    X = np.zeros((T, M))
    for i in range(at, T):
        s, on = (score[i - lo], deciding[i - lo])
        back = np.where(side > 0, s >= -out, s <= out)
        leave = (side != 0) & (back | (i - since >= hold) | ~on)
        wait = np.where(leave, np.where(back, 0.0, side), wait)
        side = np.where(leave, 0.0, side)
        reset = (wait > 0) & (s >= -out) | (wait < 0) & (s <= out)
        wait = np.where(reset, 0.0, wait)
        flat = (side == 0) & on & (wait == 0)
        long_, short = (flat & (s <= -entry), flat & (s >= entry) & two)
        side = np.where(long_, 1.0, np.where(short, -1.0, side))
        since = np.where(long_ | short, i, since)
        X[i] = side
    return X


def _trading(panel: Panel, members: np.ndarray, t, *, at_close: bool = False) -> np.ndarray:
    if at_close:
        return _at_close(panel, members, t)
    return panel.last[members] >= np.minimum(t + 1, len(panel.grid) - 1)


def _at_close(panel: Panel, members: np.ndarray, t) -> np.ndarray:
    return panel.last[members] >= t


def xs_exposure(
    proc: Procedure, params: dict, panel: Panel, i0: int, i1: int, members: np.ndarray, head: np.ndarray | None = None
) -> np.ndarray:
    """Cross-sectional momentum over one window: re-ranked at its first bar and each new UTC week.

    Long the ``top`` members by trailing return that rose, short the ``top`` that fell when
    the procedure is two-sided; ties in name order. With ``gate_days`` the long side trades
    only while BTC closes above its SMA, the short side only while it closes below.
    """
    n, k = _bars(params['days'], proc.interval), params['top']
    gate = _bars(params['gate_days'], proc.interval) if params['gate_days'] else 0
    btc = panel.names.index(BTC) if BTC in panel.names else None
    if gate and btc is None:
        raise StandardError('the BTC trend gate needs BTC in the store')
    X, x, at = _headed(panel, i0, i1, head)
    for t in range(at, i1 + 1):
        if _due(panel, t, i0, 'week'):
            x = np.zeros(len(panel.names))
            up = down = True
            if gate:
                a = panel.first[btc]
                ok = a <= t <= panel.last[btc] and t - a >= gate
                closes = panel.close[a : t + 1, btc].tolist() if ok else []
                up = ok and trend.decide('sma', {'n': gate}, closes, t - a).long
                down = ok and trend.decide('sma', {'n': gate}, [-c for c in closes], t - a).long
            live = members[_at_close(panel, members, t) & (t - n >= panel.first[members])]
            ranked = sorted(
                ((panel.close[t, j] / panel.close[t - n, j] - 1, j) for j in live), key=lambda r: (-r[0], r[1])
            )
            if up:
                x[[j for r, j in ranked[:k] if r > 0]] = 1.0
            if down and proc.sides == 'long_short':
                x[[j for r, j in ranked[::-1][:k] if r < 0]] = -1.0
        X[t - i0] = x
    return X


def _rank_ties(proc: Procedure) -> str | None:
    return proc.construction.get('rank_ties')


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
            x = _ends(j, score, q, M, rank_ties=_rank_ties(proc))
        X[t - i0] = x
    return X


def carry_exposure(
    proc: Procedure, params: dict, panel: Panel, i0: int, i1: int, members: np.ndarray, head: np.ndarray | None = None
) -> np.ndarray:
    n, M = (_bars(params['days'], proc.interval), len(panel.names))
    paid = _running(panel.funding)
    X, x, at = _headed(panel, i0, i1, head)
    for t in range(at, i1 + 1):
        if _due(panel, t, i0, 'week'):
            j = members[_at_close(panel, members, t) & (t - n >= panel.funded[members])]
            x = _ends(j, paid[t, j] - paid[t - n, j], params['q'], M, rank_ties=_rank_ties(proc))
        X[t - i0] = x
    return X


def breadth(panel: Panel, bars: int, allowed: np.ndarray, lo: int = 0) -> np.ndarray:
    c, first, last = (panel.close[lo:, allowed], panel.first[allowed], panel.last[allowed])
    T = len(panel.close)
    sums = _running(np.nan_to_num(panel.close[:, allowed]))
    sma, s = (np.full(c.shape, np.nan), max(lo, bars - 1))
    sma[s - lo :] = (sums[s + 1 :] - sums[s + 1 - bars : T - bars + 1]) / bars
    t = np.arange(lo, T)[:, None]
    ready = (t - first[None, :] >= bars) & (t <= last[None, :])
    count = ready.sum(axis=1)
    with np.errstate(invalid='ignore', divide='ignore'):
        return np.where(count > 0, (ready & (c > sma)).sum(axis=1) / count, np.nan)


def equal_inputs(panel: Panel, X: np.ndarray | None, i0: int, i1: int, members: np.ndarray) -> tuple:
    P, F = (panel.close[i0 : i1 + 1, members], panel.funding[i0:i1, members])
    P = P[np.maximum.accumulate(np.where(np.isnan(P), 0, np.arange(len(P))[:, None]), axis=0), np.arange(P.shape[1])]
    xs = np.ones((i1 - i0 + 1, len(members)), order='F') if X is None else X[:, members]
    return P, F, xs


def passive_hold(panel: Panel, a: int, b: int, owned: np.ndarray, fee: float) -> np.ndarray:
    """Buy once. A market paid out during the holding period leaves its proceeds in cash."""
    return equal_book(panel, None, a, b, owned, fee)


def equal_book(
    panel: Panel,
    X: np.ndarray | None,
    i0: int,
    i1: int,
    members: np.ndarray,
    fee: float,
    held: np.ndarray | None = None,
    cap: float = 0.0,
) -> np.ndarray:
    if not len(members):
        return np.ones(i1 - i0 + 1)
    P, F, xs = equal_inputs(panel, X, i0, i1, members)
    fees = panel.fees(fee, members)
    values = _sleeve_values(P, F, xs[:-1], fees)
    if cap and (xs[:-1] < 0).any():
        for t, k in np.argwhere(xs < 0):
            total = values[t].sum()
            if t and xs[t, k] == xs[t - 1, k]:
                continue
            if total <= 0 or xs[t, k] * values[t, k] / total >= -cap * (1 + 1e-12):
                continue
            end = t + 1 + int(np.argmax(np.append(xs[t + 1 :, k] != xs[t, k], True)))
            xs[t:end, k] *= cap / -(xs[t, k] * values[t, k] / total)
            values[:, k] = _sleeve_values(
                P[:, [k]], F[:, [k]], xs[:-1, [k]], fees if np.ndim(fees) == 0 else fees[[k]]
            )[:, 0]
    if held is not None:
        notional = xs * values
        if (xs < 0).any():
            changed = xs != np.vstack([np.zeros((1, len(members))), xs[:-1]])
            at = np.maximum.accumulate(np.where(changed, np.arange(len(xs))[:, None], 0), axis=0)
            notional = np.where(
                xs < 0, xs * np.take_along_axis(values, at, axis=0) * P / np.take_along_axis(P, at, axis=0), notional
            )
        total = values.sum(axis=1, keepdims=True)
        held[:] = np.divide(np.where(values > 0, notional, 0.0), total, out=np.zeros_like(notional), where=total > 0)
    return values.mean(axis=1)


def _sleeve_values(P: np.ndarray, F: np.ndarray, x: np.ndarray, fee) -> np.ndarray:
    end_marks = P[1:]
    ret = end_marks / P[:-1] - 1
    prev = np.vstack([np.zeros((1, x.shape[1])), x[:-1]])
    step, traded = (1 + x * ret - x * F, np.abs(x - prev))
    if (x < 0).any():
        entry = np.maximum.accumulate(np.where(x != prev, np.arange(len(x))[:, None], 0), axis=0)
        pe = np.take_along_axis(P, entry, axis=0)
        paid = np.vstack([np.zeros((1, x.shape[1])), np.cumsum(P[:-1] * F, axis=0)])
        pe_paid = np.take_along_axis(paid, entry, axis=0)

        def short(P_t, paid_t):
            return 1 - x * (1 - P_t / pe + (paid_t - pe_paid) / pe)

        now, then = (short(P[:-1], paid[:-1]), short(end_marks, paid[1:]))
        with np.errstate(invalid='ignore', divide='ignore'):
            step = np.where(x < 0, np.where(now > 0, np.maximum(then, 0.0) / now, 0.0), step)
            back = np.vstack(
                [np.zeros((1, x.shape[1])), np.where(then[:-1] > 0, -x[:-1] * P[1:-1] / pe[:-1] / then[:-1], 0.0)]
            )
        traded = np.where((prev < 0) & (x != prev), back + np.abs(x), traded)
    growth = np.maximum((1 - fee * traded) * step, 0.0)
    return np.vstack([np.ones((1, x.shape[1])), np.cumprod(growth, axis=0)])


def _live(panel: Panel, members: np.ndarray, i0: int, i1: int) -> np.ndarray:
    return panel.last[members] >= np.minimum(np.arange(i0, i1 + 1) + 1, len(panel.grid) - 1)[:, None]


def slots(
    proc: Procedure,
    panel: Panel,
    X: np.ndarray,
    i0: int,
    i1: int,
    members: np.ndarray,
    fee: float,
    held: np.ndarray | None = None,
) -> np.ndarray:
    K = proc.construction['slots']
    n = i1 - i0 + 1
    column = {j: k for k, j in enumerate(members.tolist())}
    live = _live(panel, members, i0, i1)
    at, which = np.nonzero((X[:n][:, members] != 0) & live)
    wanted, rows = (members[which], np.searchsorted(at, np.arange(n + 1)).tolist())
    series = {}
    q, entry, cash, out = ({}, {}, 1.0, [1.0])
    fees = np.broadcast_to(panel.fees(fee, members), len(members)).tolist()

    def taken(j: int) -> tuple:
        alive = live[:, column[j]]
        return tuple(map(memoryview, (panel.close[i0 : i1 + 1, j], panel.funding[i0:i1, j], X[:n, j], alive)))

    at = i0
    for r in range(at - i0, n):
        t = i0 + r
        for j in list(q):
            closes, _, wants, alive = series[j]
            want = wants[r]
            v = q[j]
            if not alive[r] or not (want > 0 < v or want < 0 > v or want == 0 == v):
                cash += v * closes[r] - abs(v * closes[r]) * fees[column[j]]
                del q[j]
        if len(q) < K:
            js = wanted[rows[r] : rows[r + 1]]
            if q:
                js = np.array([j for j in js.tolist() if j not in q], dtype=int)
            if len(js):
                gross = worth = 0.0
                for j, v in q.items():
                    gross += abs(v) * series[j][0][r]
                    worth += v * series[j][0][r]
                equity = cash + worth
                sides = X[r, js]
                for k in _queue(proc, panel, t, js, sides)[: K - len(q)]:
                    j, want = (int(js[k]), float(sides[k]))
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
                        q[j], entry[j] = (-size / price, price)
        if held is not None:
            worth = 0.0
            for j, v in q.items():
                worth += v * series[j][0][r]
            value = np.float64(cash + worth)
            for j, v in q.items():
                held[r, column[j]] = v * series[j][0][r] / value
        if t == i1:
            break
        paid, gone = (0.0, [])
        for j, v in q.items():
            closes, funding = series[j][:2]
            paid += v * closes[r] * funding[r]
            mark = closes[r + 1]
            if v < 0 and mark >= LIQUIDATION * entry[j]:
                gone.append(j)
        cash -= paid
        for j in gone:
            cash += q.pop(j) * LIQUIDATION * entry[j]
        worth = 0.0
        for j, v in q.items():
            worth += v * series[j][0][r + 1]
        equity = cash + worth
        if equity <= 0:
            return np.array(out + [0.0] * (i1 - t))
        out.append(equity)
    return np.array(out)


def _drift(
    h: np.ndarray, equity: float, ret_t: np.ndarray, F_t: np.ndarray, P: np.ndarray, t: int, entry: np.ndarray | None
) -> tuple[np.ndarray, float]:
    gone, r = (None, ret_t)
    mark = P[t + 1]
    if entry is not None and np.count_nonzero(h < 0):
        with np.errstate(invalid='ignore'):
            gone = (h < 0) & (entry > 0) & (mark >= LIQUIDATION * entry)
        if not np.count_nonzero(gone):
            gone = None
        else:
            r = np.where(gone, LIQUIDATION * entry / P[t] - 1, r)
    step = h @ r - h @ F_t
    marked = h * (1 + r) / (1 + step)
    if gone is not None:
        marked = np.where(gone, 0.0, marked)
    return (marked, equity * (1 + step))


def weights(
    proc: Procedure,
    panel: Panel,
    X: np.ndarray,
    i0: int,
    i1: int,
    members: np.ndarray,
    fee: float,
    vol: np.ndarray,
    held: np.ndarray | None = None,
) -> np.ndarray:
    c = proc.construction
    bars, cadence = (_bars(c['vol_days'], proc.interval), c['rebalance'])
    halflife = _halflife(c, stores.bars_per_day(proc.interval))
    start = max(0, i0 - bars) if c['kind'] == 'vol_target' else i0
    P, F = (panel.close[start : i1 + 1, members], panel.funding[i0:i1, members])
    ret = np.nan_to_num(P[1:] / P[:-1] - 1)
    h, entry, equity, out = np.zeros(len(members)), np.zeros(len(members)), 1.0, [1.0]
    rows = i1 - i0 + 1
    ts = np.arange(i0, i1 + 1)
    X = np.ascontiguousarray(X[:rows, members])
    inv_all = np.ascontiguousarray(_inverse(vol[i0 : i1 + 1, members]))
    inv_all[~_trading(panel, members, ts[:, None])] = 0.0
    fees = panel.fees(fee, members)
    shorting = bool((X < 0).any())
    due = np.ones(rows, dtype=bool)
    if cadence != 'bar':
        period = _period(panel.grid[i0 : i1 + 1], cadence)
        due[1:] = period[1:] != period[:-1]
    side = np.sign(X)
    due[1:] |= (side[1:] != side[:-1]).any(axis=1)
    at = i0
    for t, rebalance in enumerate(due[at - i0 :].tolist(), at):
        x = X[t - i0]
        if rebalance:
            inv = inv_all[t - i0]
            base = x * inv
            gross = np.abs(base).sum()
            target = base / gross if gross > 0 else base
            book_vol = _book_vol(ret, t - start, bars, target, proc.interval, halflife)
            target = target * (min(1.0, c['target_vol_pct'] / 100 / book_vol) if book_vol > 0 else 1.0)
            target = _capped(proc, target)
            target, remaining = _weight_trade(target, h, fees)
            equity *= remaining
            if shorting:
                entry = np.where((target < 0) & (h >= 0), P[t - start], entry)
            h = target
        if held is not None:
            held[t - i0] = h
        if t == i1:
            break
        h, equity = _drift(h, equity, ret[t - start], F[t - i0], P, t - start, entry if shorting else None)
        if equity <= 0:
            return np.array(out + [0.0] * (i1 - t))
        out.append(equity)
    return np.array(out)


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
                filled, remaining = _weight_trade(book, h, fees)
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


def slot_weights(
    proc: Procedure,
    panel: Panel,
    X: np.ndarray,
    i0: int,
    i1: int,
    members: np.ndarray,
    fee: float,
    vol: np.ndarray,
    share: np.ndarray | None,
    held: np.ndarray | None = None,
) -> np.ndarray:
    c = proc.construction
    K, bars, cadence, band = (c['slots'], _bars(c['vol_days'], proc.interval), c['rebalance'], c['band_pct'] / 100)
    halflife = _halflife(c, stores.bars_per_day(proc.interval))
    start = max(0, i0 - bars)
    P, F = (panel.close[start : i1 + 1, members], panel.funding[i0:i1, members])
    ret = np.nan_to_num(P[1:] / P[:-1] - 1)
    h, side, entry, equity, out = (np.zeros(len(members)), np.zeros(len(members)), np.zeros(len(members)), 1.0, [1.0])
    exposures, trading = (X[: i1 - i0 + 1][:, members], _live(panel, members, i0, i1))
    at = i0
    for t in range(at, i1 + 1):
        x, live = (exposures[t - i0], trading[t - i0])
        before = side.copy()
        keep = live & (np.sign(x) == side)
        side = np.where(keep, side, 0.0)
        free = K - np.count_nonzero(side)
        if free:
            want = np.flatnonzero((side == 0) & (x != 0) & live)
            if len(want) > free:
                want = want[_queue(proc, panel, t, members[want], x[want])[:free]]
            side[want] = np.sign(x[want])
        changed = side != before
        resumed = False
        if _due(panel, t, i0, cadence) or changed.any() or resumed:
            inv = _inverse(vol[t, members]) * (side != 0)
            base = side * inv / inv.sum() * np.count_nonzero(side) / K if inv.sum() > 0 else side / K
            book_vol = _book_vol(ret, t - start, bars, base, proc.interval, halflife)
            scale = min(1.0, c['target_vol_pct'] / 100 / book_vol) if book_vol > 0 else 1.0
            if c['breadth_days']:
                scale *= _breadth_scale(share[t], c['breadth_floor_pct'], c['breadth_full_pct'])
            target = _capped(proc, base * scale)
            new = np.where(changed | (np.abs(target - h) >= band), target, h)
            if np.abs(new).sum() > 1 + 1e-12:
                new = target
            new, remaining = _weight_trade(new, h, panel.fees(fee, members))
            equity *= remaining
            entry = np.where((new < 0) & (h >= 0), P[t - start], entry)
            h = new
        if held is not None:
            held[t - i0] = h
        if t == i1:
            break
        h, equity = _drift(h, equity, ret[t - start], F[t - i0], P, t - start, entry)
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
        if 'vol_days' in con:
            key = (
                'volatility',
                _bars(con['vol_days'], proc.interval),
                _halflife(con, stores.bars_per_day(proc.interval)),
            )
            paths = memo.setdefault('paths', {})
            if key not in paths:
                paths[key] = volatility(panel, *key[1:])
            memo['vol'] = paths[key]
        memo['breadth'] = (
            breadth(panel, _bars(con['breadth_days'], proc.interval), memo['universe'])
            if con.get('breadth_days')
            else None
        )
    cell, G = json.dumps(params, sort_keys=True), memo['gates']
    if proc.family in RANKED:
        if (cell, i0, i1) not in memo:  # a book that ends on a boundary also enters the window starting there
            memo[cell, i0, i1] = _gated(
                RANKED[proc.family](proc, params, panel, i0, i1, members), None if G is None else G[i0 : i1 + 1]
            )
        X = memo[cell, i0, i1]
    else:
        if cell not in memo or (
            proc.family not in RULES and not set(members) <= memo.get('path_members', {}).get(cell, set())
        ):
            memo[cell] = _packed(_gated(rule_path(proc, params, panel, memo, members), G))
        X = memo[cell][i0 : i1 + 1].astype(float)
    return _as_traded(proc, panel, X, i0)


def _as_traded(proc: Procedure, panel: Panel, X: np.ndarray, i0: int) -> np.ndarray:
    if proc.lag:
        X = np.vstack([np.zeros((1, X.shape[1])), X[:-1]])
    return short_rules(proc, panel, X, i0)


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


def bought(proc: Procedure, panel: Panel, i0: int, members: np.ndarray) -> np.ndarray:
    """Buy only at the opening close, even for a book that can take new listings later."""
    owned = members
    if proc.sleeves:
        # Skip missing prices at the portfolio's initial close.
        price = panel.close[i0, owned]
        owned = owned[_at_close(panel, owned, i0) & np.isfinite(price) & (price > 0)]
    return owned


def hold_chain(panel: Panel, spans: list, fee: float, curves: list | None = None) -> np.ndarray:
    periods = []
    for i, (a, b, owned) in enumerate(spans):
        periods.append((a, b, owned, None if curves is None else curves[i]))
    return chain(
        [curve if curve is not None else passive_hold(panel, a, b, owned, fee) for a, b, owned, curve in periods]
    )


RULES = {'burst': burst_exposure, 'revert': revert_exposure}


RANKED = {'xsmom': xs_exposure, 'flow': flow_exposure, 'carry': carry_exposure}


@dataclass(frozen=True)
class Book:
    i0: int
    i1: int
    members: np.ndarray
    curve: np.ndarray
    hold: np.ndarray
    held: np.ndarray


def book(proc, cell, panel, start_ms, end_ms, *, version, fee_bps=None):
    if version not in (1, 2) or type(version) is not int:
        raise ValueError('unsupported historical replay')
    memo = {'replay_version': version}
    fee = (FEE_BPS if fee_bps is None else fee_bps) / 10_000
    one = proc.pinned(cell)
    g = panel.grid
    i0 = int(np.searchsorted(g, start_ms))
    i1 = len(g) - 1 if end_ms is None else int(np.searchsorted(g, end_ms, 'right')) - 1
    if i1 < i0:
        raise ValueError(f'the store holds no bar from {utc(start_ms)}' + (f' to {utc(end_ms)}' if end_ms else ''))
    if version == 2:
        members, curve, held, holds = continued(one, panel, i0, i1, fee, memo)
        return Book(i0, i1, members, curve, hold_chain(panel, holds, fee), held)
    own = members = members_at(one, panel, i0)
    held = np.zeros((i1 - i0 + 1, len(own)))
    curve = window_book(one, one.grid[0], panel, i0, i1, own, fee, memo, held)
    holds = [(i0, i1, bought(one, panel, i0, own))]
    return Book(i0, i1, members, curve, hold_chain(panel, holds, fee), held)


def replayed_from(panel: Panel, i0: int) -> int:
    """Allow one extra day when the scoring window begins between UTC midnights."""
    return int(np.searchsorted(panel.grid, panel.grid[i0] - (SCALE_DAYS + 1) * DAY_MS))


def top_weights(w: np.ndarray, n: int) -> np.ndarray:
    """Of one row of weights, on each side only the ``n`` largest by size (ties in column order), rescaled so the
    side keeps its whole gross, none above 1."""
    out = np.zeros_like(w)
    for sign in (1.0, -1.0):
        side = np.flatnonzero(np.sign(w) == sign)
        if not len(side):
            continue
        keep = side[np.argsort(-np.abs(w[side]), kind='stable')[:n]]
        out[keep] = np.minimum(np.abs(w[keep]) * np.abs(w[side]).sum() / np.abs(w[keep]).sum(), 1.0) * sign
    return out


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
) -> np.ndarray:
    base, g = (proc.unscaled, panel.grid)
    C, H = _positions(base, params, panel, i0, i1, members, fee, memo)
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
    target, year = (proc.construction['book_vol_pct'] / 100, math.sqrt(YEAR_DAYS))
    V, equity, mark, out, want = 0.0, 1.0, 0, [1.0], 1.0
    at = i0
    for t in range(at, i1 + 1):
        r = t - i0
        if C[r] <= 0:
            if held is not None:
                held[r:] = 0.0
            return np.array(out + [equity] * (i1 - t))
        if g[t] % DAY_MS == 0 or not r:
            if r:
                days.append(float(np.log(max(C[r], 1e-12) / max(C[mark], 1e-12))))
                mark = r
            want = (
                1.0
                if len(days) < SCALE_DAYS
                else float(
                    np.clip(target / max(float(np.std(days[-SCALE_DAYS:])) * year, 1e-09), SCALE_LEAST, SCALE_MOST)
                )
            )
        gross, held_k = (float(np.abs(H[r]).sum()), V / equity)
        k = min(want, MAX_LEVERAGE / gross) if gross > 0 else want
        reset = not r or abs(k - held_k) >= SCALE_BAND * held_k or held_k * gross > MAX_LEVERAGE
        if reset:
            new = k * equity
            if r:
                f = panel.fees(fee, members)
                equity -= abs(new - V) * (f * gross if np.ndim(f) == 0 else float(np.abs(H[r]) @ f))
                new = k * equity
            V = new
        if held is not None:
            held[r] = V * H[r] / equity if equity > 0 else 0.0
        if t == i1:
            break
        step = C[r + 1] / C[r] if C[r] > 0 else 0.0
        equity = equity + V * (step - 1)
        V *= step
        if equity <= 0:
            return np.array(out + [0.0] * (i1 - t))
        out.append(equity)
    return np.array(out)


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
) -> np.ndarray:
    H = np.zeros((i1 - i0 + 1, len(members)))
    window_book(proc.unconcentrated, params, panel, i0, i1, members, fee, memo, H)
    n = proc.construction['top_per_side']
    W = np.array([top_weights(np.where(_trading(panel, members, i0 + r), H[r], 0.0), n) for r in range(len(H))])
    return traded_to(panel, W, i0, i1, members, fee, held)


def traded_to(
    panel: Panel, W: np.ndarray, i0: int, i1: int, members: np.ndarray, fee: float, held: np.ndarray | None = None
) -> np.ndarray:
    P, F = (panel.close[i0 : i1 + 1, members], panel.funding[i0:i1, members])
    ret = np.nan_to_num(P[1:] / P[:-1] - 1)
    fees = panel.fees(fee, members)
    h, entry, equity, out, at = (np.zeros(len(members)), np.zeros(len(members)), 1.0, [1.0], i0)
    shorting = bool((W < 0).any())
    for t in range(at, i1 + 1):
        target = W[t - i0]
        target, remaining = _weight_trade(target, h, fees)
        equity *= remaining
        if shorting:
            entry = np.where(target < 0, np.where(h >= 0, P[t - i0], entry), 0.0)
        h = target
        if held is not None:
            held[t - i0] = h
        if t == i1:
            break
        h, equity = _drift(h, equity, ret[t - i0], F[t - i0], P, t - i0, entry if shorting else None)
        if equity <= 0:
            return np.array(out + [0.0] * (i1 - t))
        out.append(equity)
    return np.array(out)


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
    wins = [(w0, w1) for w0, w1, _ in _halves(one, panel) if w0 < i1 or w0 == i0]
    first = max((k for k, (w0, _) in enumerate(wins) if w0 <= i0), default=None)
    if first is None:
        return [(i0, wins[0][0] if wins else i1)] + [(w0, min(w1, i1)) for w0, w1 in wins]
    return [(w0, min(w1, i1)) for w0, w1 in wins[first:]]


def _started(proc, panel, i0, i1, fee, memo):
    out = {}
    for name, sleeve in proc.sleeves:
        sub = {'paths': memo.setdefault('paths', {}), 'replay_version': 2}

        def prepare(a, b):
            if sleeve.sleeves:
                sub['parts', fee] = {n: {a: part} for n, part in _started(sleeve, panel, a, b, fee, sub).items()}
            return members_at(sleeve, panel, a)

        segs, at = [], []
        for w0, end in _history(proc, sleeve, panel, i0):
            mem = prepare(w0, end)
            curve = window_book(sleeve, sleeve.grid[0], panel, w0, end, mem, fee, sub)
            segs.append(curve)
            at.append(panel.grid[w0 + bool(at) : end + 1])
        days = daily_log(np.concatenate(at), chain(segs))[0] if segs else np.zeros(0)
        mem = prepare(i0, i1)
        out[name] = _sleeve_part(sleeve, sleeve.grid[0], panel, i0, i1, mem, fee, sub, days)
    return out


def continued(one, panel, i0, i1, fee, memo):
    spans = _spans(one, panel, i0, i1)
    admitted = [members_at(one, panel, w0) for w0, _ in spans]
    cols = np.unique(np.concatenate(admitted)).astype(int)
    b0, at = spans[0][0], {int(c): k for k, c in enumerate(cols)}
    held, segs, holds = np.zeros((i1 - b0 + 1, len(cols))), [], []
    memo.setdefault('paths', {})
    for (w0, w1), mem in zip(spans, admitted):
        sub = memo
        if one.sleeves:
            sub = dict(memo)
            sub['parts', fee] = {n: {w0: p} for n, p in _started(one, panel, w0, w1, fee, sub).items()}
        h = np.zeros((w1 - w0 + 1, len(mem)))
        segs.append(window_book(one, one.grid[0], panel, w0, w1, mem, fee, sub, h))
        held[w0 - b0 :] = 0.0
        held[w0 - b0 : w1 - b0 + 1, [at[int(j)] for j in mem]] = h
        seed = max(w0, i0)
        owned = bought(one, panel, w0, mem)
        holds.append((seed, w1, owned[~np.isnan(panel.close[seed, owned])]))
    curve = chain(segs)[i0 - b0 :]
    return cols, curve / curve[0], held[i0 - b0 :], holds


def _load(names, grid, interval, venue, prices, fields, inputs):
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
    if (
        not valid.any(0).all()
        or np.isinf(close).any()
        or (close[valid] <= 0).any()
        or not np.all(valid.sum(0) == last - first + 1)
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


def registered(opened, paper, doc, header, data, at, rows, fields):
    """Decode the authenticated definition and the exact market inputs of its chosen cell."""
    version = stores.bound(opened, doc)
    if version not in (1, 2):
        raise ValueError('only the first two market replays are supported')
    proc = Procedure.from_json(doc)
    if proc.hash != opened['procedure_hash']:
        raise ValueError('the reconstructed strategy differs from its registration')
    cell = opened['cell']
    one = proc.pinned(cell)
    venue, interval, names = header
    raw = memoryview(data)
    grid = np.frombuffer(raw, dtype='<i8', count=rows, offset=at).copy()
    panel = _load(names, grid, interval, venue, raw[at + 8 * rows :], fields, one.panel_inputs)
    hashes = {'panel_sha256': panel.digest(), 'inputs_sha256': panel.inputs_digest(one.panel_inputs)}
    if any(paper[key] != value for key, value in hashes.items()):
        raise ValueError('the decoded market inputs differ from the published ones')
    return proc, panel, version, hashes


def recompute(opened, paper, proc, panel, version, hashes):
    """Use both costs on the same book definition. Only the ordinary paper was issued."""
    grid, cell = panel.grid, opened['cell']
    args = proc, cell, panel, opened['start_ms'], opened['end_ms']
    b = book(*args, version=version)
    ordinary = {
        'first_close_utc': utc(grid[b.i0]),
        'last_close_utc': utc(grid[b.i1]),
        'bars': b.i1 - b.i0,
        'markets': len(b.members),
        **figures(b, FEE_BPS),
        **hashes,
    }
    if json.dumps(ordinary, allow_nan=False, sort_keys=True) != json.dumps(paper, allow_nan=False, sort_keys=True):
        different = sorted(
            k for k in ordinary.keys() | paper.keys() if json.dumps(ordinary.get(k)) != json.dumps(paper.get(k))
        )
        raise ValueError('replay differs from the issued result in ' + ', '.join(different))
    stress = book(*args, version=version, fee_bps=STRESS_FEE_BPS)
    return {'paper': ordinary, 'stress': figures(stress, STRESS_FEE_BPS)}
