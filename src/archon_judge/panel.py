"""Check a closed trial's market archive and read the dates of a supplied book."""
from __future__ import annotations

import hashlib
import json
import math
import struct
import time
import zipfile
import zlib
from bisect import bisect_left
from pathlib import Path

from . import book, record, windows

MASK = b'archon-panel-v5\0'


def _trial(timeline):
    rows = timeline['records']
    openings = [r for r in rows if r['kind'] == 'window-open']
    closes = [r for r in rows if r['kind'] == 'window-close']
    if len(openings) != 1 or len(closes) != 1 or any(r['kind'] == 'window-unscored' for r in rows):
        raise ValueError('supply the timeline of one closed, scored trial')
    opened, closed = openings[0], closes[0]
    if 'procedure' in timeline or 'line' in opened or 'line' in closed:
        for row in (opened, closed):
            line = row.get('line')
            if not isinstance(line, str) or record.sha256(line.encode()) != row['sha256']:
                raise ValueError('a record line differs from its fingerprint')
            saved = json.loads(line, object_pairs_hook=record.unique_fields)
            shown = {k: v for k, v in row.items() if k not in ('name', 'subject', 'sha256', 'line')}
            if not isinstance(saved, dict) or json.dumps({**saved, **shown}, sort_keys=True, separators=(',', ':')) != line:
                raise ValueError('a record line differs from the timeline')
            if row is opened:
                opened = saved
            elif saved.get('market_archive', True) is not True:
                raise ValueError('the trial did not release its market archive')
        # Withdrawal is a summary between the two original lines.
        links = (openings[0], closed)
        if 'procedure' in timeline and len(rows) != 2:
            notice = rows[1]
            if (len(rows) != 3 or notice['kind'] != 'demotion' or 'line' in notice or notice['window'] != opened['seq']
                    or type(notice['window']) is not int or type(notice['seq']) is not int
                    or notice['procedure_hash'] != opened['procedure_hash'] or not notice['reasons']
                    or notice['reasons'] != closed['reasons'] or not opened['seq'] < notice['seq'] < closed['seq']):
                raise ValueError('expected only the scored trial and its own withdrawal')
            links = rows
        record._links(links, timeline.get('chain_head_sha256'))
        if 'procedure' in timeline:
            procedure = timeline['procedure']
            record._check_definition(procedure, opened['procedure_hash'], 'trial')
            record._check_opening(opened, procedure, 'trial')
    paper = closed['paper']
    start, end = record._ms(opened['start_utc']), record._ms(opened['end_utc'])
    written = record._ms(closed['written_utc'])
    if not (closed.get('market_archive', True) is True
            and type(opened['seq']) is type(closed['window']) is type(closed['seq']) is int
            and opened['seq'] == closed['window']
            and opened['procedure_hash'] == closed['procedure_hash'] and 0 < opened['seq'] < closed['seq']
            and record._ms(opened['written_utc']) < start < end <= written <= time.time_ns() // 1_000_000
            and record._ms(paper['first_close_utc']) == start and record._ms(paper['last_close_utc']) == end
            and 'signals' not in paper and 'cohort' not in paper):
        raise ValueError('the trial and its close do not agree')
    return opened, closed, start, end, written


def _read(bundle, key, paper):
    data = bundle.read(key)
    if hashlib.sha256(data).hexdigest() != paper[key + '_sha256']:
        raise ValueError(f'{key} differs from the recorded close')
    return data


