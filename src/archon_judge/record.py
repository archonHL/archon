"""The record: a hash chain of what was registered, counted, judged and forward-tested.

The record is one file, one JSON object per line. Each line names its number (``seq``) and ``prev_sha256``, the
sha256 of the line before it without its line break, so an edit, a deletion, a swap or an inserted line breaks the
chain. The first line is the genesis. Nothing follows the newest line, so only a copy that still holds it can show
that it was removed. The kinds of line:

- ``genesis``: how many strategies were tried before the record opened, per store (``prior_groups``).
- ``register``: a strategy's hash, written before anything runs it. A hash registers once.
- ``spend``: one counted try of a registered strategy on a store, written before it runs, so a run that
  crashes still counts.
- ``verdict``: R1, the S2 p-value, the count and bar it was judged at, and the sha256 of the whole verdict,
  whose daily returns are kept beside the record.
- ``window-open``, ``window-close``, ``window-unscored``, ``demotion``: forward windows (``archon_judge.windows``).
- ``submission``: a sealed outside entry counted only on its own track.
- ``submission-open``, ``submission-close``, ``submission-unscored``: outside windows linked to that receipt.
- ``flagship``: which strategy hosted accounts trade.

``rows`` checks the chain, and ``check`` holds every verdict and window to the rules.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Mapping, Sequence

from archon_judge import book, standard, windows

KINDS = ('genesis', 'register', 'spend', 'verdict', 'window-open', 'window-close', 'window-unscored', 'demotion', 'flagship', 'submission', 'submission-open', 'submission-close', 'submission-unscored')
HYPERLIQUID = 'hyperliquid'
HYPERLIQUID_ALL = 'hyperliquid-all'
HYPERLIQUID_SPOT = 'hyperliquid-spot'
SHARED_STORES = (HYPERLIQUID, HYPERLIQUID_ALL, HYPERLIQUID_SPOT)
SERIES = ('daily_excess', 'daily_book', 'daily_btc', 'daily_spx')


class RecordError(ValueError):
    """The record is not exactly as it was written, or a line breaks the standard."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def unique_fields(pairs):
    found = {}
    for key, value in pairs:
        if key in found:
            raise ValueError('duplicate object key')
        found[key] = value
    return found


