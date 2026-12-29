"""The ``archon-judge`` command."""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
import tempfile
import textwrap
from datetime import datetime
from itertools import accumulate
from pathlib import Path

from archon_judge import __version__, book, luck, panel, record, returns, standard, windows

PROG = 'archon-judge'
STORE = 'hyperliquid'
WHEN = '2026-10-26T08:00:00+00:00'
LABEL = 22  # width of the label column


# ---- One layout for every command ------------------------------------------------------

def _styled(stream) -> bool:
    return (stream.isatty() and not os.environ.get('NO_COLOR') and os.environ.get('TERM') != 'dumb'
            and (os.name != 'nt' or 'WT_SESSION' in os.environ or 'TERM' in os.environ))


def _paint(text: str, code: str, stream=None) -> str:
    return f'\033[{code}m{text}\033[0m' if _styled(stream or sys.stdout) else text


def _mark(good: bool, stream=None) -> str:
    """A tick or a cross, in plain ASCII where the terminal cannot show one."""
    stream = stream or sys.stdout
    sign = '✓' if good else '✗'
    try:
        sign.encode(stream.encoding or 'ascii')
    except (UnicodeError, LookupError):
        sign = '+' if good else 'x'
    return _paint(sign, '32' if good else '31', stream)


def _title(text: str, *under: str) -> None:
    print()
    print(f'  {_paint(text, "1")}')
    _say(*under)


def _say(*paragraphs: str, indent: int = 2) -> None:
    for text in paragraphs:
        for line in textwrap.wrap(text, width=78, initial_indent=' ' * indent, subsequent_indent=' ' * indent,
                                  break_long_words=False, break_on_hyphens=False):
            print(line)


def _head(text: str) -> None:
    print()
    print(f'  {_paint(text, "1")}')


def _row(label: str, value: str, note: str = '') -> None:
    print(f'    {label:<{LABEL - 1}} {value}' + (f'   {_paint(note, "2")}' if note else ''))


def _result(good: bool, headline: str, *why: str) -> None:
    print()
    print(f'  {_mark(good)} {_paint(headline, "1")}')
    _say(*why, indent=4)
    print()


def _pct(value: float) -> str:
    return f'{value:+,.1f}%' if abs(value) < 1_000_000 else f'{value:+.3g}%'


def _p(value: float) -> str:
    """A p-value to three figures, written out in full."""
    if value < 1e-12:
        return 'under 0.000000000001'
    text = f'{value:.3g}'
    if 'e' not in text:
        return text
    places = -int(text.split('e')[1]) + 2
    return f'{value:.{places}f}'.rstrip('0')


def _count(n: int, one: str, many: str) -> str:
    return f'{n:,} {one if n == 1 else many}'


# ---- luck ------------------------------------------------------------------------------

def show_luck(tries: int, days: int, seed: int) -> int:
    def progress(done: int) -> None:
        print(f'\r  Judging {done:,} of {tries:,}', end='', file=sys.stderr, flush=True)

    watching = sys.stderr.isatty()
    found = luck.run(tries, days, seed, progress if watching else None)
    if watching:
        print('\r' + ' ' * 40 + '\r', end='', file=sys.stderr, flush=True)
    best, bar, through = found['best'], found['bar'], found['through']
    _title(_count(tries, 'coin flip', 'coin flips'),
           f'The prices are made up. {_count(tries, "strategy flips", "strategies each flip")} a coin every day to be '
           f'long or short Bitcoin, for {days:,} days, paying {standard.FEE_BPS:g} bps a side on every trade.')
    _head('The best of them')
    _row('It made', _pct(best['return_pct']))
    _row(f'${luck.STAKE:,} became', f'${best["ends_with"]:,.0f}')
    _row('Bitcoin made', _pct(found['bitcoin_return_pct']))
    _head('Judged one at a time')
    _row('Look like skill', f'{found["alone"]:,} of {tries:,}', f'p below {standard.FWER:g}')
    _head(f'Judged after {_count(tries, "try", "tries")}')
    _row('The bar', f'p below {_p(bar)}')
    _row("The best one's p", _p(best['p']), 'lower is stronger')
    if best['passes']:
        _result(True, 'The best one gets through, and it was still a coin.',
                f'With no skill anywhere, a coin gets under the bar in about {standard.FWER * 100:g} runs in 100 '
                'at most. This is one of them. Try another --seed.')
    else:
        _result(False, 'Refused. The best one is not good enough to rule out luck.',
                f'Pick the best of {tries:,} and it will look clever. So the bar gets harder with every try.'
                if tries > 1 else 'A coin has no skill, and the judge does not take it for one.',
                *([f'{_count(through, "other coin got", "other coins got")} under the bar. With no skill anywhere '
                   f'that happens in about {standard.FWER * 100:g} runs in 100 at most.'] if through else []))
    return 0


