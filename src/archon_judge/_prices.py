"""Price, exposure and allocation arithmetic on supplied series."""
from __future__ import annotations

import hashlib
import math
from dataclasses import replace
from functools import lru_cache
from typing import TYPE_CHECKING, Callable

import numpy as np

from . import _trend as trend, record, windows as stores
from .standard import YEAR_DAYS
from .windows import DAY_MS

if TYPE_CHECKING:
    from .definition import Procedure
    from .market import Panel


BTC = 'BTC'


LONG_FIRST_DISJOINT = 'long_first_disjoint'


VOL_BLOCK = 1 << 17  # float64 values per rolling block (1 MiB, or one intact row when wider)


class StandardError(ValueError):
    """A store the standard cannot judge a procedure on."""


def _bars(days: float, interval: str) -> int:
    return math.ceil(days * stores.bars_per_day(interval))


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _digest(parts) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(part)
    return h.hexdigest()


def _byte_view(array: np.ndarray) -> memoryview | bytes:
    """Keep one contiguous view for the hash and ZIP writers without copying whole market matrices."""
    return memoryview(array).cast('B') if array.size else b''


def burst_exposure(proc: Procedure, params: dict, panel: Panel) -> np.ndarray:
    """burst: long for ``hold`` bars from each close whose log return is ``k`` trailing deviations above zero.

    A bar's z is its log return over the population standard deviation of the last ``z_days`` of
    log returns, that one included; the trigger is the market's own z (own), BTC's at the same
    close (btc) or either. The latest trigger wins; a long and a short trigger at the same close
    cancel. The short leg is the same rule on the negated closes (z at or below -k). A market
    decides from its warm-up on, as ``market_exposure``'s rules do.
    """
    n, k, hold = _bars(params['z_days'], proc.interval), params['k'], params['hold']
    T, M = panel.close.shape
    with np.errstate(invalid='ignore', divide='ignore'):
        r = np.vstack([np.zeros((1, M)), np.nan_to_num(np.log(panel.close[1:] / panel.close[:-1]))])
    s1, s2 = np.cumsum(r, axis=0), np.cumsum(r * r, axis=0)
    mean, sq = s1.copy(), s2.copy()
    mean[n:] -= s1[:-n]
    sq[n:] -= s2[:-n]
    mean, sq = mean / n, sq / n
    t = np.arange(T)[:, None]
    ready = (t - n >= panel.first[None, :]) & (t <= panel.last[None, :])
    z = np.where(ready, r / np.sqrt(np.maximum(sq - mean * mean, 1e-18)), 0.0)
    zb = None
    if params['trigger'] != 'own':
        if BTC not in panel.names:
            raise StandardError('the BTC trigger needs BTC in the store')
        zb = z[:, [panel.names.index(BTC)]]

    def last(zs: np.ndarray, zbtc: np.ndarray | None) -> np.ndarray:
        """The latest trigger at or before each close, -1 before the first."""
        trig = zs >= k
        if zbtc is not None:
            on = np.broadcast_to(zbtc >= k, zs.shape)
            trig = on if params['trigger'] == 'btc' else trig | on
        return np.maximum.accumulate(np.where(trig, t, -1), axis=0)

    up = last(z, zb)
    X = ((up >= 0) & (t - up < hold)).astype(float)
    if proc.sides == 'long_short':
        down = last(-z, None if zb is None else -zb)
        short, long_ = (down >= 0) & (t - down < hold), X > 0
        X = np.where(short & (~long_ | (down > up)), -1.0, np.where(short & long_ & (down == up), 0.0, X))
    seed = np.maximum(panel.first + proc.warm_bars, panel.funded)
    return np.where((t >= seed[None, :]) & (t <= panel.last[None, :]), X, 0.0)