def verify_reveal(commitment: str, salt: bytes, body: bytes) -> None:
    """Check SHA256(salt || canonical JSON object), without asserting who committed it or when it was revealed.

    The salt is nonempty raw bytes. The body is UTF-8 JSON with unique object keys and finite numbers;
    canonical bytes use sorted keys, compact separators and ASCII escapes, as the record does.
    """
    if (not isinstance(commitment, str) or len(commitment) != 64
            or any(c not in '0123456789abcdefABCDEF' for c in commitment)):
        raise RecordError('the commitment must be exactly 64 hexadecimal characters')
    if not isinstance(salt, bytes) or not salt:
        raise RecordError('the salt must be nonempty raw bytes')
    if not isinstance(body, bytes):
        raise RecordError('the revealed body must be UTF-8 JSON bytes')

    def finite(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError('non-finite number')
        return number

    try:
        doc = json.loads(body.decode('utf-8'), object_pairs_hook=unique_fields, parse_float=finite, parse_constant=finite)
        canonical = json.dumps(doc, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode()
    except (UnicodeError, ValueError, RecursionError):
        raise RecordError('the revealed body must be UTF-8 JSON with unique keys and finite numbers') from None
    if not isinstance(doc, dict):
        raise RecordError('the revealed body must be a JSON object')
    digest = hashlib.sha256(salt)
    digest.update(canonical)
    if not hmac.compare_digest(digest.digest(), bytes.fromhex(commitment)):
        raise RecordError('the supplied salt and body do not match the commitment')


def _check_trials(found) -> dict:
    return submission_windows(found, windows.FORWARD_DAYS, windows.INPUT_GRACE_DAYS, windows.width_ms)


def _receipt_line(item: dict, kind: str) -> dict:
    line = item['line']
    if not isinstance(line, str) or sha256(line.encode()) != item['sha256']:
        raise RecordError(f'{kind} differs from its fingerprint')
    row = json.loads(line, object_pairs_hook=unique_fields)
    if (not isinstance(row, dict) or row.get('kind') != kind
            or json.dumps(row, sort_keys=True, separators=(',', ':'), allow_nan=False) != line
            or type(row['seq']) is not int or row['seq'] < 2
            or not re.fullmatch('[0-9a-f]{64}', row['prev_sha256'])):
        raise RecordError(f'expected the original {kind} line')
    shown = {k: v for k, v in row.items() if k not in ('salt', 'body')}
    shown.update(subject=None, procedure_hash=None, name=None, sha256=item['sha256'], line=line)
    # JSON distinguishes true, 1 and 1.0 even where Python equality does not.
    if fingerprint(item) != fingerprint(shown):
        raise RecordError(f'{kind} differs from its summary')
    return row


def _replay_receipt(opened, closed, report, posts, *, hold=False, snapshot=None, funding=None, post_reply=None):
    """Check the published inputs and the two cost curves, without trusting the report for the clock or fees."""
    if closed['store'] != 'public-book' or not isinstance(posts, bytes) or not isinstance(report, bytes):
        raise RecordError('supply both the report and the post log for a completed public book')
    if sha256(posts) != closed['posts_sha256'] or sha256(report) != closed['report_sha256']:
        raise RecordError('the report or post log differs from its published fingerprint')
    log = json.loads(posts.decode('utf-8'), object_pairs_hook=unique_fields)
    result = json.loads(report.decode('utf-8'), object_pairs_hook=unique_fields)
    if (not isinstance(log, dict) or set(log) != {'opening', 'commitment', 'markets', 'posts'}
            or type(log['opening']) is not int or log['opening'] != opened['seq']
            or log['commitment'] != opened['commitment'] or not isinstance(result, dict)
            or set(result) != {'posts_sha256', 'bars', 'curves'} or result['posts_sha256'] != closed['posts_sha256']):
        raise RecordError('the post log and report must identify the same trial')
    names, bars = log['markets'], result['bars']
    if (not isinstance(names, list) or names != closed['body'].get('markets', names)
            or any(not re.fullmatch(r'(?:[a-z0-9]{1,10}:)?[a-zA-Z0-9_.-]{1,20}', name) for name in names)):
        raise RecordError('expected the ordered market names for this book')
    width = windows.width_ms(closed['body']['interval'])
    issued, start, end = (int(_ms(opened[k])) for k in ('written_utc', 'start_utc', 'end_utc'))
    if (not isinstance(bars, list) or len(bars) != (end - start) // width + 1
            or any(bar['ms'] != start + i * width for i, bar in enumerate(bars))
            or any(not issued <= post['ms'] < end for post in log['posts'])):
        raise RecordError('the closes or posts do not fit the recorded trial')
    if 'markets' in closed['body'] and any('tradable' not in bar for bar in bars):
        raise RecordError('a named book needs trading flags at every close')
    fees = [windows.HIP3_EXTRA_FEE_BPS if ':' in name else 0 for name in names]
    replay = book.replay(dict(markets=names, extra_fee_bps=fees, bars=bars, posts=log['posts']), require_valued=True)
    if fingerprint(result['curves']) != fingerprint(replay['curves']):
        raise RecordError('the reported equity differs from the book replay')
    evidence = dict(verified_closes=len(bars), verified_posts=len(log['posts']))
    if post_reply is not None:
        if (not isinstance(post_reply, dict) or post_reply.keys() != {'ms', 'posts_sha256'}
                or type(post_reply['ms']) is not int):
            raise RecordError('expected a post reply with its time and log fingerprint')
        n = next((i for i, post in enumerate(log['posts'], 1) if post['ms'] == post_reply['ms']), 0)
        if not n or fingerprint(dict(log, posts=log['posts'][:n])) != post_reply['posts_sha256']:
            raise RecordError('the post reply differs from the log at that time')
        evidence['matched_posts'] = n
    if hold or snapshot is not None or funding is not None:
        if 'markets' not in closed['body']:
            raise RecordError('the comparison needs markets named in the entry')
        from . import panel

        interval = closed['body']['interval']
        if snapshot is not None:
            expected = dict(markets=names, interval=interval, bars=bars, extra_fee_bps=fees, funding=funding)
            try:
                evidence['market_window'] = panel.verify(*snapshot, expected=expected)['window']
            except ValueError as exc:
                raise RecordError(f'market comparison failed: {exc}') from None
        if funding is not None:
            if snapshot is None:
                panel.compare_funding(names, bars, funding)
            evidence['funding_intervals'] = len(names) * (len(bars) - 1)
        if hold:
            evidence.update(panel.compare_hold(names, interval, bars, fees, replay))
    return evidence


def _links(items, head):
    """Check every link exposed by these lines of one record, including a visible head."""
    if head is not None and not re.fullmatch('[0-9a-f]{64}', head):
        raise RecordError('invalid timeline head')
    # A missing predecessor has a known fingerprint, even though we cannot check its contents.
    known = {item['seq']: item['sha256'] for item in items}
    if len(known) != len(items):
        raise RecordError('two lines claim the same place in the record')
    links = 0
    for item in items:
        previous = item['seq'] - 1
        links += previous in known
        predecessor = item['prev_sha256']
        if not re.fullmatch('[0-9a-f]{64}', predecessor) or known.setdefault(previous, predecessor) != predecessor:
            raise RecordError('two consecutive lines do not link')
    if len(set(known.values())) != len(known) or head in known.values() and head != known[max(known)]:
        raise RecordError('the fingerprints contradict the line numbers or head')
    return links


def verify_receipt(timeline: dict, *, history: bytes | None = None,
                   report: bytes | None = None, posts: bytes | None = None, hold: bool = False,
                   snapshot: tuple[dict, Path] | None = None, funding: dict | None = None,
                   post_reply: dict | None = None) -> dict:
    """Check the three published lines of one completed outside trial, including any direct links."""
    try:
        if (not isinstance(timeline, dict)
                or set(timeline) != {'records', 'total', 'page', 'pages', 'per', 'chain_head_sha256', 'note'}
                or any(type(timeline[k]) is not int for k in ('total', 'page', 'pages', 'per'))
                or (timeline['total'], timeline['page'], timeline['pages']) != (3, 1, 1)
                or not 3 <= timeline['per'] <= 100 or not isinstance(timeline['note'], str)
                or not re.fullmatch('[0-9a-f]{64}', timeline['chain_head_sha256'])
                or not isinstance(timeline['records'], list) or len(timeline['records']) != 3):
            raise RecordError('supply the complete timeline for one closed outside trial')
        kinds = ('submission', 'submission-open', 'submission-close')
        items = timeline['records'][::-1]
        rows = [_receipt_line(item, kind) for item, kind in zip(items, kinds)]
        receipt, opened, closed = rows
        if not receipt['seq'] < opened['seq'] < closed['seq']:
            raise RecordError('the outside trial is out of order')
        head = timeline['chain_head_sha256']
        links = _links(items, head)
        submission_counts(rows)
        if _submission_time(closed['written_utc']) > datetime.now(timezone.utc):
            raise RecordError('the recorded close is still in the future')
        market_head = None
        if report is None and posts is None and not hold and snapshot is None and funding is None and post_reply is None:
            evidence, pending = {}, ['wallet_signature', 'report', 'posts']
        else:
            evidence = _replay_receipt(opened, closed, report, posts, hold=hold, snapshot=snapshot,
                                       funding=funding, post_reply=post_reply)
            if snapshot is not None:
                # The panel reader checked the market pair. A common head can expose more links.
                market = [row for row in snapshot[0]['records'] if row['kind'] in ('window-open', 'window-close')]
                market_head = snapshot[0].get('chain_head_sha256')
                if market_head == head:
                    _links(items + market, head)
            pending = ['wallet_signature', 'post_signatures', 'arrival_times', 'market_data']
    except RecordError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError, RecursionError):
        raise RecordError('invalid outside trial timeline') from None
    if history is None:
        pending[:0] = ['full_chain', 'chain_head']
    else:
        chain, tip = read_chain(history)

        # A saved timeline can predate the reader's copy. Check only the count through its published head.
        def check_rows(entries, stamp, *, independent=False):
            end = len(chain) if stamp == tip else next((r['seq'] - 1 for r in chain if r.get('prev_sha256') == stamp), 0)
            if independent and not end:
                return  # A separate archive can name a different record.
            for item in entries:
                n = item['seq']
                if n > end:
                    raise RecordError('the supplied record does not reach this trial and its published head')
                if (chain[n]['prev_sha256'] if n < len(chain) else tip) != item['sha256']:
                    raise RecordError(f'line {n} differs from the supplied record')
            return end

        through = check_rows(items, head)
        if market_head:
            check_rows(market, market_head, independent=True)
        attempts = submission_counts(chain[:through])[receipt['store']]
        evidence.update(through_line=through, track_attempts=sum(attempts.values()),
                        alias_attempts=attempts[receipt['submitter']])
    return {'opening': opened['seq'], 'store': receipt['store'], 'submitter': receipt['submitter'],
            'commitment': receipt['commitment'], 'start_utc': opened['start_utc'], 'end_utc': opened['end_utc'],
            'record_lines': len(rows), 'adjacent_links': links, 'reveal_verified': True,
            **{k: closed[k] for k in ('report_sha256', 'posts_sha256') if k in closed},
            **evidence, 'unverified': pending}


def rows(data: bytes) -> list[dict]:
    """Every line of a record, in order, or RecordError naming the first line that breaks the chain."""
    return read_chain(data)[0]


def read_chain(data: bytes) -> tuple[list[dict], str | None]:
    """Verify every link and keep the head computed from the original bytes."""
    *lines, rest = data.split(b'\n')
    out, previous = [], None
    for seq, text in enumerate(lines, start=1):
        try:
            row = json.loads(text, object_pairs_hook=unique_fields)
        except ValueError:
            raise RecordError(f'line {seq} is not a record') from None
        check_link(row, seq, previous)
        previous = sha256(text)
        out.append(row)
    if rest:
        raise RecordError(f'line {len(out) + 1} is not a whole record')
    submission_counts(out)
    return out, previous


def append(path: Path, kind: str, body: Mapping, *, written_utc: str) -> dict:
    """Write one line after the chain verifies, as canonical JSON."""
    path = Path(path)
    data = path.read_bytes() if path.exists() else b''
    found, previous = read_chain(data)
    clash = set(body) & {'seq', 'kind', 'prev_sha256', 'written_utc'}
    if clash:
        raise RecordError(f'a record body cannot set {", ".join(sorted(clash))}')
    line = json.dumps({'seq': len(found) + 1, 'kind': kind, 'prev_sha256': previous, 'written_utc': written_utc,
                       **body}, sort_keys=True, separators=(',', ':')).encode()
    rows(data + line + b'\n')
    path.write_bytes(data + line + b'\n')
    return json.loads(line)


def _ms(utc: str) -> Fraction:
    """An offset-aware date as exact milliseconds, retaining fractional seconds in the clock and offset."""
    if not isinstance(utc, str):
        raise RecordError('a timestamp needs a date, time and explicit UTC or numeric offset')
    text = utc[:-1] + '+00:00' if utc.endswith(('Z', 'z')) else utc
    try:
        date = re.match(r'(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{8}|[0-9]{4}-?W[0-9]{2}(?:-?[1-7])?)', text)
        if date is None:
            raise ValueError('invalid date')
        time_at = date.end() + 1  # A dot can separate the date and time; it is not a fraction.
        # Python 3.10 accepts only certain fraction lengths. Parse whole seconds with datetime.
        part = r'([0-9]{2}(?::?[0-9]{2}){0,2})(?:[.,]([0-9]+))?'
        parts = re.fullmatch(part + '([+-])' + part, text[time_at:])
        if parts is None:
            raise ValueError('invalid clock or offset')
        clock, clock_fraction, sign, offset, offset_fraction = parts.groups()
        digits = offset.replace(':', '')
        if (clock_fraction and len(clock.replace(':', '')) != 6) or (offset_fraction and len(digits) != 6):
            raise ValueError('only seconds can have a fraction')
        if int(digits[:2]) >= 24 or any(int(digits[i:i + 2]) >= 60 for i in range(2, len(digits), 2)):
            raise ValueError('invalid offset')
        whole = datetime.fromisoformat(text[:time_at] + clock + sign + offset)
        delta = whole.replace(tzinfo=None) - datetime(1970, 1, 1) - whole.utcoffset()
        result = Fraction((delta.days * 86_400 + delta.seconds) * 1000)
        if clock_fraction:
            result += Fraction(Decimal('0.' + clock_fraction)) * 1000
        if offset_fraction:
            result += (-1 if sign == '+' else 1) * Fraction(Decimal('0.' + offset_fraction)) * 1000
        return result
    except (ValueError, OverflowError) as exc:
        raise RecordError('the timestamp has an invalid date, time or offset') from exc


def _check_time(utc, moment: int, at: str, field: str) -> None:
    try:
        if _ms(utc) == moment:
            return
    except (AttributeError, TypeError, ValueError, OverflowError):
        pass
    raise RecordError(f'{at}: the {field} does not match its recorded window boundary')


def _check_number(value, at: str, field: str) -> None:
    try:
        if type(value) in (int, float) and math.isfinite(value):
            return
    except OverflowError:
        pass
    raise RecordError(f'{at}: {field} must be a finite number')


def _stress_drawdown(verdict: Mapping):
    try:
        return verdict['levels'][str(standard.STRESS_FEE_BPS)]['drawdown_pct']
    except (KeyError, TypeError):
        return None


def _procedure_hash(procedure: Mapping) -> str:
    defaults = {'markets': [], 'gates': [], 'liquid': {}, 'lag': 0, 'shorts': {}, 'sleeves': [],
                'classes': [], 'store': '', 'tranches': 0, 'costs': 0, 'replay': 0}

    def empty(key, value):
        return (type(value) is type(defaults[key]) and value == defaults[key]
                or key == 'lag' and type(value) is float and value == 0)

    def rendered(doc, *, nested=False):
        if not isinstance(doc, Mapping):
            raise ValueError('a procedure definition must be an object')
        optional = windows.EXTRAS if nested else ('markets', 'gates', *windows.EXTRAS)
        out = {k: v for k, v in doc.items() if k not in optional or not empty(k, v)}
        if nested:
            # Procedure.to_json emits these lists in each sleeve, even when the input omitted them.
            out.setdefault('markets', [])
            out.setdefault('gates', [])
        if 'sleeves' in out:
            if not isinstance(out['sleeves'], list):
                raise ValueError('sleeves must be a list')
            out['sleeves'] = [{**s, 'procedure': rendered(s['procedure'], nested=True)} for s in out['sleeves']]
        return out
    return sha256(json.dumps(rendered(procedure), sort_keys=True, separators=(',', ':')).encode())


def _check_definition(procedure, digest: str, at: str) -> None:
    try:
        if _procedure_hash(procedure) == digest:
            return
    except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
        pass
    raise RecordError(f'{at}: the supplied procedure definition does not match its hash')


def _check_opening(r: Mapping, procedure: Mapping | None, at: str) -> None:
    """Validate the opening on its own, with the registered definition when available."""
    try:
        windows.bound(r, procedure)
    except ValueError as exc:
        raise RecordError(f'{at}: {exc}') from exc
    if any(type(r.get(edge)) is not int for edge in ('start_ms', 'end_ms')):
        raise RecordError(f'{at}: window boundaries must be integer milliseconds')
    if r['end_ms'] - r['start_ms'] != windows.FORWARD_DAYS * windows.DAY_MS:
        raise RecordError(f'{at}: a window not {windows.FORWARD_DAYS} days long')
    if _ms(r['written_utc']) >= r['start_ms']:
        raise RecordError(f'{at}: a window written after its first bar')
    if 'selection' in r:
        try:
            if not valid_selection(r['selection'], r):
                raise ValueError
        except (KeyError, AttributeError, ValueError, TypeError, OverflowError) as exc:
            raise RecordError(f'{at}: invalid selection evidence') from exc
    if procedure is not None:
        try:
            windows.check_cell(procedure, r['cell'])
        except (KeyError, ValueError, TypeError, AttributeError, RecursionError) as exc:
            raise RecordError(f'{at}: cannot identify the registered window cell: {exc}') from exc
        try:
            bar = windows.width_ms(procedure['interval'])
        except (KeyError, TypeError) as exc:
            raise RecordError(f'{at}: the window has no supported registered interval') from exc
        if (r['start_ms'], r['end_ms']) != windows.opening(_ms(r['written_utc']), bar):
            raise RecordError(f'{at}: the window must start at its registered interval\'s next close')
    for edge in ('start', 'end'):
        if edge + '_utc' in r:
            _check_time(r[edge + '_utc'], r[edge + '_ms'], at, 'window ' + edge + '_utc')


def _verdict(r: Mapping, n: int, bodies: Path | None) -> Mapping:
    """Verify the verdict, returning its whole body when one is supplied."""
    s2, at = r['s2'], f'record {r["seq"]}'
    verdict = r['verdict']
    if verdict['s2']['psr_p'] != s2['psr_p']:
        raise RecordError(f'{at}: the verdict p-value does not match its S2 claim')
    for name in ('procedure_hash', 'r1'):
        if name in verdict and verdict[name] != r[name]:
            raise RecordError(f'{at}: the verdict {name} differs from its record')
    if 'procedure' in verdict:
        _check_definition(verdict['procedure'], r['procedure_hash'], at)
    if isinstance(verdict.get('store'), Mapping) and 'venue' in verdict['store'] and verdict['store']['venue'] != r['store']:
        raise RecordError(f'{at}: the verdict venue differs from its recorded store')
    if s2['neff'] != n or not math.isclose(s2['cut'], standard.sidak(n), rel_tol=1e-9):
        raise RecordError(f'{at}: judged at Neff {s2["neff"]}, cut {s2["cut"]}; the store had tried {n} procedures')
    if s2['passes'] != (s2['psr_p'] < s2['cut']):
        raise RecordError(f'{at}: S2 says {s2["passes"]} for p {s2["psr_p"]} against the cut {s2["cut"]}')
    try:
        r1 = r1_of(verdict)
    except (KeyError, TypeError):
        _check_number(_stress_drawdown(verdict), at, 'verdict stress drawdown_pct')
        raise RecordError(f'{at}: its verdict cannot supply the R1 comparison') from None
    if r['r1'] != r1:
        raise RecordError(f'{at}: R1 says {r["r1"]}, and its figures at both costs say otherwise')
    if bodies is None:
        return verdict
    try:
        whole = (bodies / f'{r["verdict_sha256"]}.json').read_bytes()
    except FileNotFoundError:
        raise RecordError(f'{at}: its whole verdict is missing') from None
    try:
        doc = json.loads(whole, object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        raise RecordError(f'{at}: its whole verdict must be JSON with unique keys') from None
    if not isinstance(doc, dict):
        raise RecordError(f'{at}: its whole verdict must be an object')
    if sha256(whole) != r['verdict_sha256'] or {k: v for k, v in doc.items() if k not in SERIES} != r['verdict']:
        raise RecordError(f'{at}: its whole verdict is not the one it recorded')
    if 'daily_sha256' in r or 'index_sha256' in r:
        try:
            if any(r[k] != v for k, v in daily_digests(doc).items()):
                raise ValueError
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise RecordError(f'{at}: the dated returns differ from their fingerprint') from exc
    if 'procedure' in doc:
        _check_definition(doc['procedure'], r['procedure_hash'], at)
    if not math.isclose(s2_p(doc), s2['psr_p'], rel_tol=1e-9, abs_tol=1e-12):
        raise RecordError(f'{at}: its daily series do not give the S2 p-value it recorded')
    if doc.get('standard_version', 1) >= 2 and doc['benchmarks'] is not None:
        days = sorted(doc['daily_book'], key=int)
        again = standard.mix([doc['daily_btc'][d] for d in days], [doc['daily_spx'][d] for d in days])
        if not all(math.isclose(again[k], doc['benchmarks']['mix'][k], rel_tol=1e-9, abs_tol=1e-9) for k in again):
            raise RecordError(f'{at}: its daily series do not give the mix it was judged against')
    return doc


def r1_of(verdict: Mapping) -> bool:
    """R1 from a verdict's line, as the standard it was judged under (``standard_version``) reads it: from 2 on,
    against the mix it records (none recorded fails it); before 2026-11-21, against holding."""
    if verdict.get('standard_version', 1) < 2:
        return standard.r1_hold(verdict['levels'])
    return verdict['benchmarks'] is not None and standard.r1(verdict['levels'], verdict['benchmarks']['mix'])


def s2_p(doc: Mapping) -> float:
    """S2's p-value from a whole verdict's series, as the standard it was judged under (``standard_version``) tests
    them: from 2 on, the alpha of its daily book over cash, Bitcoin and the S&P 500 (none without both on each of its
    days); before, from 2026-11-04 to 2026-11-21, the probabilistic Sharpe of its daily excess over holding."""
    if doc.get('standard_version', 1) < 2:
        return standard.psr_p(list(doc['daily_excess'].values()))
    days = sorted(doc['daily_book'], key=int)
    if any(sorted(doc[k], key=int) != days for k in ('daily_btc', 'daily_spx')):
        return 1.0
    factors = [[doc[key][d] for d in days] for key in ('daily_btc', 'daily_spx')]
    test = standard._alpha_test(factors, len(days), version_2=doc['standard_version'] == 2)
    return test([doc['daily_book'][d] for d in days])


def _neff(store: str, prior: Mapping, tried: Mapping) -> int:
    group = SHARED_STORES if store in SHARED_STORES else (store,)
    return sum(prior.get(s, 0) + tried.get(s, 0) for s in group)


def check(found: Sequence[Mapping], bodies: Path | None = None) -> dict:
    """Hold every verdict and forward window in ``found`` to the standard, or RecordError naming the first that breaks it.

    A procedure is counted only once registered, and judged only once counted. A verdict's Neff is
    every procedure tried on its store before it (the genesis' ``prior_groups`` plus every count),
    shared across Hyperliquid perpetual and spot research,
    its cut is the Sidak cut there, and its R1 and S2 follow from its own figures. With ``bodies``,
    the directory of whole verdicts, each verdict's daily excess is read again and its S2 p-value
    recomputed. A window opens before its first bar, runs ``windows.FORWARD_DAYS``, closes only
    after it ends, and withdraws its strategy exactly when ``windows.withdraws`` says so. Returns
    the counts it checked and each store's Neff now.
    """
    registered, counted, tried, latest, opened, withdrawn = {}, set(), {}, {}, {}, set()
    submissions = submission_counts(found)
    tried.update({store: sum(counts.values()) for store, counts in submissions.items()})
    closed_at, checked_risk = {}, {}
    flagship, lined = None, False
    prior = found[0].get('prior_groups') if found else {}
    if not isinstance(prior, dict) or any(type(n) is not int or n < 0 for n in prior.values()):
        raise RecordError('record 1: prior_groups must be an object of nonnegative integer counts')
    closed = unscored = verdicts = 0
    for r in found[1:]:
        kind, at = r['kind'], f'record {r["seq"]}'
        if kind == 'register':
            if r['procedure_hash'] in registered:
                raise RecordError(f'{at}: the procedure is already registered')
            if 'procedure' in r:
                _check_definition(r['procedure'], r['procedure_hash'], at)
            registered[r['procedure_hash']] = r.get('procedure')
        elif kind == 'flagship':
            target = r.get('procedure_hash')
            if not isinstance(target, str) or target not in registered:
                raise RecordError(f'{at}: the flagship procedure is not registered')
            if target == flagship:
                raise RecordError(f'{at}: the procedure is already the flagship')
            if r.get('replaces') != flagship:
                raise RecordError(f'{at}: the flagship does not replace the current procedure')
            flagship = target
        elif kind == 'spend':
            key = (r['store'], r['procedure_hash'])
            if r['procedure_hash'] not in registered or key in counted:
                raise RecordError(f'{at}: a count of a procedure not registered, or counted there already')
            counted.add(key)
            tried[r['store']] = tried.get(r['store'], 0) + 1
        elif kind == 'verdict':
            key = (r['store'], r['procedure_hash'])
            if key not in counted:
                raise RecordError(f'{at}: a verdict on a procedure not counted on its store before it ran')
            checked_risk[r['seq']] = _stress_drawdown(_verdict(r, _neff(r['store'], prior, tried), bodies))
            latest[key] = r['seq']
            verdicts += 1
        elif kind == 'window-open':
            if r['procedure_hash'] not in registered:
                raise RecordError(f'{at}: a window on a procedure not registered')
            _check_opening(r, registered[r['procedure_hash']], at)
            if 'selection' in r and not matches_selection(found, r):
                raise RecordError(f'{at}: the selection differs from its earlier verdict')
            if any(w['procedure_hash'] == r['procedure_hash'] for w in opened.values()):
                raise RecordError(f'{at}: the procedure already has an open window')
            if r['procedure_hash'] in closed_at and r['start_ms'] <= closed_at[r['procedure_hash']]:
                raise RecordError(f'{at}: a window must start after its previous close was recorded')
            opened[r['seq']] = r
        elif kind == 'demotion':
            if r['window'] not in opened:
                raise RecordError(f'{at}: a withdrawal by no open window')
            if 'procedure_hash' not in r:
                raise RecordError(f'{at}: missing procedure_hash')
            if r['procedure_hash'] != opened[r['window']]['procedure_hash']:
                raise RecordError(f'{at}: withdraws a different procedure from its window')
            withdrawn.add(r['window'])
        elif kind == 'window-unscored':
            w = opened.pop(r['window'], None) if type(r.get('window')) is int else None
            if w is None or r.get('procedure_hash') != w['procedure_hash'] or r['window'] in withdrawn:
                raise RecordError(f'{at}: an unscored outcome needs its own open window without a withdrawal')
            if _ms(r['written_utc']) < w['end_ms'] + windows.INPUT_GRACE_DAYS * windows.DAY_MS:
                raise RecordError(f'{at}: the grace period for missing inputs has not ended')
            missing = r.get('stalled_inputs')
            allowed = {'seq', 'kind', 'prev_sha256', 'written_utc', 'procedure_hash', 'window', 'stalled_inputs'}
            if set(r) != allowed or not isinstance(missing, dict) or not missing:
                raise RecordError(f'{at}: an unscored outcome records only the stalled inputs')
            procedure = registered[w['procedure_hash']]
            try:
                if _procedure_hash(procedure) != w['procedure_hash']:
                    raise ValueError('registered definition differs from its hash')
                windows.check_cell(procedure, w['cell'])
            except (KeyError, ValueError, TypeError, AttributeError, RecursionError) as exc:
                raise RecordError(f'{at}: cannot identify the registered definition and setting: {exc}') from exc
            for name, through in missing.items():
                if not isinstance(name, str) or not name or type(through) is not int or not 0 < through < w['end_ms']:
                    raise RecordError(f'{at}: each stalled input needs a name and a time before the window ended')
            closed += 1
            unscored += 1
            closed_at[r['procedure_hash']] = _ms(r['written_utc'])
        elif kind == 'window-close':
            w = opened.pop(r['window'], None)
            if w is None or _ms(r['written_utc']) < w['end_ms']:
                raise RecordError(f'{at}: closes no open window, or closes one before it ended')
            if 'procedure_hash' not in r:
                raise RecordError(f'{at}: missing procedure_hash')
            if r['procedure_hash'] != w['procedure_hash']:
                raise RecordError(f'{at}: closes a different procedure from its window')
            if r['verdict_seq'] != latest.get((w['venue'], w['procedure_hash'])):
                raise RecordError(f'{at}: scored against a verdict other than its procedure\'s latest')
            paper = r.get('paper')
            if not isinstance(paper, Mapping):
                raise RecordError(f'{at}: replay figures must be an object')
            for field in ('return_pct', 'drawdown_pct'):
                _check_number(paper.get(field), at, 'replay ' + field)
            for field in ('hold_return_pct', 'hold_drawdown_pct', 'fee_bps'):
                if field in paper:
                    _check_number(paper[field], at, 'replay ' + field)
            for field in ('parity_return_pct', 'testnet_return_pct'):
                if r.get(field) is not None:
                    _check_number(r[field], at, field)
            for field in ('bars', 'markets'):
                if field in paper and (type(paper[field]) is not int or paper[field] < 1):
                    raise RecordError(f'{at}: replay {field} must be a positive integer')
            for field, edge in (('first_close_utc', 'start_ms'), ('last_close_utc', 'end_ms')):
                if field in paper:
                    _check_time(paper[field], w[edge], at, 'replay ' + field)
            verdict = found[r['verdict_seq'] - 1]['verdict'] if r['verdict_seq'] else None
            if verdict is not None:
                _check_number(_stress_drawdown(verdict), at, 'verdict stress drawdown_pct')
                _check_number(checked_risk[r['verdict_seq']], at, 'whole verdict stress drawdown_pct')
            if lined and 'line_pct' not in r:
                raise RecordError(f'{at}: no line_pct, though an earlier close has one')
            if lined := 'line_pct' in r:
                due = None if verdict is None else windows.line(_stress_drawdown(verdict))
                if r['line_pct'] != due:
                    raise RecordError(f'{at}: line_pct is not the line its verdict draws')
            if windows.withdraws(r, verdict) != (r['window'] in withdrawn):
                raise RecordError(f'{at}: its strategy\'s withdrawal does not follow from the window')
            closed += 1
            closed_at[r['procedure_hash']] = _ms(r['written_utc'])
    return {'verdicts': verdicts, 'windows_open': len(opened), 'windows_closed': closed,
            **({'windows_unscored': unscored} if unscored else {}),
            **({'submissions': submissions} if submissions else {}),
            'neff': {s: _neff(s, prior, tried) for s in sorted({*prior, *tried})}}

EARLY_MIN_DAYS = 548
EARLY_MIN_BETS = 8.0
EARLY_MIN_ANNUAL_PCT = 10.0
EARLY_MAX_P = 0.05


def annual_return_pct(total_pct: float, days: int) -> float:
    """A total return over ``days`` as a compound annual rate."""
    if days <= 0 or total_pct <= -100:
        return -100.0
    return ((1 + total_pct / 100) ** (standard.YEAR_DAYS / days) - 1) * 100


def early_floor(days: int, total_pct: float, bets: float, psr_p: float) -> bool:
    """Whether a book clears the Early floor: tested span, independent bets, annualised return and luck-test p-value."""
    return (days >= EARLY_MIN_DAYS and bets >= EARLY_MIN_BETS and psr_p < EARLY_MAX_P
            and annual_return_pct(total_pct, days) >= EARLY_MIN_ANNUAL_PCT)


def fingerprint(value) -> str:
    """The record's canonical JSON, before the newline."""
    data = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return hashlib.sha256(data).hexdigest()


def screen_digest(numbers: dict) -> str:
    """The screen on the verdict line, separate from its dated series and fitted levels."""
    return fingerprint({k: numbers[k] for k in ('standard_version', 'r1', 's2', 'benchmarks', 'listable', 'disclosure')})


def daily_digests(numbers: dict) -> dict:
    """Bind the published index separately from the book and controls a reader computes locally."""
    series = {name: {str(day): v for day, v in numbers[name].items()} for name in SERIES}
    return {'daily_sha256': fingerprint(series), 'index_sha256': fingerprint(series['daily_spx'])}


def _trial_time(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.removesuffix('Z') + '+00:00' if stamp.endswith('Z') else stamp)


def selection(source: dict, opened: dict) -> dict | None:
    """Bind only the actual earlier verdict that chose the last ordinary cell. Older or incomplete
    verdicts still trade their original choice without an assertion about its historical inputs.
    """
    try:
        doc = source['verdict']
        store, levels = doc['store'], doc['levels']
        last = levels[str(standard.FEE_BPS)]['windows'][-1]
        end = store['last_close_utc']
        if (source['kind'] != 'verdict' or doc['standard_version'] != 3
                or source['procedure_hash'] != doc['procedure_hash'] or source['procedure_hash'] != opened['procedure_hash']
                or source['store'] != store['venue'] or source['store'] != opened['venue']
                or 'signals' in store or 'cohort' in store
                or last['end'] != end or fingerprint(last['cell']) != fingerprint(opened['cell'])
                or not _trial_time(end) <= _trial_time(source['written_utc']) <= _trial_time(opened['written_utc'])):
            return None
        proof = {'seq': source['seq'], 'sha256': fingerprint(source), 'through_utc': end,
                 'panel_sha256': store['panel_sha256'], 'inputs_sha256': store['inputs_sha256'],
                 'tested_neff': doc['s2']['neff'], 'record_neff': source['s2']['neff'],
                 'levels_sha256': fingerprint(levels), 'screen_sha256': screen_digest(doc)}
        if 'daily_sha256' in source or 'index_sha256' in source:
            proof.update(daily_sha256=source['daily_sha256'], index_sha256=source['index_sha256'])
        return proof if valid_selection(proof, opened) else None
    except (KeyError, IndexError, AttributeError, TypeError, ValueError, OverflowError, RecursionError):
        return None


def valid_selection(proof: dict, opened: dict) -> bool:
    """A closed pair can present a reference. Only the record can establish its source."""
    hashes = ('sha256', 'panel_sha256', 'inputs_sha256', 'levels_sha256', 'screen_sha256')
    counts = ('seq', 'tested_neff', 'record_neff')
    if not isinstance(proof, dict):
        return False
    if 'daily_sha256' in proof:
        hashes += ('daily_sha256', 'index_sha256')
    if proof.keys() != {*hashes, *counts, 'through_utc'}:
        return False
    return (all(type(proof[k]) is int and proof[k] > 0 for k in counts) and proof['seq'] < opened['seq']
            and (proof['seq'] + 1 != opened['seq'] or 'prev_sha256' not in opened or proof['sha256'] == opened['prev_sha256'])
            and all(isinstance(proof[k], str) and re.fullmatch('[0-9a-f]{64}', proof[k]) for k in hashes)
            and isinstance(proof['through_utc'], str)
            and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}Z', proof['through_utc']) is not None
            and _trial_time(proof['through_utc']) <= _trial_time(opened['written_utc']))


def matches_selection(rows, opened: dict) -> bool:
    """Check the candidate against the exact earlier record, even after another verdict arrives."""
    try:
        proof = opened['selection']
        if not valid_selection(proof, opened) or proof['seq'] > len(rows):
            return False
        return selection(rows[proof['seq'] - 1], opened) == proof
    except (KeyError, AttributeError, ValueError, TypeError, OverflowError):
        return False


OUTSIDE = ('public', 'public-book')


SUBMISSION_TRIALS = tuple(k for k in KINDS if k.startswith('submission-'))


def check_link(row: dict, seq: int, previous: str | None) -> None:
    """Require the next integer line number and the fingerprint of the preceding bytes."""
    if (not isinstance(row, dict) or type(row.get('seq')) is not int or row['seq'] != seq
            or row.get('prev_sha256') != previous or row.get('kind') not in KINDS
            or (row['kind'] == 'genesis') != (seq == 1)):
        raise RecordError(f'line {seq} is out of sequence or its chain is broken')


def _submission_time(stamp) -> datetime:
    if isinstance(stamp, str) and stamp.endswith(('Z', '+00:00')):
        try:
            parsed = _trial_time(stamp)
            if parsed.isoformat(timespec='seconds') == stamp.replace('Z', '+00:00'):
                return parsed
        except ValueError:
            pass
    raise RecordError('invalid submission time')


def check_submission(row: dict, seen: set, earlier=()) -> None:
    """Keep outside attempts in one namespace and validate the whole batch before writing a line."""
    store = row.get('store')
    if row['kind'] in SUBMISSION_TRIALS:
        digest = row.get('commitment')
        if not isinstance(digest, str) or digest not in seen and digest not in earlier:
            raise RecordError('submission window needs an earlier receipt')
        return
    if row['kind'] != 'submission':
        if store in OUTSIDE or row.get('venue') in OUTSIDE or 'commitment' in row or 'submitter' in row:
            raise RecordError('outside attempts need a sealed submission')
        return
    alias, digest = row.get('submitter'), row.get('commitment')
    fields = {'kind', 'seq', 'prev_sha256', 'written_utc', 'store', 'submitter', 'commitment'}
    if row.get('archived') is True:
        fields.add('archived')
        if row.get('bound') is True:
            fields.add('bound')
    if (store not in OUTSIDE or set(row) != fields
            or not isinstance(alias, str) or not re.fullmatch('[0-9a-f]{32}', alias)
            or not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest)):
        raise RecordError('invalid sealed submission')
    _submission_time(row.get('written_utc'))
    if digest in seen or digest in earlier:
        raise RecordError('submission already counted')
    seen.add(digest)