# ---- test ------------------------------------------------------------------------------

TRIES_HELP = ('--tries is needed: count every time you tried this idea, each change and each failure. '
              'The more you tried, the easier one looks good by luck. If this is the only one, give --tries 1.')


def show_test(path: Path, tries: int, as_json: bool) -> int:
    columns = returns.read(path)
    verdict = returns.judge(columns['strategy'], columns['bitcoin'], columns['sp500'], tries,
                            columns.get(returns.HIGH_COST))
    if as_json:
        print(json.dumps(verdict, indent=2))
        return 0 if verdict['passes'] else 1
    beat, luck_ = verdict['beat_what_you_could_hold'], verdict['more_than_luck']
    mine, high, mix = beat['strategy'], beat['high_cost'], beat['mix']
    name = path.name if len(path.name) <= 40 else path.name[:37] + '...'
    _title(name, f'{verdict["days"]:,} days, {columns["date"][0]} to {columns["date"][-1]}, '
                 f'judged after {_count(tries, "try", "tries")}.')

    print()
    print(f'  {_mark(beat["passes"])} {_paint("Beat what you could hold", "1")}')
    _row('', f'{"made":>10}{"worst fall":>14}')
    _row('Your strategy', f'{_pct(mine["return_pct"]):>10}{mine["drawdown_pct"]:>13.1f}%')
    if high:
        _row('  at the higher cost', f'{_pct(high["return_pct"]):>10}{high["drawdown_pct"]:>13.1f}%')
    _row('The mix', f'{_pct(mix["return_pct"]):>10}{mix["drawdown_pct"]:>13.1f}%')
    _row('Cash', f'{_pct(beat["cash_return_pct"]):>10}')
    _say(f'The mix is Bitcoin, the S&P 500 and cash in equal parts. To pass you have to make more than the mix and '
         f'more than cash, and fall no further than {beat["deepest_fall_allowed_pct"]:.1f}%, which is '
         f'{standard.MIX_FALL:g}x the mix.', indent=4)
    if not high:
        _say(f'Checked at one cost only. Add a {returns.HIGH_COST} column to check the higher one.', indent=4)

    print()
    print(f'  {_mark(luck_["passes"])} {_paint("More than luck", "1")}')
    _row('Your p-value', _p(luck_['p']), 'lower is stronger')
    _row(f'Bar after {_count(tries, "try", "tries")}', f'p below {_p(luck_["bar"])}')
    n = luck_['survives_tries']
    _row('It would survive', 'no number of tries' if n == 0 else
         f'at least {returns.MAX_TRIES:,} tries' if n == returns.MAX_TRIES else _count(n, 'try', 'tries'))

    failed = [title for title, rule in (('it did not beat what you could hold', beat), ('it is not more than luck', luck_))
              if not rule['passes']]
    if not failed:
        _result(True, 'It passes.')
    else:
        why = []
        if beat['passes'] and n:
            why.append(f'It would pass after {_count(n, "try", "tries")} or fewer. You tried {tries:,}.')
        reason = ', and '.join(failed)
        _result(False, f'It fails. {reason[0].upper()}{reason[1:]}.', *why)
    return 0 if verdict['passes'] else 1