def stretch(params: dict, panel: Panel) -> np.ndarray:
    """revert's stretch of each market at each boundary, from its last ``n`` closes (NaN before it has them).

    z: the close less their mean over their population standard deviation, the Bollinger band in
    deviations (0 where they do not move). rsi: RSI(``n``) less 50, the gains of the last ``n``
    moves over all of their size, times 100 (Cutler's simple average, so it reads those bars alone
    and no history before them; 0 where nothing moved).
    """
    n, c = params['n'], panel.close
    with np.errstate(invalid='ignore', divide='ignore'):
        if params['stretch'] == 'z':
            mean, sd = _rolling(c, n, np.mean), _rolling(c, n, np.std)
            return np.where(np.isnan(sd), np.nan, np.where(sd > 0, (c - mean) / sd, 0.0))
        move = np.vstack([np.full((1, c.shape[1]), np.nan), np.diff(c, axis=0)])
        up, size = _rolling(np.maximum(move, 0.0), n, np.sum), _rolling(np.abs(move), n, np.sum)
        return np.where(np.isnan(size), np.nan, np.where(size > 0, 100 * up / size - 50, 0.0))


def revert_exposure(proc: Procedure, params: dict, panel: Panel, run=None) -> np.ndarray:
    """revert: long once a market's stretch (``stretch``) is at or below ``-entry``; two-sided, also short once it is
    at or above ``entry``.

    scope own reads the market's stretch; relative reads it less the median stretch of the
    universe's markets deciding at that close, so it fades the markets that moved most against the
    rest. A position exits once the stretch is back within ``exit`` of zero or past it (a long at
    ``-exit`` or above, a short at ``exit`` or below), ``hold`` bars after it entered, or when its
    market stops trading; after a hold it waits until the stretch is back within ``exit`` to enter
    again. A long that reverts as far as ``entry`` flips short at that close. A market decides
    from its warm-up on, as ``market_exposure``'s rules do; the squeeze stop and the short cap are
    the short rules' (``short_rules``, the books). A ``run`` carried on leaves the rows before its own at zero.
    """
    entry, out, hold = params['entry'], params['exit'], params['hold']
    T, M = panel.close.shape
    seed = np.maximum(panel.first + proc.warm_bars, panel.funded)
    lo, at, side, since, wait = 0, int(seed.min()) if M else T, np.zeros(M), np.zeros(M, int), np.zeros(M)
    if run is not None and run.state is not None:
        at, (side, since, wait) = run.at, run.state
        lo = min(at, T)
    t = np.arange(lo, T)[:, None]
    live = (t >= seed[None, :]) & (t <= panel.last[None, :])
    if panel.trading is not None:
        live &= panel.trading[lo:]
    deciding = live if panel.observed is None else (live & panel.observed[lo:])
    back = max(0, lo - params['n'])  # a stretch reads its last n closes, and the move into the first of them
    score = np.where(deciding, stretch(params, from_row(panel, back))[lo - back:], np.nan)
    if params['scope'] == 'relative':
        mine = score[:, universe(proc, panel)]
        mid, rows = np.full(T - lo, np.nan), np.isfinite(mine).any(axis=1)
        mid[rows] = np.nanmedian(mine[rows], axis=1)
        score = score - mid[:, None]
    score = np.where(deciding, score, 0.0)
    two = proc.sides == 'long_short'
    X = np.zeros((T, M))
    for i in range(at, T):
        if run is not None:
            run.keep(i, side, since, wait)
        s, on = score[i - lo], deciding[i - lo]
        back = np.where(side > 0, s >= -out, s <= out)
        leave = (side != 0) & (back | (i - since >= hold) | ~on)
        if panel.observed is not None:
            leave &= on
        wait = np.where(leave, np.where(back, 0.0, side), wait)
        side = np.where(leave, 0.0, side)
        reset = (wait > 0) & (s >= -out) | (wait < 0) & (s <= out)
        wait = np.where(reset if panel.observed is None else (reset & on), 0.0, wait)
        flat = (side == 0) & on & (wait == 0)
        long_, short = flat & (s <= -entry), flat & (s >= entry) & two
        side = np.where(long_, 1.0, np.where(short, -1.0, side))
        since = np.where(long_ | short, i, since)
        X[i] = side
    return X