def submission_windows(rows, days: int, grace: int, width_ms) -> dict:
    """Check outside clocks, reveals and wallet capacity independently of any desk window."""
    receipts, active, through, seats, latest = {}, {}, {}, {}, {}
    revealed = {}
    common = {'kind', 'seq', 'prev_sha256', 'written_utc', 'store', 'commitment'}
    for row in rows:
        kind = row['kind']
        if kind == 'submission':
            receipts[row['commitment']] = row
            continue
        if kind not in SUBMISSION_TRIALS:
            continue
        try:
            key = row['commitment']
            receipt = receipts[key]
            alias = receipt['submitter']
            now = _submission_time(row['written_utc'])
            if (receipt.get('bound') is not True or receipt['store'] != row['store']
                    or now < _trial_time(receipt['written_utc']) or now < latest.get(alias, now)):
                raise ValueError
            latest[alias] = now
            if kind == 'submission-open':
                start, end = (_trial_time(row[k]) for k in ('start_utc', 'end_utc'))
                if (set(row) != common | {'start_utc', 'end_utc'}
                        or start.strftime('%Y-%m-%dT%H:00Z') != row['start_utc']
                        or end.strftime('%Y-%m-%dT%H:00Z') != row['end_utc']
                        or start <= now or end - start != timedelta(days=days) or start < through.get(key, start)
                        or seats.get(alias, 0) >= 5):
                    raise ValueError
                active[row['seq']] = row
                through[key] = end
                seats[alias] = seats.get(alias, 0) + 1
                continue
            ref = row['opening']
            opened = active.pop(ref)
            end = _trial_time(opened['end_utc'])
            if type(ref) is not int or opened['commitment'] != key or now < end:
                raise ValueError
            seats[alias] -= 1
            if kind == 'submission-unscored':
                if set(row) != common | {'opening'} or now - end < timedelta(days=grace):
                    raise ValueError
                continue
            proofs = {'report_sha256'}
            if row['store'] == 'public-book':
                proofs.add('posts_sha256')
            salt = bytes.fromhex(row['salt'])
            body = json.dumps(row['body'], sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
            # The interval was itself sealed. Its first eligible close can be checked at reveal.
            bar = width_ms(row['body']['interval']) // 1000
            written = int(_trial_time(opened['written_utc']).timestamp())
            if (set(row) != common | proofs | {'opening', 'salt', 'body'}
                    or _trial_time(opened['start_utc']).timestamp() != (written // bar + 1) * bar
                    or not all(re.fullmatch('[0-9a-f]{64}', row[p]) for p in proofs)
                    or not isinstance(row['body'], dict) or not salt or salt.hex() != row['salt']
                    or hashlib.sha256(salt + body).hexdigest() != key):
                raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
            raise RecordError(f"invalid submission window on line {row['seq']}") from None
        # One receipt can open another trial. A different receipt cannot claim the same revealed body.
        if revealed.setdefault(hashlib.sha256(body).digest(), key) != key:
            raise RecordError(f"line {row['seq']}: submission body already registered")
    return active


def submission_counts(rows) -> dict[str, dict[str, int]]:
    """Count sealed attempts by track and public alias, including ones that never returned a score."""
    seen, counts, outside = set(), {}, []
    for row in rows:
        check_submission(row, seen)
        if row['kind'] == 'submission' or row['kind'] in SUBMISSION_TRIALS:
            outside.append(row)
        if row['kind'] == 'submission':
            tries = counts.setdefault(row['store'], {})
            alias = row['submitter']
            tries[alias] = tries.get(alias, 0) + 1
    if len(outside) > len(seen):
        _check_trials(outside)
    return counts