def _clock(data, at, header, version):
    """The mask and payouts follow the entire grid, which may extend past the scored span."""
    venue, interval, names = header
    width = len(names)
    split = data.rfind(MASK, at)
    if version is not None and (version == windows.NEW_REPLAY) != (split >= 0):
        raise ValueError('the market format differs from the original replay')
    rows, left = divmod((split if split >= 0 else len(data)) - at, 8 * (1 + 2 * width))
    if left or rows < 2:
        raise ValueError('incomplete market rows')
    times = struct.unpack_from(f'<{rows}q', data, at)
    if any(a >= b for a, b in zip(times, times[1:])):
        raise ValueError('market closes must be in time order')
    if split < 0:
        return times, {}, None
    bar = windows.width_ms(interval)
    if venue not in (record.HYPERLIQUID, record.HYPERLIQUID_ALL) or any(t % bar for t in times):
        raise ValueError('unsupported venue or market clock')
    mask = split + len(MASK)
    end = mask + rows * width
    tradable = data.count(b'\1', mask, end)
    if tradable + data.count(b'\0', mask, end) != rows * width:
        raise ValueError('expected one Boolean trading flag per close')
    # Each paid column occurs once, in market order. A later print can reopen it.
    tail = data[end:].decode('ascii')
    columns = {name: j for j, name in enumerate(names)}
    decoder = json.JSONDecoder()
    previous, offset, payouts = -1, 0, {}
    while offset < len(tail):
        event, stop = decoder.raw_decode(tail, offset)
        if not isinstance(event, list) or len(event) != 3 or json.dumps(event) != tail[offset:stop]:
            raise ValueError('invalid payout encoding')
        name, stamp, price = event
        column = columns.get(name, -1)
        if (column <= previous or type(stamp) is not int or not times[0] - bar < stamp <= times[-1]
                or type(price) not in (int, float) or not math.isfinite(price) or price <= 0):
            raise ValueError('invalid or unordered market payout')
        cell = bisect_left(times, stamp) * width + column
        if data[mask + cell] or struct.unpack_from('<d', data, at + 8 * (rows + cell))[0] != price:
            raise ValueError('a payout needs a non-trading close at its paid price')
        payouts[column] = stamp, price
        previous, offset = column, stop
    summary = {'market_format': 'archon-panel-v5', 'payouts': len(payouts),
               'trading_mask': {'rows': rows, 'columns': width, 'tradable': tradable}}
    return times, summary, (memoryview(data)[mask:end], payouts)


def _inputs(data, count):
    """Find the side charges in the field stream. Each header includes its own payload length."""
    prefix = b'archon-panel-inputs-v1\0'
    if not data.startswith(prefix):
        raise ValueError('unknown market inputs')
    at, fields, fixed = len(prefix), {}, True
    while at < len(data):
        stop = data.index(b'\0', at)
        name, encoding, *shape, size = json.loads(data[at:stop])
        at = stop + 1
        if type(size) is not int or not 0 <= size <= len(data) - at:
            raise ValueError('bad field size')
        if not isinstance(name, str) or name in fields:
            raise ValueError('repeated or invalid market input')
        fields[name] = encoding, shape, memoryview(data)[at:at + size]
        if name == 'extra_fee_bps':
            if encoding != 'f8le' or shape != [[count]] or size != count * 8:
                raise ValueError('expected one charge per market')
            fees = struct.unpack_from(f'<{count}d', data, at)
        elif name.startswith(('dated_fees', 'known_fees')) and data[at:at + size] != b'null':
            fixed = False
        at += size
    if 'extra_fee_bps' not in fields:
        raise ValueError('no trading charges in the market inputs')
    return fields, fees, fixed


