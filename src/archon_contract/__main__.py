"""Check a copy of the record, print a cut, or watch the record refuse an edit.

    python -m archon_contract verify RECORD     # the chain, then every verdict and window against the standard
    python -m archon_contract verify-reveal DIGEST --salt-file SALT BODY  # the supplied commitment preimage
    python -m archon_contract cut NEFF          # the p-value S2 must fall below after NEFF procedures
    python -m archon_contract demo [--save DIR]  # edit a temporary copy and optionally keep the original
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from archon_contract import record, standard, windows

STORE = 'hyperliquid'
WHEN = '2026-10-26T08:00:00+00:00'


def verify(path: Path, bodies: Path | None) -> int:
    data = path.read_bytes()
    found = record.rows(data)
    if not found:
        raise record.RecordError(f'{path} holds no genesis')
    seen = record.check(found, bodies)
    head = record.sha256(data.rstrip(b'\n').rsplit(b'\n', 1)[-1])
    print(f'chain     {len(found)} lines, head {head}')
    print(f'verdicts  {seen["verdicts"]} as the standard says'
          + (', each S2 recomputed from its daily series' if bodies else ''))
    print(f'windows   {seen["windows_closed"]} closed as opened, {seen["windows_open"]} open')
    for store, n in seen['neff'].items():
        print(f'neff      {store} {n}, cut {standard.sidak(n):.6f}' if n else f'neff      {store} 0')
    return 0


def demo(save: Path | None = None) -> int:
    if save is not None:
        try:
            save.mkdir(parents=True)
        except FileExistsError:
            raise ValueError(f'{save} already exists. Choose a new directory for --save.') from None
    rng = random.Random(7)
    btc = [rng.gauss(0.0, 0.03) for _ in range(730)]
    spx = [rng.gauss(0.0003, 0.01) for _ in range(730)]
    book = [0.002 + 0.5 * b + 0.2 * x + rng.gauss(0, 0.01) for b, x in zip(btc, spx)]
    proc = record.sha256(b'a demo procedure')
    mix = standard.mix(btc, spx)
    levels = {str(fee): {'return_pct': mix['return_pct'] + 30.0, 'drawdown_pct': mix['drawdown_pct'],
                         'cash_return_pct': 8.2, 'hold': {'return_pct': 40.0, 'drawdown_pct': -52.0}}
              for fee in (standard.FEE_BPS, standard.STRESS_FEE_BPS)}
    with tempfile.TemporaryDirectory() as tmp:
        original = save if save is not None else Path(tmp)
        path, bodies = original / 'record.jsonl', original / 'verdicts'
        bodies.mkdir()
        p, n = standard.alpha_p(book, [btc, spx]), 3
        doc = {'standard_version': 2, 'levels': levels, 'r1': standard.r1(levels, mix), 's2': {'psr_p': p},
               'benchmarks': {'mix': mix}}
        whole = json.dumps({**doc, 'daily_book': dict(enumerate(book)), 'daily_btc': dict(enumerate(btc)),
                            'daily_spx': dict(enumerate(spx))}, sort_keys=True).encode()
        (bodies / f'{record.sha256(whole)}.json').write_bytes(whole)
        start, end = windows.opening(int(datetime.fromisoformat(WHEN).timestamp() * 1000), 4 * 3_600_000)
        lines = [('genesis', {'prior_groups': {STORE: 2}}),
                 ('register', {'procedure_hash': proc}),
                 ('spend', {'store': STORE, 'procedure_hash': proc}),
                 ('verdict', {'store': STORE, 'procedure_hash': proc, 'r1': doc['r1'], 'verdict': doc,
                              'verdict_sha256': record.sha256(whole),
                              's2': {'psr_p': p, 'neff': n, 'cut': standard.sidak(n), 'passes': p < standard.sidak(n)}}),
                 ('window-open', {'procedure_hash': proc, 'venue': STORE, 'replay_version': 2,
                                  'start_ms': start, 'end_ms': end})]
        for kind, body in lines:
            r = record.append(path, kind, body, written_utc=WHEN)
            print(f'wrote     {r["seq"]} {kind:<11} prev {str(r["prev_sha256"])[:12]}')
        verify(path, bodies)

        edited = Path(tmp) / 'edited.jsonl'
        edited.write_text(path.read_text().replace('"r1":true', '"r1":false', 1))
        print('edited    line 4: R1 true -> false')
        try:
            record.rows(edited.read_bytes())
            return 1
        except record.RecordError as exc:
            print(f'refused   {exc}')

        rewritten = Path(tmp) / 'rewritten.jsonl'
        for kind, body in lines:
            if kind == 'verdict':
                body = {**body, 'r1': False}
            record.append(rewritten, kind, body, written_utc=WHEN)
        print('rewrote   the chain from line 4 on, so every hash links again')
        try:
            record.check(record.rows(rewritten.read_bytes()), bodies)
            return 1
        except record.RecordError as exc:
            print(f'refused   {exc}')
    if save is not None:
        print(f'saved     {path} and {bodies}/')
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='python -m archon_contract', description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='command', required=True)
    ve = sub.add_parser('verify', help='check a copy of the record against its chain and the standard')
    ve.add_argument('record', type=Path)
    ve.add_argument('--bodies', type=Path, help='the whole verdicts (default: verdicts/ beside the record, if present)')
    reveal = sub.add_parser('verify-reveal', help='check a supplied salt and JSON object against a commitment')
    reveal.add_argument('commitment', help='the expected SHA256 digest, as 64 hexadecimal characters')
    reveal.add_argument('--salt-file', type=Path, required=True, help='the raw salt bytes, used without trimming')
    reveal.add_argument('body', type=Path, help='the revealed UTF-8 JSON object')
    cu = sub.add_parser('cut', help='the p-value S2 must fall below after NEFF procedures')
    cu.add_argument('neff', type=int)
    de = sub.add_parser('demo', help='edit a synthetic record twice and see why verify refuses each edit')
    de.add_argument('--save', type=Path, metavar='DIR',
                    help='keep the original record and verdict with its daily series in a new directory')
    args = parser.parse_args(argv)
    try:
        if args.command == 'verify-reveal':
            record.verify_reveal(args.commitment, args.salt_file.read_bytes(), args.body.read_bytes())
            print('The supplied salt and body match the commitment.')
            return 0
        if args.command == 'verify':
            beside = args.record.parent / 'verdicts'
            return verify(args.record, args.bodies or (beside if beside.is_dir() else None))
        if args.command == 'cut':
            print(f'{standard.sidak(args.neff):.6g}')
            return 0
        return demo(args.save)
    except (record.RecordError, ValueError, OSError) as exc:
        print(f'refused   {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