FLUSH_RISE_DAYS = 30  # flush buys only a market that rose over the 30 days before the last one


def flush_exposure(proc: Procedure, params: dict, panel: Panel) -> np.ndarray:
    """flush: long for ``hold`` bars from each close where the average market of the universe fell more than
    ``fall_pct`` over the last ``bars`` bars and the market itself more than ``drop_pct``, if it had risen over the
    ``FLUSH_RISE_DAYS`` days before the last one.

    When everything falls at once, borrowed longs are sold at any price while market makers step back. A market that
    had been rising is sold because its holders must, not because they know something, so it tends to come back. The
    latest trigger wins. A market decides from its warm-up on, as ``market_exposure``'s rules do.
    """
    T, M = panel.close.shape
    t = np.arange(T)[:, None]
    live = (t >= panel.first[None, :]) & (t <= panel.last[None, :])
    if panel.observed is not None:
        live = live & panel.observed
    if panel.trading is not None:
        live &= panel.trading

    def moved(bars: int) -> np.ndarray:
        """Each market's percent move over the ``bars`` bars to each close, NaN without both closes."""
        out = np.full((T, M), np.nan)
        both = live[bars:] & live[:-bars]
        out[bars:][both] = (panel.close[bars:][both] / panel.close[:-bars][both] - 1) * 100
        return out
    fell, day = moved(params['bars']), _bars(1, proc.interval)
    rose = np.full((T, M), np.nan)
    rose[day:] = moved(_bars(FLUSH_RISE_DAYS, proc.interval))[:-day]
    mine = fell[:, universe(proc, panel)]
    counted = np.isfinite(mine).sum(axis=1)
    average = np.divide(np.nansum(mine, axis=1), counted, out=np.zeros(T), where=counted > 0)
    with np.errstate(invalid='ignore'):
        trigger = (average < -params['fall_pct'])[:, None] & (fell < -params['drop_pct']) & (rose > 0)
    latest = np.maximum.accumulate(np.where(trigger, t, -1), axis=0)
    seed = np.maximum(panel.first + proc.warm_bars, panel.funded)
    return np.where((latest >= 0) & (t - latest < params['hold']) & (t >= seed[None, :]) & (t <= panel.last[None, :]),
                    1.0, 0.0)


DIP_LOWS, DIP_RUNS = (1, 2, 4), (3, 4)  # dips counts lows of n, 2n and 4n closes, and three and four falls in a row


def dips_exposure(proc: Procedure, params: dict, panel: Panel) -> np.ndarray:
    """dips: long the share of five signs of a market fallen too far that are on (``DIP_LOWS``, ``DIP_RUNS``).

    Each low and each run of falls turns its sign on, and a close above the average of the last ``n`` turns every one
    off, so the position grows as a fall goes on and is sold into the bounce. A bar nobody saw changes nothing.
    """
    c, n, (T, M) = panel.close, params['n'], panel.close.shape
    t = np.arange(T)[:, None]
    live = (t >= panel.first[None, :]) & (t <= panel.last[None, :])
    seen = live if panel.observed is None else live & panel.observed
    fell = np.vstack([np.zeros((1, M)), np.diff(c, axis=0) < 0])
    with np.errstate(invalid='ignore'):
        signs = [c <= _rolling(c, k * n, np.min) for k in DIP_LOWS] + [_rolling(fell, k, np.min) == 1 for k in DIP_RUNS]
        bounced = seen & (c > _rolling(c, n, np.mean))
    latest = lambda at: np.maximum.accumulate(np.where(at, t, -1), axis=0)  # noqa: E731
    over, held = latest(bounced), live & (t >= np.maximum(panel.first + proc.warm_bars, panel.funded)[None, :])
    return np.where(held, sum((latest(seen & on) > over).astype(float) for on in signs) / len(signs), 0.0)


RESIDUAL_MIN_DAYS = 5  # fewer closes leave a regression no residual to rank


