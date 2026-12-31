import copy
import hashlib
import json
import random
from datetime import datetime, timedelta, timezone

import pytest

from archon_judge import book, record, standard, windows
from archon_judge.__main__ import main

STORE = 'hyperliquid'
PROC = record.sha256(b'procedure one')
OPENED = datetime(2026, 10, 26, 8, tzinfo=timezone.utc)
BAR = 4 * 3_600_000
SALT = b'\x00example salt\n'
CANONICAL = b'{"empty":[],"items":[1,1.0,{"a":"\\u00e9"}],"label":"example"}'
COMMITMENT = hashlib.sha256(SALT + CANONICAL).hexdigest()

# Abstract documents exercise content identity.
DEFINITION = {'label': 'example', 'value': 2, 'markets': [], 'gates': [],
              'detail': {'markets': [], 'gates': [], 'lag': 0}}
DEFINITION_HASH = record.sha256(b'{"detail":{"gates":[],"lag":0,"markets":[]},"label":"example","value":2}')


@pytest.mark.parametrize('body', [
    CANONICAL,
    '{ "label": "example", "items": [1, 1.0, {"a": "é"}], "empty": [] }\n'.encode(),
    b'{"items":[1,1e0,{"a":"\\u00e9"}],"label":"example","empty":[]}',
])
def test_reveal_uses_the_existing_canonical_json_and_every_salt_byte(body):
    record.verify_reveal(COMMITMENT, SALT, body)
    record.verify_reveal(COMMITMENT.upper(), SALT, body)


@pytest.mark.parametrize('salt,body,commitment', [
    (SALT.rstrip(b'\n'), CANONICAL, COMMITMENT),
    (SALT.hex().encode(), CANONICAL, COMMITMENT),
    (SALT, CANONICAL.replace(b'example', b'another'), COMMITMENT),
    (SALT, CANONICAL.replace(b'[1,1.0,', b'[1.0,1,'), COMMITMENT),
    (SALT, CANONICAL.replace(b'"empty":[],', b''), COMMITMENT),
    (SALT, CANONICAL.replace(b'1.0', b'1'), COMMITMENT),
    (SALT, CANONICAL, hashlib.sha256(CANONICAL).hexdigest()),
    (SALT, CANONICAL, hashlib.sha256(CANONICAL + SALT).hexdigest()),
])
def test_reveal_refuses_changed_preimages_and_different_hash_conventions(salt, body, commitment):
    with pytest.raises(record.RecordError, match='do not match'):
        record.verify_reveal(commitment, salt, body)


def shown_head(out: str) -> str:
    return out.split('Head')[-1].split()[0]


def utc(when: datetime) -> str:
    return when.isoformat(timespec='seconds')


def verdict_lines(tmp_path, n: int, *, r1=True, excess=None):
    if excess is None:
        rng = random.Random(5)
        excess = [rng.gauss(0.002, 0.01) for _ in range(500)]
    ret = 30.0 if r1 else 20.0
    levels = {str(fee): {'return_pct': ret, 'drawdown_pct': -20.0, 'hold': {'return_pct': 25.0, 'drawdown_pct': -40.0}}
              for fee in (standard.FEE_BPS, standard.STRESS_FEE_BPS)}
    p, cut = standard.psr_p(excess), standard.sidak(n)
    doc = {'levels': levels, 's2': {'psr_p': p}}
    whole = json.dumps({**doc, 'daily_excess': {str(i): x for i, x in enumerate(excess)}}, sort_keys=True).encode()
    bodies = tmp_path / 'verdicts'
    bodies.mkdir(exist_ok=True)
    (bodies / f'{record.sha256(whole)}.json').write_bytes(whole)
    return {'store': STORE, 'procedure_hash': PROC, 'r1': r1, 'verdict': doc, 'verdict_sha256': record.sha256(whole),
            's2': {'psr_p': p, 'neff': n, 'cut': cut, 'passes': p < cut}}