# ---- cut, verify, verify-reveal --------------------------------------------------------

def show_cut(tries: int) -> int:
    bar = standard.sidak(tries)
    _title(f'The bar after {_count(tries, "try", "tries")}')
    print()
    _row('p below', f'{bar:.6g}')
    print()
    _say(f'"More than luck" passes only a p-value under this. Across {_count(tries, "independent try", "independent tries")} '
         f'with no skill, the chance that any one gets under it is {standard.FWER * 100:g}%.')
    print()
    return 0


def _checked(path: Path, bodies: Path | None) -> tuple[list[dict], dict]:
    found, head = record.read_chain(path.read_bytes())
    if not found:
        raise record.RecordError(f'{path} holds no genesis')
    seen = record.check(found, bodies)
    seen['head'] = head
    return found, seen


def _report(found: list[dict], seen: dict, bodies: Path | None) -> None:
    def line(label: str, text: str) -> None:
        print(f'    {_mark(True)} {label:<{LABEL - 2}}{text}')

    line('Chain', f'{_count(len(found), "line", "lines")}, each one linked to the one before')
    line('Verdicts', f'{seen["verdicts"]} as the rules say')
    if bodies:
        line('Daily returns', 'every "more than luck" p-value recomputed')
    line('Windows', f'{seen["windows_closed"]} closed as opened, {seen["windows_open"]} open')
    if seen['neff']:
        _head('Tries counted, and the bar now')
        for store, n in seen['neff'].items():
            _row(store, f'{n:,}', f'p below {standard.sidak(n):.6f}' if n else '')
    _head('Head')
    print(f'    {seen["head"]}')


def verify(path: Path, bodies: Path | None) -> int:
    found, seen = _checked(path, bodies)
    _title('The record checks out', path.name)
    print()
    _report(found, seen, bodies)
    print()
    if not bodies:
        _say('Add --bodies DIR to recompute the p-values from the daily returns.')
        print()
    return 0


def verify_reveal(commitment: str, salt: Path, body: Path) -> int:
    record.verify_reveal(commitment, salt.read_bytes(), body.read_bytes())
    print(f'\n  {_mark(True)} The supplied salt and body match the commitment.\n')
    return 0


# ---- demo ------------------------------------------------------------------------------

def _demo_lines() -> tuple[list[tuple[str, dict]], bytes]:
    """A small made-up record and the whole verdict it names."""
    rng = random.Random(7)
    btc = [rng.gauss(0.0, 0.03) for _ in range(730)]
    spx = [rng.gauss(0.0003, 0.01) for _ in range(730)]
    book = [0.002 + 0.5 * b + 0.2 * x + rng.gauss(0, 0.01) for b, x in zip(btc, spx)]
    proc = record.sha256(b'a demo procedure')
    mix = standard.mix(btc, spx)
    levels = {}
    for fee, dearer in ((standard.FEE_BPS, 0.0), (standard.STRESS_FEE_BPS, 0.00005)):
        curve = [math.exp(x) for x in accumulate((x - dearer for x in book), initial=0.0)]
        levels[str(fee)] = {'return_pct': standard.return_pct(curve), 'drawdown_pct': standard.drawdown_pct(curve),
                            'cash_return_pct': math.expm1(standard.CASH_DAY * len(book)) * 100}
    p, n = standard.alpha_p(book, [btc, spx]), 3
    doc = {'standard_version': 3, 'levels': levels, 'r1': standard.r1(levels, mix), 's2': {'psr_p': p},
           'benchmarks': {'mix': mix}}
    whole = json.dumps({**doc, 'daily_book': dict(enumerate(book)), 'daily_btc': dict(enumerate(btc)),
                        'daily_spx': dict(enumerate(spx))}, sort_keys=True).encode()
    start, end = windows.opening(int(datetime.fromisoformat(WHEN).timestamp() * 1000), 4 * 3_600_000)
    lines = [('genesis', {'prior_groups': {STORE: 2}}),
             ('register', {'procedure_hash': proc}),
             ('spend', {'store': STORE, 'procedure_hash': proc}),
             ('verdict', {'store': STORE, 'procedure_hash': proc, 'r1': doc['r1'], 'verdict': doc,
                          'verdict_sha256': record.sha256(whole),
                          's2': {'psr_p': p, 'neff': n, 'cut': standard.sidak(n), 'passes': p < standard.sidak(n)}}),
             ('window-open', {'procedure_hash': proc, 'venue': STORE, 'replay_version': 2,
                              'start_ms': start, 'end_ms': end})]
    return lines, whole