def _period(stamp_ms, cadence: str):
    """The UTC day, the week starting Monday (the epoch was a Thursday) or the UTC month a boundary falls in,
    of one stamp or an array of them."""
    if cadence == 'month':
        return np.asarray(stamp_ms, dtype=np.int64).astype('datetime64[ms]').astype('datetime64[M]').astype(np.int64)
    return stamp_ms // DAY_MS if cadence == 'day' else (stamp_ms // DAY_MS + 3) // 7


def _due(panel: Panel, t: int, i0: int, cadence: str) -> bool:
    return cadence == 'bar' or t == i0 or _period(panel.grid[t], cadence) != _period(panel.grid[t - 1], cadence)


def _at_close(panel: Panel, members: np.ndarray, t) -> np.ndarray:
    if panel.trading is not None:
        return panel.trading[t, members]
    return panel.last[members] >= t if panel.observed is None else panel.observed[t, members]


def _headed(panel: Panel, i0: int, i1: int, head: np.ndarray | None) -> tuple[np.ndarray, np.ndarray, int]:
    """A ranked book's rows from i0 to fill, the ranking it holds and the boundary to rank from: i0, or past ``head``,
    its first rows already worked out (``Replayed.rows``)."""
    X = np.zeros((i1 - i0 + 1, len(panel.names)))
    if head is None:
        return X, np.zeros(len(panel.names)), i0
    X[:len(head)] = head
    return X, head[-1], i0 + len(head)


def _rank_ties(proc: Procedure, panel: Panel) -> str | None:
    return LONG_FIRST_DISJOINT if panel.trading is not None else proc.construction.get('rank_ties')