def verify(timeline: dict, path: Path, targets: dict | None = None, *,
           procedure: bool = False, history: bool = False, selection: bool = False, screen: dict | None = None,
           expected: dict | None = None) -> dict:
    """Authenticate the two streams once for both the reader's book and the original trial."""
    try:
        opened, closed, start, end, written = _trial(timeline)
        paper = closed['paper']
        with zipfile.ZipFile(path) as bundle:
            if sorted(bundle.namelist()) != ['inputs', 'panel']:
                raise ValueError('expected just panel and inputs')
            data = _read(bundle, 'panel', paper)
            inputs = _read(bundle, 'inputs', paper)
        header, at = json.JSONDecoder().raw_decode(data.decode('latin-1'))
        venue, interval, names = header
        if 'procedure' in timeline and (venue != opened['venue'] or interval != timeline['procedure']['interval']):
            raise ValueError('the registered trial and its market archive disagree')
        if (not isinstance(names, list) or not names or len(set(names)) != len(names)
                or not all(isinstance(s, str) and s for s in names) or json.dumps(header).encode() != data[:at]):
            raise ValueError('invalid market order')
        width = len(names)
        version = windows.bound(opened) if 'line' in closed or 'replay_version' in opened else None
        times, evidence, execution = _clock(data, at, header, version)
        if evidence and version is not None and venue != opened['venue']:
            raise ValueError('the market venue differs from the original opening')
        if version == windows.NEW_REPLAY and 'line' in closed and 'procedure' not in timeline:
            # The rule 5 header gives the bar width even without the registered strategy.
            if 'start_ms' in opened or 'end_ms' in opened:
                record._check_opening(opened, None, 'trial')
            if (start, end) != windows.opening(record._ms(opened['written_utc']), windows.width_ms(interval)):
                raise ValueError('the window must start at the next close and run for the full term')
        count = len(times)
        first, last = times.index(start), times.index(end)
        if times[-1] > written or type(paper['bars']) is not int or last - first != paper['bars']:
            raise ValueError('the trial dates do not match the market clock')
        fields, fees, fixed = _inputs(inputs, width)
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, struct.error, IndexError, TypeError, OverflowError,
            KeyError, AttributeError) as exc:
        raise ValueError('expected a closed trial and its complete market archive') from exc
    result = {'window': closed['window'], 'venue': venue, 'interval': interval, 'markets': names,
              'first_close_utc': paper['first_close_utc'], 'last_close_utc': paper['last_close_utc'],
              'bars': last - first, 'record_lines': 2 if 'line' in closed else 0,
              'procedure_verified': 'procedure' in timeline, **evidence}
    history = history or screen is not None
    if (execution is not None and (targets is not None or expected is not None)
            and (not result['record_lines'] or closed.get('market_archive') is not True)):
        raise ValueError('replay 5 needs both original lines and confirmed funding coverage')
    if procedure or history or selection:
        if not result['record_lines'] or not result['procedure_verified']:
            raise ValueError('replay needs both original lines and the published strategy')
        if selection and 'selection' not in opened:
            raise ValueError('the opening has no reference to an earlier test')
        try:
            from . import market
        except ModuleNotFoundError as exc:
            if exc.name == 'numpy':
                raise ValueError('install the replay extra to run a strategy') from exc
            raise
        proc, prices, version, hashes = market.registered(
            opened, closed, timeline['procedure'], header, data, at, count, fields, execution)
        if procedure:
            result['replay'] = market.recompute(opened, paper, proc, prices, version, hashes)
        if history or selection:
            from . import fit
            if history:
                result['history'] = fit.history(proc, prices, version, first, screen=screen)
            if 'selection' in opened:
                result['selection'] = fit.selected(proc, prices, version, opened, screen,
                                                   daily_spx=timeline.get('daily_spx'))
    if expected is not None:
        if targets is not None or execution is None or interval != expected['interval']:
            raise ValueError('supply a rule 5 archive at the book interval')
        # The archive can cover more dates than its own paper. Match the whole outside trial.
        reported = expected['bars']
        first = bisect_left(times, reported[0]['ms'])
        last = first + len(reported) - 1
        if last >= count or any(times[i] != bar['ms'] for i, bar in enumerate(reported, first)):
            raise ValueError('the archive must include every close of the book')
        selected = expected['markets']
    elif targets is None:
        return result
    elif (not isinstance(targets, dict) or targets.keys() != {'markets', 'posts'}
          or not isinstance(targets['markets'], list) or not targets['markets']):
        raise ValueError('supply only markets and posts')
    else:
        selected = targets['markets']
    if not fixed:
        raise ValueError('replaying your book needs fixed charges')
    try:
        columns = [names.index(name) for name in selected]
    except ValueError:
        raise ValueError('the archive must include every market in the book') from None
    prices = at + 8 * count

    def row(index):
        return [struct.unpack_from('<d', data, prices + 8 * (width * index + j))[0] for j in columns]

    bars = [{'ms': times[i], 'close': row(i), **({'funding': row(count + i - 1)} if i > first else {})}
            for i in range(first, last + 1)]
    if execution is not None:
        flags, payouts = execution
        exits = {}
        for i, bar in enumerate(bars, first):
            bar['tradable'] = [bool(flags[i * width + j]) for j in columns]
        for k, j in enumerate(columns):
            if j in payouts:
                stamp, price = payouts[j]
                paid = bisect_left(times, stamp)
                if paid <= last:
                    # A payout before the book opens can leave the market in cash at its first close.
                    exits[k] = stamp, flags[j:(last + 1) * width:width]
                if first < paid <= last:
                    bars[paid - first].setdefault('payout', [0.0] * len(columns))[k] = price
    charges = [fees[j] for j in columns]
    if expected is not None:
        if charges != expected['extra_fee_bps']:
            raise ValueError('the market archive and book fees disagree')
        for bar, other in zip(bars, reported, strict=True):
            if bar != other:
                field = next((k for k in ('close', 'funding', 'tradable', 'payout') if bar.get(k) != other.get(k)), 'row')
                raise ValueError(f'the market archive and book report disagree on {field} at {bar["ms"]}')
        if expected.get('funding') is not None:
            compare_funding(selected, bars, expected['funding'], times[:last + 1], exits)
    else:
        result['book'] = book.replay({**targets, 'extra_fee_bps': charges, 'bars': bars},
                                     require_valued=execution is not None)
    return result