def demo(save: Path | None = None) -> int:
    if save is not None:
        try:
            save.mkdir(parents=True)
        except FileExistsError:
            raise ValueError(f'{save} already exists. Choose a new directory for --save.') from None
    lines, whole = _demo_lines()
    means = ('two earlier tries', "the strategy's hash, before it runs", 'one more try counted',
             'passed both rules', f'a {windows.FORWARD_DAYS}-day forward window starts')

    def caught(check) -> bool:
        try:
            check()
        except record.RecordError as exc:
            print(f'    {_mark(True)} Caught')
            print(f'      {_paint("refused:", "31")} {exc}')
            return True
        print(f'    {_mark(False)} The edit got through')
        return False

    with tempfile.TemporaryDirectory() as tmp:
        original = save if save is not None else Path(tmp)
        path, bodies = original / 'record.jsonl', original / 'verdicts'
        bodies.mkdir()
        (bodies / f'{record.sha256(whole)}.json').write_bytes(whole)
        _title('Try to cheat the record', 'A small made-up record is written, checked, then edited twice.')

        _head('1. Write the record')
        for (kind, body), meaning in zip(lines, means):
            row = record.append(path, kind, body, written_utc=WHEN)
            print(f'    line {row["seq"]}  {kind:<13}{meaning}')

        _head('2. Check it')
        found, seen = _checked(path, bodies)
        _report(found, seen, bodies)

        _head('3. Edit line 4 so the strategy reads as failed')
        edited = Path(tmp) / 'edited.jsonl'
        edited.write_bytes(path.read_bytes().replace(b'"r1":true', b'"r1":false', 1))
        if not caught(lambda: record.rows(edited.read_bytes())):
            return 1

        _head('4. Cheat better: rewrite every later line so the links match')
        rewritten = Path(tmp) / 'rewritten.jsonl'
        for kind, body in lines:
            record.append(rewritten, kind, {**body, 'r1': False} if kind == 'verdict' else body, written_utc=WHEN)
        if not caught(lambda: record.check(record.rows(rewritten.read_bytes()), bodies)):
            return 1
    print()
    _say('The links catch a changed line. The rules catch a result that does not fit its figures. Keep the head, and '
         'you can tell if the whole file was ever rewritten.')
    if save is not None:
        _say(f'Saved the original to {path} and {bodies}/')
    print()
    return 0


# ---- The command -----------------------------------------------------------------------