def _ends(names: np.ndarray, score: np.ndarray, q: float, M: int, short: bool = True,
          *, rank_ties: str | None = None) -> np.ndarray:
    """Long the q share of ``names`` with the lowest score and short the q share with the highest, ties in name order.

    Each end selects max(1, round(q * n)) markets, never more than half. With long_first_disjoint,
    the short end skips the selected longs. Otherwise a short overwrites an overlapping long.
    """
    x = np.zeros(M)
    k = min(max(1, math.floor(q * len(names) + 0.5)), len(names) // 2)
    if k:
        x[names[np.lexsort((names, score))[:k]]] = 1.0
        if short:
            high = names[np.lexsort((names, -score))]
            if rank_ties == LONG_FIRST_DISJOINT:
                high = high[x[high] == 0]
            x[high[:k]] = -1.0
    return x


def xs_exposure(proc: Procedure, params: dict, panel: Panel, i0: int, i1: int, members: np.ndarray,
                head: np.ndarray | None = None) -> np.ndarray:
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
                closes = panel.close[a:t + 1, btc].tolist() if ok else []
                up = ok and trend.decide('sma', {'n': gate}, closes, t - a).long
                down = ok and trend.decide('sma', {'n': gate}, [-c for c in closes], t - a).long
            live = members[_at_close(panel, members, t) & (t - n >= panel.first[members])]
            ranked = sorted(((panel.close[t, j] / panel.close[t - n, j] - 1, j) for j in live),
                            key=lambda r: (-r[0], r[1]))
            if up:
                x[[j for r, j in ranked[:k] if r > 0]] = 1.0
            if down and proc.sides == 'long_short':
                x[[j for r, j in ranked[::-1][:k] if r < 0]] = -1.0
        X[t - i0] = x
    return X


def btc_trend(panel: Panel, bars: int) -> np.ndarray:
    """At each boundary: 1 where BTC closes above its ``bars``-bar SMA, -1 below, 0 where it lacks the history.

    ``trend``'s own SMA rule on BTC's closes and on their negation, as the xsmom gate reads it.
    """
    if BTC not in panel.names:
        raise StandardError('the BTC trend gate needs BTC in the store')
    j = panel.names.index(BTC)
    a, b = panel.first[j], panel.last[j]
    out = np.zeros(len(panel.grid))
    if b - a >= bars:
        closes = panel.close[a:b + 1, j]
        up = trend.exposure_path('sma', {'n': bars}, closes, start=bars)
        down = trend.exposure_path('sma', {'n': bars}, -closes, start=bars)
        out[a + bars:b + 1] = np.array(up) - np.array(down)
    return out


def btc_fall_pct(panel: Panel, bars: int) -> np.ndarray:
    """At each boundary, how far in percent BTC's close is below the highest of its last ``bars`` closes, that one
    included; infinite where it lacks them, so a gate on it stays shut there."""
    if BTC not in panel.names:
        raise StandardError('the BTC fall gate needs BTC in the store')
    j = panel.names.index(BTC)
    a, b = panel.first[j], panel.last[j]
    out = np.full(len(panel.grid), np.inf)
    if b - a + 1 >= bars:
        closes = panel.close[a:b + 1, j]
        high = np.lib.stride_tricks.sliding_window_view(closes, bars).max(axis=1)
        out[a + bars - 1:b + 1] = (1 - closes[bars - 1:] / high) * 100
    return out


def _gated(X: np.ndarray, G: np.ndarray | None) -> np.ndarray:
    return X if G is None else np.where(X > 0, X * G, X)


def priority(proc: Procedure, panel: Panel, t: int, j: int, side: float) -> float:
    """Market ``j``'s place in line for a free slot at boundary ``t``: lower goes first, ties in name order.

    strength: the trailing rank_days return, strongest first for a long and weakest first for a
    short; low_vol: the lowest trailing volatility; declared: the market's place in the
    procedure's markets. A market without rank_days of history goes last. The engine fills its
    free slots by the same number (``engine.Signal.rank``).
    """
    c = proc.construction
    if c['rank'] == 'declared':
        return float(proc.markets.index(panel.names[j]))
    bars = _bars(c['rank_days'], proc.interval)
    if t - bars < panel.first[j]:
        return math.inf
    closes = panel.close[t - bars:t + 1, j]
    if c['rank'] == 'strength':
        return -float(closes[-1] / closes[0] - 1) * float(np.sign(side))
    return float(np.std(np.diff(np.log(closes))))


def _queue(proc: Procedure, panel: Panel, t: int, js: np.ndarray, sides: np.ndarray) -> list[int]:
    """The positions in ``js`` in the order they take free slots at boundary ``t``: by ``priority``, then name order.
    Strength and volatility use ``priority``'s arithmetic over waiting markets together."""
    if len(js) < 2:
        return list(range(len(js)))
    c, names = proc.construction, js.tolist()
    if c['rank'] in ('strength', 'low_vol'):
        bars = _bars(c['rank_days'], proc.interval)
        if t < bars:
            keys = [math.inf] * len(names)
        elif c['rank'] == 'strength':
            gain = panel.close[t][js] / panel.close[t - bars][js] - 1
            strength = np.where(t - bars < panel.first[js], math.inf, -gain * np.sign(sides))
            if not np.isnan(strength).any():
                return np.lexsort((js, strength)).tolist()
            keys = strength.tolist()  # a missing return keeps the original pairwise comparison
        else:
            # A contiguous row per eligible market preserves priority's reduction order.
            ready = np.flatnonzero(t - bars >= panel.first[js])
            step = max(1, VOL_BLOCK // (bars + 1))
            vol = np.full(len(js), math.inf)
            for start in range(0, len(ready), step):
                take = ready[start:start + step]
                logs = np.array([np.log(panel.close[t - bars:t + 1, j]) for j in js[take]])
                vol[take] = np.std(np.diff(logs), axis=1)
            keys = vol.tolist()
    else:
        keys = [priority(proc, panel, t, j, side) for j, side in zip(names, sides)]
    return sorted(range(len(names)), key=lambda k: (keys[k], names[k]))


def _rolling(a: np.ndarray, bars: int, stat) -> np.ndarray:
    """``stat(runs, axis=-1)`` of each run of ``bars`` rows of ``a``, row ``i`` holding the run that ends there (NaN
    before the first)."""
    out = np.full(a.shape, np.nan)
    if len(a) >= bars:
        w = np.lib.stride_tricks.sliding_window_view(a, bars, axis=0)
        # A block of rows at a time: the whole view would hold rows x markets x bars floats (about 100 GB for a
        # month of 1h bars over 300 markets and six years).
        step = max(1, VOL_BLOCK // (w.shape[1] * bars))
        for s in range(0, len(w), step):
            out[bars - 1 + s:bars - 1 + s + step] = stat(w[s:s + step], axis=-1)
    return out


def _decay(n: int, halflife: float) -> np.ndarray:
    """Weights of ``n`` samples, oldest first, halving every ``halflife`` samples back from the newest, summing to 1."""
    w = 0.5 ** (np.arange(n - 1, -1, -1) / halflife)
    return w / w.sum()


def _std(x: np.ndarray, halflife: float | None) -> np.ndarray:
    """The population standard deviation of ``x`` along its last axis, exponentially weighted with ``halflife``
    samples (``_decay``) when one is given."""
    if halflife is None:
        return np.std(x, axis=-1)
    w = _decay(x.shape[-1], halflife)
    return np.sqrt((x - (x @ w)[..., None]) ** 2 @ w)


def _halflife(construction: dict, per_day: float) -> float | None:
    """The construction's volatility half-life in samples, ``per_day`` of them a day; None weighs them alike."""
    days = construction.get('halflife_days')
    return None if days is None else days * per_day


def _sleeve_allocation(days: list[list[float]], c: dict, target: float) -> tuple[np.ndarray, float]:
    """Capital weights and scale before the portfolio's gross cap. Each sleeve supplies daily log returns."""
    n = min(map(len, days))
    if n < c['min_days']:
        return np.full(len(days), 1 / len(days)), 1.0
    width, halflife, year = c['vol_days'], _halflife(c, 1), math.sqrt(YEAR_DAYS)
    # Contiguous rows reduce along the same axis. Weighted matrix products can round differently.
    if halflife is None and n >= width and 1 < len(days) <= VOL_BLOCK // width:
        vol = _std(np.array([d[-width:] for d in days]), None) * year
    else:
        vol = [_std(np.array(d[-width:]), halflife) * year for d in days]
    inv = 1 / np.maximum(vol, c.get('floor_vol_pct', 0) / 100)
    a, k = inv / inv.sum(), 1.0
    if target:
        span = min(n, c['risk_days'])  # the days every sleeve has
        mixed = np.array([d[-span:] for d in days]).T @ a
        k = target / max(float(_std(mixed, halflife)) * year, c.get('risk_floor_pct', 0) / 100)
    return a, k


def _inverse(vol: np.ndarray) -> np.ndarray:
    """1 / ``vol``, and 0 where there is none: a market whose closes did not move (zero) or without the history (NaN)
    takes no inverse-volatility weight. Dividing by a zero there is expected, so it is not warned of."""
    with np.errstate(divide='ignore'):
        return np.nan_to_num(1 / vol, posinf=0.0)


def _log_returns(panel: Panel) -> np.ndarray:
    with np.errstate(invalid='ignore', divide='ignore'):
        return np.diff(np.log(panel.close), axis=0)


def volatility(panel: Panel, bars: int, halflife: float | None = None, first: int = 0) -> np.ndarray:
    """Annualised standard deviation of each market's last ``bars`` log returns at every boundary (NaN before),
    exponentially weighted with ``halflife`` bars when one is given. A replay starting at ``first`` only needs
    that row and later. Keep the full lookback and reduce each window in the original order."""
    back = max(0, first - bars)
    r = _log_returns(panel)
    out = np.full(panel.close.shape, np.nan)
    out[back + 1:] = _rolling(r[back:], bars, lambda runs, axis: _std(runs, halflife))
    return out * math.sqrt(stores.bars_per_day(panel.interval) * YEAR_DAYS)


_SlotVol = np.ndarray | Callable[[int], np.ndarray]


def _slot_volatility(returns: np.ndarray, bars: int, halflife: float | None, year: float) -> Callable[[int], np.ndarray]:
    """Keep one block of recently sized rows. Use the same one-row reduction as _rolling, including every market."""
    width = returns.shape[1]

    @lru_cache(maxsize=max(1, VOL_BLOCK // width))
    def row(t: int) -> np.ndarray:
        if t < bars:
            return np.full(width, np.nan)
        run = returns[t - bars:t].T[None]
        return np.asarray(_std(run, halflife)[0], float) * year

    return row


def _window_volatility(proc: Procedure, panel: Panel, first: int, paths: dict) -> tuple[int, _SlotVol]:
    """Share sizing rows or a dense suffix across windows, cells and fees."""
    con = proc.construction
    per_day = stores.bars_per_day(proc.interval)
    bars, half = _bars(con['vol_days'], proc.interval), _halflife(con, per_day)
    # Skip unused closes only when _rolling already reduces one close at a time.
    if (con['kind'] == 'slot_vol_target' and con['rebalance'] != 'bar'
            and bars * len(panel.names) > VOL_BLOCK // 2):
        key = ('slot_volatility', bars, half)
        if key not in paths:
            if 'slot_returns' not in paths:
                paths['slot_returns'] = _log_returns(panel)
            paths[key] = 0, _slot_volatility(paths['slot_returns'], bars, half, math.sqrt(per_day * YEAR_DAYS))
        return paths[key]
    key = ('volatility', bars, half)
    if key in paths:
        start, vol = paths[key]
        if start <= first:
            return start, vol
        del paths[key]
        first = 0
    if first <= bars:  # The first complete window already covers everything.
        first = 0
    paths[key] = first, volatility(panel, bars, half, first)
    return paths[key]


def _book_vol(ret: np.ndarray, t: int, bars: int, w: np.ndarray, interval: str, halflife: float | None = None) -> float:
    """Annualised volatility weights ``w`` would have had over the ``bars`` returns ending at boundary ``t``,
    exponentially weighted with ``halflife`` bars when one is given."""
    x = ret[max(t - bars, 0):t] @ w
    if halflife is None and (n := len(x)):
        d = x - np.add.reduce(x) / n  # np.std's own steps, without its per-call overhead
        sd = math.sqrt(np.add.reduce(d * d) / n)
    else:
        sd = np.std(x) if not len(x) else _std(x, halflife)
    return float(sd) * math.sqrt(stores.bars_per_day(interval) * YEAR_DAYS)


def _charge(traded: np.ndarray, fees) -> float:
    """The fee on ``traded``, each member's change of weight: ``fees`` one number (``Panel.fees``) or one per member."""
    return fees * traded.sum() if np.ndim(fees) == 0 else float(traded @ fees)


def _partial_trade(target: np.ndarray, held: np.ndarray, fees, live: np.ndarray, limit: float,
                   equity: float, gross: float | np.ndarray = 1.0) -> tuple[np.ndarray, float, bool]:
    """Fill executable targets in dollars, keeping frozen balances fixed. Report when the gross cap binds."""
    available, old = target[live], held[live]
    cost = fees if np.ndim(fees) == 0 else fees[live]
    fixed = float(np.abs((held * gross)[~live]).sum())
    wanted = float(np.abs((target * gross)[live]).sum())

    def orders(capital: float) -> np.ndarray:
        room = max(0.0, capital * limit - fixed)
        return available * min(capital, room / wanted) if wanted else available

    capital = equity
    shortfall = _charge(np.abs(orders(equity) - old), cost)
    if shortfall:
        # Capital plus fees is linear between a cap transition and each order changing sign.
        # Solve from the top: an affordable resize need not be able to pay for a full close.
        cuts = [0.0]
        if limit > 0 and wanted:
            cuts.append(fixed / limit)
            if limit > wanted:
                cuts.append(fixed / (limit - wanted))
            for previous, weight in zip(old, available):
                if weight and (scale := previous / weight) > 0:
                    cuts.append(max(scale, (fixed + wanted * scale) / limit))
        high = equity
        for low in sorted((c for c in cuts if c < equity), reverse=True):
            left = equity - low - _charge(np.abs(orders(low) - old), cost)
            if left > 0 or (left == 0 and low > 0):
                capital = low + (high - low) * (left / (left + shortfall))
                break
            high, shortfall = low, -left
        else:
            raise StandardError('the available capital cannot cover closing fees')
    filled = np.where(live, 0.0, held)
    filled[live] = orders(capital)
    return filled, capital, 0 <= capital * limit - fixed <= capital * wanted


def _capped(proc: Procedure, target: np.ndarray) -> np.ndarray:
    """Target weights with no short below the procedure's cap; a long procedure's are returned as they are."""
    return np.maximum(target, -proc.short_rules['cap_pct'] / 100) if proc.short_rules else target


def _breadth_scale(share: float, floor_pct: float, full_pct: float) -> float:
    """None of the book at the floor share, all of it at the full share, linear between (a step where they meet)."""
    if np.isnan(share):
        return 0.0
    if full_pct > floor_pct:
        return float(np.clip((share * 100 - floor_pct) / (full_pct - floor_pct), 0.0, 1.0))
    return float(share * 100 >= full_pct)


def _own_paths(memo: dict, panel: Panel, interval: str) -> dict:
    """The rule paths a sleeve on ``interval`` bars shares: ``memo``'s, or that bar width's own."""
    return memo.setdefault('paths', {}) if interval == panel.interval else memo.setdefault(('paths', interval), {})


def from_row(panel: Panel, i: int) -> Panel:
    """``panel`` from row ``i``: views of the same arrays, each market's first, last and funded row moved with it."""
    if i == 0:
        return panel
    rows = {f: getattr(panel, f)[i:] for f in ('grid', 'close', 'funding', 'volume', 'taker', 'observed', 'funding_known', 'trading')
            if getattr(panel, f) is not None}
    part = replace(panel, **rows, first=np.maximum(panel.first - i, 0), last=np.maximum(panel.last - i, -1),
                   funded=np.maximum(panel.funded - i, 0))
    part.cut = panel, i
    return part


def universe(proc: Procedure, panel: Panel) -> np.ndarray:
    """Which of the store's markets the procedure may trade: the ones it names, or all of them, with ``classes``
    only those the store labels with one of its asset classes. ``store: hyperliquid`` keeps first-party perps of
    no extra cost class, also checking the dex prefix in legacy stores. Spot requires an explicitly scoped panel."""
    if (proc.store == record.HYPERLIQUID_SPOT) != (panel.venue == record.HYPERLIQUID_SPOT):
        raise StandardError('a spot procedure requires a spot panel, and a spot panel an explicit spot procedure')
    if proc.markets and (missing := sorted(set(proc.markets) - set(panel.names))):
        raise StandardError(f'the store holds none of {missing}, which the procedure names')
    allowed = np.isin(panel.names, proc.markets) if proc.markets else np.ones(len(panel.names), bool)
    if proc.classes:
        kept = np.array([c in proc.classes for c in panel.classes or ()], bool)
        if not kept.any():
            raise StandardError(f'the store labels no market {" or ".join(proc.classes)}')
        allowed &= kept
    if proc.store == record.HYPERLIQUID:
        first_party = np.array([not dex_of(m) for m in panel.names], bool)
        kept = first_party & (np.asarray(panel.extra_fee_bps, float) == 0)
        if not kept.any():
            raise StandardError(f'the store holds no market of the {proc.store} store')
        if proc.markets and (outside := sorted(set(proc.markets) - {m for m, k in zip(panel.names, kept) if k})):
            raise StandardError(f'{outside} are not markets of the {proc.store} store, which the procedure keeps to')
        allowed &= kept
    return allowed


def dex_of(market: str) -> str:
    """The perp dex a market trades on: "xyz" for "xyz:SP500", "" for the first-party dex."""
    return market.split(':', 1)[0] if ':' in market else ''