def version_2_line(tmp_path, n: int, *, btc_days=500):
    """A verdict judged since 2026-11-21: R1 against the mix of Bitcoin, the S&P 500 and cash it records, and S2 the
    alpha of its daily book over cash, Bitcoin and the S&P 500."""
    rng = random.Random(6)
    btc = [rng.gauss(0, 0.03) for _ in range(500)]
    spx = [rng.gauss(0.0003, 0.01) for _ in range(500)]
    book = [0.002 + 0.5 * b + 0.2 * x + rng.gauss(0, 0.01) for b, x in zip(btc, spx)]
    levels = {str(fee): {'return_pct': 300.0, 'drawdown_pct': -20.0, 'cash_return_pct': 5.5,
                         'hold': {'return_pct': 25.0, 'drawdown_pct': -40.0}}
              for fee in (standard.FEE_BPS, standard.STRESS_FEE_BPS)}
    p = standard._alpha_test([btc, spx], len(book), version_2=True)(book)
    cut, mix = standard.sidak(n), standard.mix(btc, spx)
    doc = {'standard_version': 2, 'levels': levels, 's2': {'psr_p': p}, 'benchmarks': {'mix': mix}}
    whole = json.dumps({**doc, 'daily_book': {str(i): x for i, x in enumerate(book)},
                        'daily_btc': {str(i): x for i, x in enumerate(btc[:btc_days])},
                        'daily_spx': {str(i): x for i, x in enumerate(spx)}}, sort_keys=True).encode()
    bodies = tmp_path / 'verdicts'
    bodies.mkdir(exist_ok=True)
    (bodies / f'{record.sha256(whole)}.json').write_bytes(whole)
    return {'store': STORE, 'procedure_hash': PROC, 'r1': standard.r1(levels, mix), 'verdict': doc,
            'verdict_sha256': record.sha256(whole), 's2': {'psr_p': p, 'neff': n, 'cut': cut, 'passes': p < cut}}


def write(tmp_path, lines, name='record.jsonl'):
    path = tmp_path / name
    for kind, body, when in lines:
        record.append(path, kind, body, written_utc=utc(when))
    return path