def guide() -> int:
    _title('Archon judge', 'The rules Archon judges trading strategies by, and the code that applies them.')
    _head('Try these first')
    for command, what in (
            (f'{PROG} luck', 'A thousand coin flips. The best one looks brilliant.'),
            (f'{PROG} test examples/steady.csv --tries 40',
             'Judge a strategy from its daily returns. Run it in a clone.'),
            (f'{PROG} demo', 'Edit a record and watch it get caught.')):
        print(f'    {_paint(command, "36")}')
        _say(what, indent=6)
    print()
    _say(f'All commands: {PROG} --help')
    print()
    return 0


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog=PROG, description='Find out whether a trading strategy is more than luck.',
                                  epilog='Exit codes: 0 passed or finished, 1 failed or refused, 2 wrong usage or a '
                                         'file that cannot be read.')
    top.add_argument('--version', action='version', version=f'{PROG} {__version__}')
    sub = top.add_subparsers(dest='command', metavar='command')

    lu = sub.add_parser('luck', help='a thousand coin flips, and why the best one is refused')
    lu.add_argument('--tries', type=int, default=luck.TRIES, help=f'how many coins (default {luck.TRIES:,})')
    lu.add_argument('--days', type=int, default=luck.DAYS, help=f'days each one trades (default {luck.DAYS})')
    lu.add_argument('--seed', type=int, default=luck.SEED, help=f'another draw of the dice (default {luck.SEED})')

    te = sub.add_parser('test', help='judge your own strategy from its daily returns',
                        description='Judge a strategy from a CSV of daily returns with the columns date, strategy, '
                                    f'bitcoin and sp500, and optionally {returns.HIGH_COST}. Returns are fractions '
                                    '(0.012) or percent (1.2%).')
    te.add_argument('file', type=Path, metavar='FILE', help='the CSV of daily returns')
    te.add_argument('--tries', type=int, help='how many times you tried the idea, the failures too (needed)')
    te.add_argument('--json', dest='as_json', action='store_true', help='print the verdict as JSON')

    replay = sub.add_parser('book', help='replay a portfolio from its signed weights, prices and funding')
    replay.add_argument('file', type=Path, metavar='FILE', help='a JSON file like examples/book.json')

    prices = sub.add_parser('panel', help='check a closed trial’s prices and funding against its record')
    prices.add_argument('timeline', type=Path, metavar='TIMELINE', help='the JSON timeline for one trial')
    prices.add_argument('archive', type=Path, metavar='ZIP', help='the trial’s market archive')
    prices.add_argument('--book', type=Path, metavar='FILE', help='replay your markets and posts over those dates')
    prices.add_argument('--procedure', action='store_true', help='recompute the published result from the original strategy')
    prices.add_argument('--selection', action='store_true', help='check the earlier test that chose the settings')
    prices.add_argument('--history', action='store_true', help='fit the settings on prices through the opening close')
    prices.add_argument('--screen', type=Path, help='score that history with your S&P 500 closes and trial count')

    sub.add_parser('speed', help='check and time the published price rules on a fixed example')

    cu = sub.add_parser('cut', help='the bar a p-value has to get under after NEFF tries')
    cu.add_argument('neff', type=int, metavar='NEFF')

    de = sub.add_parser('demo', help='edit a small record twice and watch it get caught')
    de.add_argument('--save', type=Path, metavar='DIR', help='keep the record and its daily returns in a new directory')

    ve = sub.add_parser('verify', help='check a copy of the record against its chain and the rules')
    ve.add_argument('record', type=Path, metavar='RECORD')
    ve.add_argument('--bodies', type=Path, metavar='DIR',
                    help='the whole verdicts (default: verdicts/ beside the record, if present)')

    receipt = sub.add_parser('receipt', help='check a completed outside trial against its sealed receipt')
    receipt.add_argument('timeline', type=Path, metavar='TIMELINE', help='the JSON timeline for one outside trial')
    receipt.add_argument('--record', type=Path, metavar='RECORD', help='check the lines and head in a saved record')
    receipt.add_argument('--posts', type=Path, help='post log for this completed book, used with --report')
    receipt.add_argument('--report', type=Path, help='book report to replay at both costs, used with --posts')
    receipt.add_argument('--post-reply', type=Path, help='compare the log through one post with its saved reply')
    receipt.add_argument('--panel', type=Path, nargs=2, metavar=('TIMELINE', 'ZIP'),
                         help='compare every named book market with a separate rule 5 archive')
    receipt.add_argument('--funding', type=Path, help='compare payments for every market in a named book')
    receipt.add_argument('--hold', action='store_true', help='compare a named book with holding its opening markets')

    rv = sub.add_parser('verify-reveal', help='check a revealed salt and body against a commitment')
    rv.add_argument('commitment', metavar='DIGEST', help='the SHA256 digest, as 64 hexadecimal characters')
    rv.add_argument('--salt-file', type=Path, required=True, help='the raw salt bytes, used without trimming')
    rv.add_argument('body', type=Path, metavar='BODY', help='the revealed UTF-8 JSON object')
    return top