def compare_funding(names, bars, funding, times=None, exits=None):
    """Check each payment clock and interval sum, including markets the book never held."""
    try:
        import numpy as np
    except ModuleNotFoundError as exc:
        raise record.RecordError('install the replay extra to compare funding') from exc
    from ._funding import SETTLEMENT_DTYPE, _payments

    if not isinstance(funding, dict) or funding.keys() != set(names):
        raise record.RecordError('supply funding for exactly the named markets')
    if times is None:
        if any(any(bar.get('payout', ())) for bar in bars):
            raise record.RecordError('supply --panel for the exact payout time')
        times, exits = [bar['ms'] for bar in bars], {}
    grid = np.asarray(times)
    for k, name in enumerate(names):
        rows = funding[name]
        message = f'expected funding pairs of UTC milliseconds and rate for {name}'
        if not isinstance(rows, list):
            raise record.RecordError(message)
        for row in rows:
            if not isinstance(row, list) or len(row) != 2 or type(row[0]) is not int or not 0 <= row[0] < 2**53:
                raise record.RecordError(message)
            record._check_number(row[1], message, 'rate')
        events = np.fromiter(map(tuple, rows), dtype=SETTLEMENT_DTYPE)
        payout, trading = exits.get(k, (None, None))
        try:
            rates = _payments(name, events, grid, trading, len(grid) - len(bars), payout)
        except ValueError as exc:
            raise record.RecordError(str(exc)) from None
        for bar, rate in zip(bars[1:], rates, strict=True):
            if bar['funding'][k] != float(rate):
                raise record.RecordError(f'funding differs for {name} at {bar["ms"]}')


def compare_hold(names, interval, bars, fees, replay):
    """Compare verified book curves with buying the tradable opening markets once."""
    try:
        import numpy as np
    except ModuleNotFoundError as exc:
        raise record.RecordError('install the replay extra to compare with holding') from exc
    from . import market, score

    grid = np.asarray(replay['ms'])
    prices = np.array([bar['close'] for bar in bars], dtype=float)
    flags = np.array([bar['tradable'] for bar in bars])
    funding = np.zeros_like(prices)
    funding[:-1] = [bar['funding'] for bar in bars[1:]]  # the report stamps each payment at the end
    events = {}
    for i, bar in enumerate(bars):
        for j, price in enumerate(bar.get('payout', ())):
            if price:
                events.setdefault(j, (bar['ms'], price))  # proceeds stay in cash after the first payout
                if not flags[i, j]:
                    prices[i, j] = price
    first, last = np.zeros(len(names), int), len(grid) - 1
    panel = market.Panel(names, grid, prices, funding, first, np.full(len(names), last), first, interval,
                         record.HYPERLIQUID_ALL, np.asarray(fees), trading=flags, observed=flags, events=events)
    owned = np.flatnonzero(flags[0])
    if len(panel.unpriced(0, last, owned)):
        raise record.RecordError('the hold has no executable price at the final close')
    result = {'levels': {}}
    for row in replay['curves']:
        fee, curve = row['fee_bps'], np.asarray(row['equity'])
        with np.errstate(over='ignore', invalid='ignore'):
            hold = score.passive_hold(panel, 0, last, owned, fee / 10_000, 0)
        if not np.isfinite(hold).all():
            raise record.RecordError('the hold exceeds the range of the calculation')
        result['levels'][str(fee)] = dict(
            fee_bps=fee, return_pct=score.return_pct(curve), drawdown_pct=score.drawdown_pct(curve),
            hold_return_pct=score.return_pct(hold), hold_drawdown_pct=score.drawdown_pct(hold))
        if fee == score.FEE_BPS:
            daily, days = score.daily_log(grid, curve)
            excess = daily - score.daily_log(grid, hold)[0]
            result.update(daily_book=score._series(days, daily), daily_excess=score._series(days, excess))
    return result