def test_receipt_checks_the_lines_it_can_see_and_the_reveal(tmp_path, capsys):
    when = datetime(2000, 1, 1, tzinfo=timezone.utc)
    end = when + timedelta(hours=4, days=windows.FORWARD_DAYS)
    shared = dict(store='public-book', commitment=record.sha256(SALT + b'{"interval":"4h"}'))
    start = int(when.timestamp() * 1000) + BAR
    posts = dict(opening=4, commitment=shared['commitment'], markets=['ETH', 'xyz:ABC'],
                 posts=[dict(ms=start - 1, target=[0, .5]), dict(ms=start, target=[1, 0])])
    bars = [dict(ms=start, close=[100, 10])] + [
        dict(ms=start + n * BAR, close=[100 + n, 11], funding=[.0001, 0]) for n in range(1, windows.FORWARD_DAYS * 6 + 1)]
    curves = book.replay(dict(markets=posts['markets'], posts=posts['posts'], bars=bars,
                              extra_fee_bps=[0, windows.HIP3_EXTRA_FEE_BPS]))['curves']
    log, report = tmp_path / 'posts', tmp_path / 'report'
    log.write_text(json.dumps(posts))
    published = dict(posts_sha256=record.sha256(log.read_bytes()), bars=bars, curves=curves)
    report.write_text(json.dumps(published))
    path = write(tmp_path, [
        ('genesis', {'prior_groups': {}}, when),
        ('submission', dict(shared, archived=True, bound=True, submitter='a' * 32), when),
        ('register', {'procedure_hash': PROC}, when),
        ('submission-open', dict(shared, start_utc='2000-01-01T04:00Z', end_utc=end.strftime('%Y-%m-%dT%H:00Z')), when),
        ('submission-close', dict(shared, opening=4, salt=SALT.hex(), body={'interval': '4h'},
                                  report_sha256=record.sha256(report.read_bytes()), posts_sha256=published['posts_sha256']), end)])

    def item(line):
        shown = {k: v for k, v in json.loads(line).items() if k not in ('salt', 'body')}
        return dict(shown, line=line, sha256=record.sha256(line.encode()), name=None, subject=None, procedure_hash=None)

    _, receipt, _, opened, closed = map(item, path.read_text().splitlines())
    page = dict(total=3, page=1, pages=1, per=50, note='Example', chain_head_sha256=closed['sha256'],
                records=[closed, opened, receipt])
    timeline = tmp_path / 'timeline'
    timeline.write_text(json.dumps(page))
    assert main(['receipt', str(timeline)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['adjacent_links'] == 1 and result['reveal_verified'] and result['opening'] == 4
    assert result['posts_sha256'] == closed['posts_sha256'] and 'full_chain' in result['unverified']
    record.append(path, 'submission', dict(store='public-book', commitment='d' * 64, submitter='a' * 32),
                  written_utc=utc(end))
    assert main(['receipt', str(timeline), '--record', str(path)]) == 0
    checked = json.loads(capsys.readouterr().out)
    assert checked['through_line'] == 5 and checked['track_attempts'] == checked['alias_attempts'] == 1
    assert checked['unverified'] == ['wallet_signature', 'report', 'posts']
    full = ['receipt', str(timeline), '--record', str(path), '--posts', str(log), '--report', str(report)]
    assert main(full) == 0
    original = json.loads(capsys.readouterr().out)
    reply = tmp_path / 'reply'
    first = dict(ms=start - 1, posts_sha256=record.fingerprint(dict(posts, posts=posts['posts'][:1])))
    reply.write_text(json.dumps(first))
    assert main([*full, '--post-reply', str(reply)]) == 0
    replay = json.loads(capsys.readouterr().out)
    assert replay['verified_closes'] == len(bars) and replay['verified_posts'] == 2 and replay['through_line'] == 5
    assert replay['unverified'] == ['wallet_signature', 'post_signatures', 'arrival_times', 'market_data']
    assert 'matched_posts' not in original and replay == dict(original, matched_posts=1)
    payload, raw = report.read_bytes(), log.read_bytes()
    for wrong in (dict(first, ms=start), dict(first, ms=start - 2), dict(first, ms=float(start - 1)),
                  dict(first, posts_sha256=record.fingerprint(posts)), dict(first, extra=True)):
        with pytest.raises(record.RecordError, match='post reply'):
            record.verify_receipt(page, report=payload, posts=raw, post_reply=wrong)
    with pytest.raises(record.RecordError, match='both'):
        record.verify_receipt(page, post_reply=first)
    named = dict(json.loads(closed['line']), body={'interval': '4h', 'markets': posts['markets']})
    with pytest.raises(record.RecordError, match='trading flags'):
        record._replay_receipt(json.loads(opened['line']), named, payload, raw)
    for a, b in ((None, raw), (payload, None), (payload + b' ', raw), (payload, raw + b' ')):
        with pytest.raises(record.RecordError):
            record.verify_receipt(page, report=a, posts=b)
    for bad_log, change in ((dict(posts, opening=4.0), {}), (dict(posts, posts=[dict(ms=1, target=[0, 0])]), {}),
                            (dict(posts, posts=posts['posts'][1:]), {}),
                            (posts, {'bars': bars[:-1]}), (posts, {'posts_sha256': PROC}), (posts, {'curves': curves[::-1]})):
        raw = json.dumps(bad_log).encode()
        payload = json.dumps({**published, 'posts_sha256': record.sha256(raw), **change}).encode()
        line = dict(json.loads(closed['line']), posts_sha256=record.sha256(raw), report_sha256=record.sha256(payload))
        bad = item(json.dumps(line, sort_keys=True, separators=(',', ':')))
        with pytest.raises(record.RecordError):
            record.verify_receipt(dict(page, records=[bad, opened, receipt], chain_head_sha256=bad['sha256']),
                                  report=payload, posts=raw)
    data = path.read_bytes()
    newer = dict(page, chain_head_sha256=record.sha256(lines_of(path)[-1]))
    assert record.verify_receipt(newer, history=data)['alias_attempts'] == 2
    trial = [json.loads(item['line']) for item in (receipt, opened, closed)]
    key = record.sha256(b'x{"interval":"4h"}')
    copy = [dict(row, seq=row['seq'] + 4, commitment=key) for row in trial]
    copy[0]['submitter'] = 'b' * 32
    copy[-1].update(opening=copy[1]['seq'], salt=b'x'.hex())
    with pytest.raises(record.RecordError, match='already registered'):
        record.submission_counts(trial + copy)
    with pytest.raises(record.RecordError, match='published head'):
        record.verify_receipt(newer, history=data[:data.rfind(b'\n', 0, -1) + 1])
    other = item(receipt['line'].replace('a' * 32, 'f' * 32))
    with pytest.raises(record.RecordError, match='line 2 differs'):
        record.verify_receipt(dict(page, records=[closed, opened, other]), history=data)
    for change in ({'records': [closed, opened]}, {'page': True}, {'procedure': {}},
                   {'chain_head_sha256': opened['sha256']}, {'records': [closed, opened, dict(receipt, bound=1)]},
                   {'records': [closed, opened, dict(receipt, seq=2.0)]},
                   {'records': [dict(closed, line=closed['line'] + ' '), opened, receipt]}):
        with pytest.raises(record.RecordError):
            record.verify_receipt({**page, **change})
    for change in ({'salt': '00'}, {'opening': 4.0}, {'prev_sha256': PROC}, {'written_utc': '9999-01-01T00:00:00Z'},
                   {'seq': 8, 'prev_sha256': receipt['sha256']}, {'seq': 8, 'prev_sha256': opened['prev_sha256']}):
        altered = item(json.dumps({**json.loads(closed['line']), **change}, sort_keys=True, separators=(',', ':')))
        timeline.write_text(json.dumps(dict(page, records=[altered, opened, receipt], chain_head_sha256=altered['sha256'])))
        assert main(['receipt', str(timeline)]) == 1
        said = capsys.readouterr()
        assert not said.out and 'refused' in said.err and SALT.hex() not in said.err


def base(tmp_path):
    start, end = windows.opening(int(OPENED.timestamp() * 1000), BAR)
    return [('genesis', {'prior_groups': {STORE: 2}}, OPENED),
            ('register', {'procedure_hash': PROC}, OPENED),
            ('spend', {'store': STORE, 'procedure_hash': PROC}, OPENED),
            ('verdict', verdict_lines(tmp_path, 3), OPENED),
            ('window-open', {'procedure_hash': PROC, 'venue': STORE, 'replay_version': 2,
                             'start_ms': start, 'end_ms': end}, OPENED)]


def closed(tmp_path, *, drawdown=-10.0, demoted=False, verdict_seq=4, **close):
    lines = base(tmp_path)
    after = OPENED + timedelta(days=windows.FORWARD_DAYS + 1)
    if demoted:
        lines.append(('demotion', {'procedure_hash': PROC, 'window': 5, 'reasons': ['risk']}, after))
    lines.append(('window-close', {'window': 5, 'procedure_hash': PROC, 'verdict_seq': verdict_seq,
                                   'paper': {'return_pct': 3.0, 'drawdown_pct': drawdown},
                                   'testnet_return_pct': None, 'reasons': [], **close}, after))
    return lines


@pytest.fixture
def path(tmp_path):
    return write(tmp_path, closed(tmp_path))


def test_a_whole_record_checks(path, tmp_path):
    found = record.rows(path.read_bytes())
    assert [r['seq'] for r in found] == [1, 2, 3, 4, 5, 6]
    assert found[0]['prev_sha256'] is None
    assert found[1]['prev_sha256'] == record.sha256(path.read_bytes().split(b'\n')[0])
    seen = record.check(found, tmp_path / 'verdicts')
    assert seen == {'verdicts': 1, 'windows_open': 0, 'windows_closed': 1, 'neff': {STORE: 3}}


def definition_lines(tmp_path, definition=DEFINITION, digest=DEFINITION_HASH):
    line = verdict_lines(tmp_path, 1)
    line['procedure_hash'] = digest
    whole = json.loads((tmp_path / 'verdicts' / f'{line["verdict_sha256"]}.json').read_bytes())
    whole.update(procedure=copy.deepcopy(definition), procedure_hash=digest)
    line['verdict'] = {k: v for k, v in whole.items() if k not in record.SERIES}
    return [('genesis', {'prior_groups': {}}, OPENED),
            ('register', {'procedure_hash': digest, 'procedure': copy.deepcopy(definition)}, OPENED),
            ('spend', {'store': STORE, 'procedure_hash': digest}, OPENED),
            ('verdict', line, OPENED)], whole


def write_definition_record(tmp_path, lines, whole, *, body_definition=None):
    whole = {**whole, **lines[3][1]['verdict']}
    if body_definition is not None:
        whole['procedure'] = body_definition
    raw = json.dumps(whole, sort_keys=True).encode()
    digest = record.sha256(raw)
    (tmp_path / 'verdicts' / f'{digest}.json').write_bytes(raw)
    lines[3][1]['verdict_sha256'] = digest
    return write(tmp_path, lines)


@pytest.mark.parametrize('where', ['register', 'verdict'])
@pytest.mark.parametrize('with_bodies', [False, True])
def test_a_supplied_definition_cannot_describe_a_different_strategy(tmp_path, capsys, where, with_bodies):
    lines, whole = definition_lines(tmp_path)
    doc = lines[1][1] if where == 'register' else lines[3][1]['verdict']
    doc['procedure']['label'] = 'different example'
    path = write_definition_record(tmp_path, lines, whole)
    found = record.rows(path.read_bytes())
    assert len(found) == 4
    with pytest.raises(record.RecordError, match='procedure definition'):
        record.check(found, tmp_path / 'verdicts' if with_bodies else None)
    if with_bodies:
        assert main(['verify', str(path)]) == 1
        said = capsys.readouterr()
        assert said.out == '' and 'procedure definition' in said.err and 'Traceback' not in said.err


@pytest.mark.parametrize('ending', [b'\n', b'\r\n'])
def test_verify_head_preserves_the_exact_final_json_bytes(path, capsys, ending):
    prefix, last, _ = path.read_bytes().rsplit(b'\n', 2)
    last = json.dumps(json.loads(last), sort_keys=False, separators=(', ', ': ')).encode()
    path.write_bytes(prefix + b'\n' + last + ending)
    assert main(['verify', str(path)]) == 0
    said = capsys.readouterr()
    head = record.sha256(last + ending[:-1])
    assert shown_head(said.out) == head
    assert said.err == ''


@pytest.mark.parametrize('with_bodies', [False, True])
def test_negative_prior_trials_cannot_certify_a_spurious_s2_pass(tmp_path, with_bodies):
    line = verdict_lines(tmp_path, 1, excess=[-0.01] * 2 + [0.01] * 11)
    assert standard.sidak(2) < line['s2']['psr_p'] < standard.sidak(1)
    assert line['s2']['passes']
    lines = [('genesis', {'prior_groups': {STORE: 1, record.HYPERLIQUID_SPOT: -1}}, OPENED),
             ('register', {'procedure_hash': PROC}, OPENED),
             ('spend', {'store': STORE, 'procedure_hash': PROC}, OPENED),
             ('verdict', line, OPENED)]
    found = record.rows(write(tmp_path, lines).read_bytes())
    bodies = tmp_path / 'verdicts' if with_bodies else None
    with pytest.raises(record.RecordError, match='record 1: prior_groups'):
        record.check(found, bodies)
    lines[0] = ('genesis', {'prior_groups': {STORE: 1, record.HYPERLIQUID_SPOT: 0}}, OPENED)
    honest = record.rows(write(tmp_path, lines, 'honest.jsonl').read_bytes())
    with pytest.raises(record.RecordError, match='the store had tried 2 procedures'):
        record.check(honest, bodies)
    line['s2'].update(neff=2, cut=standard.sidak(2), passes=False)
    corrected = record.rows(write(tmp_path, lines, 'corrected.jsonl').read_bytes())
    assert not corrected[-1]['s2']['passes']
    assert record.check(corrected, bodies)['verdicts'] == 1


def test_a_flagship_row_is_chained_and_changes_no_count(tmp_path):
    """A flagship row names the strategy every hosted account trades. It is chained like any line and never changes
    a verdict, a count or a window (docs/record.md)."""
    lines = closed(tmp_path)
    lines.insert(5, ('flagship', {'procedure_hash': PROC, 'since_utc': utc(OPENED), 'reason': 'owner decision',
                                  'replaces': None}, OPENED))
    path = write(tmp_path, lines)
    found = record.rows(path.read_bytes())
    assert [r['kind'] for r in found][5] == 'flagship'  # after the window opens, before it closes
    assert record.check(found, tmp_path / 'verdicts') == {'verdicts': 1, 'windows_open': 0, 'windows_closed': 1,
                                                          'neff': {STORE: 3}}
    with pytest.raises(record.RecordError, match='out of sequence or its chain is broken'):
        record.rows(path.read_bytes().replace(b'owner decision', b'owner decided'))


def lines_of(path):
    return path.read_bytes().split(b'\n')[:-1]


def put(path, lines):
    path.write_bytes(b''.join(line + b'\n' for line in lines))


@pytest.mark.parametrize('change', [
    lambda ls: [ls[0], ls[1].replace(b'"seq":2', b'"seq":2,"x":1'), *ls[2:]],  # an edit
    lambda ls: [ls[0], *ls[2:]],                                             # a deletion
    lambda ls: [ls[0], ls[2], ls[1], *ls[3:]],                               # a swap
    lambda ls: [*ls[:2], ls[1], *ls[2:]],                                    # an insertion
])
def test_any_change_but_to_the_newest_line_breaks_the_chain(path, change):
    put(path, change(lines_of(path)))
    with pytest.raises(record.RecordError, match='out of sequence or its chain is broken'):
        record.rows(path.read_bytes())


def test_the_genesis_is_first_and_only_first(tmp_path):
    for seq in ('true', '1.0'):
        with pytest.raises(record.RecordError):
            record.rows(('{"kind":"genesis","seq":' + seq + '}\n').encode())
    with pytest.raises(record.RecordError):
        write(tmp_path, [('register', {'procedure_hash': PROC}, OPENED)])
    with pytest.raises(record.RecordError):
        write(tmp_path, [('genesis', {'prior_groups': {}}, OPENED), ('genesis', {'prior_groups': {}}, OPENED)], 'b.jsonl')


def rewritten(tmp_path, at: int, edit):
    """The base record with line ``at``'s body edited and the chain written again, as a forger would."""
    lines = base(tmp_path)
    kind, body, when = lines[at - 1]
    lines[at - 1] = (kind, edit(json.loads(json.dumps(body))), when)
    return record.rows(write(tmp_path, lines, 'forged.jsonl').read_bytes())


def loosened(body):
    body['s2'].update(neff=1, cut=standard.sidak(1))
    return body


@pytest.mark.parametrize('at, edit, match', [
    (4, loosened, 'judged at Neff 1'),
    (4, lambda b: {**b, 's2': {**b['s2'], 'passes': not b['s2']['passes']}}, 'S2 says'),
    (4, lambda b: {**b, 'r1': False}, 'R1 says False'),
    (3, lambda b: {**b, 'store': 'elsewhere'}, 'not counted'),
    (2, lambda b: {'procedure_hash': 'another'}, 'not registered'),
])
def test_a_rechained_forgery_still_breaks_the_standard(tmp_path, at, edit, match):
    with pytest.raises(record.RecordError, match=match):
        record.check(rewritten(tmp_path, at, edit), tmp_path / 'verdicts')


def test_a_verdict_body_must_match_its_line_and_its_p_value(path, tmp_path):
    found = record.rows(path.read_bytes())
    body = tmp_path / 'verdicts' / f'{found[3]["verdict_sha256"]}.json'
    whole = json.loads(body.read_bytes())
    whole['daily_excess']['0'] += 1.0
    body.write_bytes(json.dumps(whole, sort_keys=True).encode())
    with pytest.raises(record.RecordError, match='not the one it recorded'):
        record.check(found, tmp_path / 'verdicts')
    body.unlink()
    with pytest.raises(record.RecordError, match='missing'):
        record.check(found, tmp_path / 'verdicts')
    assert record.check(found)['verdicts'] == 1  # without the bodies, the line alone


@pytest.mark.parametrize('prefix', [b'"daily_book":{"0":99},"daily_book":{', b'"daily_book":{"0":99,'])
def test_a_rehashed_whole_verdict_cannot_repeat_a_series_or_day(tmp_path, capsys, prefix):
    lines = base(tmp_path)
    row = version_2_line(tmp_path, 3)
    bodies = tmp_path / 'verdicts'
    whole = (bodies / f'{row["verdict_sha256"]}.json').read_bytes()
    edited = whole.replace(b'"daily_book": {', prefix, 1)
    assert edited != whole and json.loads(edited) == json.loads(whole)
    row['verdict_sha256'] = record.sha256(edited)
    (bodies / f'{row["verdict_sha256"]}.json').write_bytes(edited)
    lines[3] = ('verdict', row, OPENED)
    path = write(tmp_path, lines)
    found = record.rows(path.read_bytes())
    assert record.check(found)['verdicts'] == 1
    with pytest.raises(record.RecordError, match='whole verdict.*unique keys'):
        record.check(found, bodies)
    assert main(['verify', str(path)]) == 1
    said = capsys.readouterr()
    assert not said.out and 'record 4' in said.err and 'unique keys' in said.err and 'Traceback' not in said.err


@pytest.mark.parametrize('version', [1, 2])
@pytest.mark.parametrize('with_bodies', [False, True])
def test_the_verdict_p_value_must_agree_with_its_s2_claim(tmp_path, version, with_bodies):
    lines = base(tmp_path)[:3]
    row = (verdict_lines if version == 1 else version_2_line)(tmp_path, 3)
    assert row['s2']['passes']
    bodies = tmp_path / 'verdicts'
    doc = json.loads((bodies / f'{row["verdict_sha256"]}.json').read_bytes())
    doc['s2']['psr_p'] = 0.75
    whole = json.dumps(doc, sort_keys=True).encode()
    row['verdict_sha256'] = record.sha256(whole)
    row['verdict'] = {k: v for k, v in doc.items() if k not in record.SERIES}
    (bodies / f'{row["verdict_sha256"]}.json').write_bytes(whole)
    found = record.rows(write(tmp_path, [*lines, ('verdict', row, OPENED)]).read_bytes())
    with pytest.raises(record.RecordError, match='p-value.*S2 claim'):
        record.check(found, bodies if with_bodies else None)


@pytest.mark.parametrize('venue', [STORE, 'binance'])
def test_a_procedure_cannot_open_overlapping_windows_on_any_store(tmp_path, venue):
    lines = base(tmp_path)
    first = lines[-1][1]
    lines.append(('window-open', {**first, 'venue': venue, 'start_ms': first['start_ms'] + BAR,
                                  'end_ms': first['end_ms'] + BAR}, OPENED + timedelta(hours=1)))
    with pytest.raises(record.RecordError, match='already has an open window'):
        record.check(record.rows(write(tmp_path, lines).read_bytes()))


def test_a_window_must_open_before_its_first_bar_and_run_its_days(tmp_path):
    lines = base(tmp_path)
    start = lines[4][1]['start_ms']
    lines[4] = ('window-open', {**lines[4][1], 'end_ms': start + windows.DAY_MS}, OPENED)
    with pytest.raises(record.RecordError, match='days long'):
        record.check(record.rows(write(tmp_path, lines, 'short.jsonl').read_bytes()))
    lines = base(tmp_path)
    late = datetime.fromtimestamp(start / 1000, tz=timezone.utc)
    lines[4] = (*lines[4][:2], late)
    with pytest.raises(record.RecordError, match='after its first bar'):
        record.check(record.rows(write(tmp_path, lines, 'late.jsonl').read_bytes()))


def test_a_window_is_never_read_early(tmp_path):
    lines = closed(tmp_path)
    lines[-1] = (*lines[-1][:2], OPENED + timedelta(days=windows.FORWARD_DAYS - 1))
    with pytest.raises(record.RecordError, match='before it ended'):
        record.check(record.rows(write(tmp_path, lines).read_bytes()))


@pytest.mark.parametrize('drawdown, demoted, ok', [(-10.0, False, True), (-25.0, True, True),
                                                   (-25.0, False, False), (-10.0, True, False)])
def test_a_window_withdraws_its_strategy_exactly_when_it_should(tmp_path, drawdown, demoted, ok):
    found = record.rows(write(tmp_path, closed(tmp_path, drawdown=drawdown, demoted=demoted)).read_bytes())
    if ok:
        record.check(found)
    else:
        with pytest.raises(record.RecordError, match='withdrawal does not follow'):
            record.check(found)


def test_a_window_is_scored_against_its_procedure_s_latest_verdict(tmp_path):
    with pytest.raises(record.RecordError, match='latest'):
        record.check(record.rows(write(tmp_path, closed(tmp_path, verdict_seq=None)).read_bytes()))


def registered_window(declared=None, version=2):
    procedure = copy.deepcopy(DEFINITION)
    procedure.update(grid=[{}], interval='4h')
    if declared is not None:
        procedure['replay'] = declared
    digest = record._procedure_hash(procedure)
    start, end = windows.opening(int(OPENED.timestamp() * 1000), BAR)
    opening = dict(procedure_hash=digest, venue=STORE, replay_version=version, start_ms=start, end_ms=end, cell={})
    return [('genesis', {'prior_groups': {}}, OPENED),
            ('register', {'procedure_hash': digest, 'procedure': procedure}, OPENED),
            ('window-open', opening, OPENED)]


def unscored(tmp_path, stalled):
    lines = registered_window()
    end, digest = lines[-1][1]['end_ms'], lines[-1][1]['procedure_hash']
    deadline = datetime.fromtimestamp(end / 1000, timezone.utc) + timedelta(days=windows.INPUT_GRACE_DAYS)
    lines.append(('window-unscored', {'window': 3, 'procedure_hash': digest, 'stalled_inputs': stalled(end)},
                  deadline))
    return record.rows(write(tmp_path, lines).read_bytes())


@pytest.mark.parametrize('stalled', [
    lambda end: {}, lambda end: {'': end - 1}, lambda end: {'a source': end}, lambda end: {'a source': 0},
    lambda end: {'a source': float(end - 1)}, lambda end: {'a source': True}, lambda end: ['a source'],
])
def test_an_unscored_window_needs_a_name_and_a_time_before_its_end(tmp_path, stalled):
    with pytest.raises(record.RecordError, match='stalled'):
        record.check(unscored(tmp_path, stalled))