def run(args: argparse.Namespace) -> int:
    if args.command is None:
        return guide()
    if args.command == 'luck':
        return show_luck(args.tries, args.days, args.seed)
    if args.command == 'test':
        return show_test(args.file, args.tries, args.as_json)
    if args.command == 'book':
        data = json.loads(args.file.read_text(encoding='utf-8'), object_pairs_hook=record.unique_fields)
        print(json.dumps(book.replay(data), allow_nan=False))
        return 0
    if args.command in ('panel', 'receipt'):
        def read(path):
            try:
                value = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=record.unique_fields)
            except RecursionError:
                raise ValueError('the JSON file is nested too deeply') from None
            if not isinstance(value, dict):
                raise ValueError(f'{path} needs a JSON object')
            return value
        if args.command == 'receipt':
            result = record.verify_receipt(read(args.timeline), history=args.record.read_bytes() if args.record else None,
                                           posts=args.posts.read_bytes() if args.posts else None,
                                           report=args.report.read_bytes() if args.report else None, hold=args.hold,
                                           post_reply=read(args.post_reply) if args.post_reply else None,
                                           funding=read(args.funding) if args.funding else None,
                                           snapshot=(read(args.panel[0]), args.panel[1]) if args.panel else None)
            print(json.dumps(result, allow_nan=False))
            return 0
        result = panel.verify(read(args.timeline), args.archive, read(args.book) if args.book else None,
                              procedure=args.procedure, selection=args.selection, history=args.history,
                              screen=read(args.screen) if args.screen else None)
        print(json.dumps(result, allow_nan=False))
        return 0
    if args.command == 'speed':
        try:
            from .speed import benchmark
        except ModuleNotFoundError as exc:
            if exc.name == 'numpy':
                raise ValueError('install the replay extra to time the price rules') from exc
            raise
        print(json.dumps(benchmark(), allow_nan=False))
        return 0
    if args.command == 'cut':
        return show_cut(args.neff)
    if args.command == 'demo':
        return demo(args.save)
    if args.command == 'verify-reveal':
        return verify_reveal(args.commitment, args.salt_file, args.body)
    beside = args.record.parent / 'verdicts'
    return verify(args.record, args.bodies or (beside if beside.is_dir() else None))


def main(argv: list[str] | None = None) -> int:
    top = parser()
    args = top.parse_args(argv)
    if args.command == 'test' and args.tries is None:
        print(f'{PROG}: {TRIES_HELP}', file=sys.stderr)
        return 2
    usage = args.command in ('luck', 'test', 'book', 'speed', 'cut', 'demo')  # a bad value or file here is a usage error, not a refusal
    try:
        return run(args)
    except BrokenPipeError:
        sys.stdout = open(os.devnull, 'w')  # the reader went away; say nothing more
        return 0
    except KeyboardInterrupt:
        return 130
    except OSError as exc:
        print(f'{PROG}: {exc.filename}: {(exc.strerror or str(exc)).lower()}', file=sys.stderr)
        return 2
    except (record.RecordError, ValueError) as exc:
        if usage:
            print(f'{PROG}: {exc}', file=sys.stderr)
            return 2
        print(f'{_mark(False, sys.stderr)} refused  {exc}', file=sys.stderr)
        return 1
    except (KeyError, TypeError, AttributeError, IndexError):
        if args.command != 'verify':
            raise
        print(f'{_mark(False, sys.stderr)} refused  a line is missing a field or has the wrong kind of value',
              file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
