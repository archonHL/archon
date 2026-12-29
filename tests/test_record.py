import copy
import hashlib
import json
import math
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
SLEEVED = {'label': 'collection', 'value': 2, 'markets': [], 'gates': [],
           'sleeves': [{'name': 'first', 'procedure': DEFINITION}]}
SLEEVED_HASH = record.sha256(
    b'{"label":"collection","sleeves":[{"name":"first","procedure":'
    b'{"detail":{"gates":[],"lag":0,"markets":[]},"gates":[],"label":"example","markets":[],"value":2}}],"value":2}')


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


@pytest.mark.parametrize('commitment', ['', '0' * 63, '0' * 65, 'x' * 64, ' ' + '0' * 64, '0' * 64 + '\n'])
def test_reveal_requires_a_complete_hexadecimal_digest(commitment):
    with pytest.raises(record.RecordError, match='64 hexadecimal'):
        record.verify_reveal(commitment, SALT, CANONICAL)


def test_reveal_refuses_an_empty_salt_even_when_the_bare_hash_matches():
    with pytest.raises(record.RecordError, match='nonempty raw bytes'):
        record.verify_reveal(hashlib.sha256(CANONICAL).hexdigest(), b'', CANONICAL)


@pytest.mark.parametrize('body', [
    b'', b'[]', b'null', b'1', b'{"a":1,"a":2}', b'{"x":{"a":1,"a":2}}',
    b'{"x":NaN}', b'{"x":Infinity}', b'{"x":-Infinity}', b'{"x":1e400}', b'{"x":-1e400}',
    b'{"x":1}{"y":2}', b'\xff', b'{"x":',
])
def test_reveal_refuses_ambiguous_or_invalid_json_objects(body):
    with pytest.raises(record.RecordError, match='body must be'):
        record.verify_reveal(COMMITMENT, SALT, body)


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


@pytest.mark.parametrize('where', ['register', 'verdict'])
@pytest.mark.parametrize('definition', [None, False, [], 'another strategy'])
def test_a_present_definition_must_be_an_object(tmp_path, where, definition):
    lines, whole = definition_lines(tmp_path)
    doc = lines[1][1] if where == 'register' else lines[3][1]['verdict']
    doc['procedure'] = definition
    path = write_definition_record(tmp_path, lines, whole)
    with pytest.raises(record.RecordError, match='procedure definition'):
        record.check(record.rows(path.read_bytes()), tmp_path / 'verdicts')


@pytest.mark.parametrize('where', ['register', 'verdict'])
@pytest.mark.parametrize('change', ['nested strategy', 'unknown empty field', 'numeric type', 'nested literal'])
def test_definition_identity_keeps_nested_values_and_unknown_fields(tmp_path, where, change):
    lines, whole = definition_lines(tmp_path, SLEEVED, SLEEVED_HASH)
    doc = (lines[1][1] if where == 'register' else lines[3][1]['verdict'])['procedure']
    if change == 'nested strategy':
        doc['sleeves'][0]['procedure']['label'] = 'different example'
    elif change == 'unknown empty field':
        doc['future_field'] = []
    elif change == 'numeric type':
        doc['value'] = 2.0
    else:
        doc['sleeves'][0]['procedure']['detail']['lag'] = 0.0
    path = write_definition_record(tmp_path, lines, whole)
    with pytest.raises(record.RecordError, match='procedure definition'):
        record.check(record.rows(path.read_bytes()), tmp_path / 'verdicts')


@pytest.mark.parametrize('included', ['neither', 'register', 'verdict', 'both'])
def test_omitted_definitions_remain_valid_and_supplied_definitions_are_checked(tmp_path, included):
    lines, whole = definition_lines(tmp_path)
    if included not in ('register', 'both'):
        lines[1][1].pop('procedure')
    if included not in ('verdict', 'both'):
        lines[3][1]['verdict'].pop('procedure')
        whole.pop('procedure')
    path = write_definition_record(tmp_path, lines, whole)
    assert record.check(record.rows(path.read_bytes()), tmp_path / 'verdicts')['verdicts'] == 1


@pytest.mark.parametrize('style', ['canonical', 'omitted', 'expanded'])
def test_equivalent_nested_producer_definitions_keep_the_same_identity(tmp_path, style):
    lines, whole = definition_lines(tmp_path, SLEEVED, SLEEVED_HASH)
    for procedure in (lines[1][1]['procedure'], lines[3][1]['verdict']['procedure']):
        for doc in (procedure, procedure['sleeves'][0]['procedure']):
            if style == 'omitted':
                doc.pop('markets')
                doc.pop('gates')
            elif style == 'expanded':
                for key, value in {'liquid': {}, 'lag': 0, 'shorts': {}, 'sleeves': [],
                                   'classes': [], 'store': '', 'tranches': 0, 'costs': 0, 'replay': 0}.items():
                    doc.setdefault(key, value)
    path = write_definition_record(tmp_path, lines, whole)
    found = record.rows(path.read_bytes())
    before = copy.deepcopy(found)
    assert record.check(found, tmp_path / 'verdicts')['verdicts'] == 1
    assert found == before


@pytest.mark.parametrize('where', ['register', 'verdict'])
@pytest.mark.parametrize('field,value', [('markets', False), ('gates', None), ('liquid', []), ('lag', False),
                                        ('shorts', []), ('sleeves', {}), ('classes', None), ('store', []),
                                        ('tranches', 0.0), ('costs', False), ('replay', False)])
def test_wrong_typed_empty_fields_cannot_disappear_from_a_supplied_definition(tmp_path, where, field, value):
    lines, whole = definition_lines(tmp_path)
    doc = (lines[1][1] if where == 'register' else lines[3][1]['verdict'])['procedure']
    doc[field] = value
    path = write_definition_record(tmp_path, lines, whole)
    with pytest.raises(record.RecordError, match='procedure definition'):
        record.check(record.rows(path.read_bytes()), tmp_path / 'verdicts')


@pytest.mark.parametrize('lag', [0, 0.0, -0.0])
def test_the_writers_numeric_zero_lag_keeps_its_identity(tmp_path, lag):
    lines, whole = definition_lines(tmp_path, SLEEVED, SLEEVED_HASH)
    for doc in (lines[1][1]['procedure'], lines[3][1]['verdict']['procedure']):
        doc['lag'] = doc['sleeves'][0]['procedure']['lag'] = lag
    path = write_definition_record(tmp_path, lines, whole)
    assert record.check(record.rows(path.read_bytes()), tmp_path / 'verdicts')['verdicts'] == 1


@pytest.mark.parametrize('field,original,changed', [('value', 2, 2.0), ('lag', 0, False), ('tranches', 0, False)])
def test_whole_verdict_definition_has_its_own_identity_even_when_python_values_compare_equal(
        tmp_path, capsys, field, original, changed):
    lines, whole = definition_lines(tmp_path)
    summary = lines[3][1]['verdict']['procedure']
    summary[field] = original
    different = copy.deepcopy(summary)
    different[field] = changed
    assert summary == different and json.dumps(summary) != json.dumps(different)
    path = write_definition_record(tmp_path, lines, whole, body_definition=different)
    found = record.rows(path.read_bytes())
    assert record.check(found)['verdicts'] == 1  # The record's own supplied definition is still valid.
    with pytest.raises(record.RecordError, match='procedure definition'):
        record.check(found, tmp_path / 'verdicts')
    assert main(['verify', str(path)]) == 1
    said = capsys.readouterr()
    assert said.out == '' and 'procedure definition' in said.err and 'Traceback' not in said.err


@pytest.mark.parametrize('change', ['append', 'invalid', 'replace', 'remove'])
def test_verify_reports_only_the_snapshot_it_checked(path, tmp_path, monkeypatch, capsys, change):
    before = path.read_bytes()
    check = record.check

    def after_check(found, bodies):
        seen = check(found, bodies)
        if change == 'append':
            record.append(path, 'register', {'procedure_hash': record.sha256(b'another procedure')},
                          written_utc=utc(OPENED))
        elif change == 'invalid':
            record.append(path, 'spend', {'store': STORE, 'procedure_hash': PROC}, written_utc=utc(OPENED))
        elif change == 'replace':
            replacement = write(tmp_path, [('genesis', {'prior_groups': {}}, OPENED)], 'replacement.jsonl')
            replacement.replace(path)
        else:
            path.unlink()
        return seen

    with monkeypatch.context() as patch:
        patch.setattr(record, 'check', after_check)
        assert main(['verify', str(path)]) == 0
    said = capsys.readouterr()
    head = record.sha256(before.split(b'\n')[-2])
    words = ' '.join(said.out.split())
    assert shown_head(said.out) == head and 'Chain 6 lines' in words
    assert 'Verdicts 1 as the rules say' in words and 'p-value recomputed' in words
    assert 'Windows 1 closed as opened, 0 open' in words
    assert f'{STORE} 3 p below {standard.sidak(3):.6f}' in words
    assert said.err == ''

    if change in ('invalid', 'remove'):
        assert main(['verify', str(path)]) == (1 if change == 'invalid' else 2)
        later = capsys.readouterr()
        assert later.out == '' and ('counted there already' if change == 'invalid' else 'no such file') in later.err
    else:
        later_bytes = path.read_bytes()
        assert main(['verify', str(path)]) == 0
        later = capsys.readouterr()
        count = 7 if change == 'append' else 1
        later_head = record.sha256(later_bytes.split(b'\n')[-2])
        assert shown_head(later.out) == later_head and f'{count} line' in later.out
        assert later_head != head and later.err == ''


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


@pytest.mark.parametrize('contents', [b'', b'{"seq":1}'])
def test_verify_prints_no_head_for_an_empty_or_incomplete_snapshot(tmp_path, capsys, contents):
    path = tmp_path / 'record.jsonl'
    path.write_bytes(contents)
    assert main(['verify', str(path)]) == 1
    said = capsys.readouterr()
    assert said.out == '' and 'refused' in said.err


@pytest.mark.parametrize('prior', [
    None, [], [[STORE, 2]], 2, '2',
    {STORE: -1}, {STORE: True}, {STORE: False}, {STORE: 1.0}, {STORE: 0.5},
    {STORE: '1'}, {STORE: None}, {STORE: []}, {'another': -1},
])
def test_prior_counts_must_be_nonnegative_json_integers(tmp_path, prior):
    path = write(tmp_path, [('genesis', {'prior_groups': prior}, OPENED)])
    with pytest.raises(record.RecordError, match='record 1: prior_groups'):
        record.check(record.rows(path.read_bytes()))


def test_a_genesis_must_state_its_prior_counts(tmp_path):
    path = write(tmp_path, [('genesis', {}, OPENED)])
    with pytest.raises(record.RecordError, match='record 1: prior_groups'):
        record.check(record.rows(path.read_bytes()))


@pytest.mark.parametrize('prior,neff', [
    ({}, {}),
    ({STORE: 0}, {STORE: 0}),
    ({STORE: 1, record.HYPERLIQUID_SPOT: 2, 'another': 4},
     {STORE: 3, record.HYPERLIQUID_SPOT: 3, 'another': 4}),
])
def test_empty_zero_and_positive_prior_counts_remain_valid(tmp_path, prior, neff):
    path = write(tmp_path, [('genesis', {'prior_groups': prior}, OPENED)])
    assert record.check(record.rows(path.read_bytes()))['neff'] == neff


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


@pytest.mark.parametrize('missing_first_predecessor', [False, True])
def test_flagship_history_allows_returning_to_an_earlier_registered_procedure(tmp_path, missing_first_predecessor):
    lines = closed(tmp_path)
    original = record.check(record.rows(write(tmp_path, lines, 'before.jsonl').read_bytes()), tmp_path / 'verdicts')
    second, third = record.sha256(b'second procedure'), record.sha256(b'third procedure')
    when = OPENED + timedelta(days=windows.FORWARD_DAYS + 2)
    lines.extend(('register', {'procedure_hash': h}, when) for h in (second, third))
    previous = None
    for target in (PROC, second, third, PROC):
        body = {'procedure_hash': target, 'replaces': previous, 'reason': 'owner decision',
                'since_utc': utc(OPENED - timedelta(days=100)) if previous is None else utc(when)}
        if previous is None and missing_first_predecessor:
            body.pop('replaces')
        lines.append(('flagship', body, when))
        previous = target
        when += timedelta(minutes=1)
    found = record.rows(write(tmp_path, lines).read_bytes())
    assert record.check(found, tmp_path / 'verdicts') == original
    assert found[-1]['procedure_hash'] == PROC


@pytest.mark.parametrize('mistake', [
    'first predecessor', 'first unregistered', 'missing target', 'unhashable target',
    'later unregistered', 'wrong predecessor', 'missing predecessor', 'repeat', 'registered afterward',
])
def test_flagship_history_refuses_a_broken_transition_even_when_the_hash_chain_links(tmp_path, capsys, mistake):
    lines = closed(tmp_path)
    second, third = record.sha256(b'second procedure'), record.sha256(b'third procedure')
    unknown = record.sha256(b'unregistered procedure')
    when = OPENED + timedelta(days=windows.FORWARD_DAYS + 2)
    if mistake != 'registered afterward':
        lines.append(('register', {'procedure_hash': second}, when))
    lines.append(('register', {'procedure_hash': third}, when))
    first = {'procedure_hash': PROC, 'replaces': None, 'reason': 'owner decision', 'since_utc': utc(when)}
    next_ = {**first, 'procedure_hash': third, 'replaces': PROC}
    if mistake == 'first predecessor':
        first['replaces'] = second
    elif mistake == 'first unregistered':
        first['procedure_hash'] = unknown
    elif mistake == 'missing target':
        first.pop('procedure_hash')
    elif mistake == 'unhashable target':
        first['procedure_hash'] = []
    elif mistake == 'later unregistered':
        next_['procedure_hash'] = unknown
    elif mistake == 'wrong predecessor':
        next_['replaces'] = second
    elif mistake == 'missing predecessor':
        next_.pop('replaces')
    elif mistake == 'repeat':
        next_['procedure_hash'] = PROC
    else:
        next_['procedure_hash'] = second
    lines.extend([('flagship', first, when), ('flagship', next_, when + timedelta(minutes=1))])
    if mistake == 'registered afterward':
        lines.append(('register', {'procedure_hash': second}, when + timedelta(minutes=2)))
    path = write(tmp_path, lines)
    found = record.rows(path.read_bytes())
    assert len(found) == len(lines)  # Every line and hash link is intact.
    with pytest.raises(record.RecordError, match='flagship'):
        record.check(found, tmp_path / 'verdicts')
    assert main(['verify', str(path)]) == 1
    said = capsys.readouterr()
    assert said.out == '' and 'flagship' in said.err and 'Traceback' not in said.err


def test_lines_are_canonical_json(path):
    for line in path.read_bytes().splitlines():
        assert line == json.dumps(json.loads(line), sort_keys=True, separators=(',', ':')).encode()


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


def test_a_cut_off_line_or_an_unknown_kind_fails(path, tmp_path):
    data = path.read_bytes()
    with pytest.raises(record.RecordError, match='not a whole record'):
        record.rows(data[:-1])
    with pytest.raises(record.RecordError, match='not a record'):
        record.rows(data + b'{"seq": 7\n')
    with pytest.raises(record.RecordError):
        record.append(path, 'promotion', {}, written_utc=utc(OPENED))


def test_no_write_after_tampering_and_no_body_sets_the_chain(path):
    put(path, [lines_of(path)[0], lines_of(path)[1].replace(PROC.encode(), b'0' * 64), *lines_of(path)[2:]])
    with pytest.raises(record.RecordError):
        record.append(path, 'register', {'procedure_hash': 'x'}, written_utc=utc(OPENED))
    with pytest.raises(record.RecordError, match='cannot set'):
        record.append(path.with_name('new.jsonl'), 'genesis', {'seq': 9}, written_utc=utc(OPENED))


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


def test_the_rounding_rule_does_not_change_a_historical_log_regression():
    rng = random.Random(42)
    btc = {str(i): rng.gauss(0, .04) for i in range(100)}
    spx = {day: rng.gauss(0, .01) for day in btc}
    cash = standard.CASH_DAY
    book = {d: cash + .001 + .5 * (btc[d] - cash) + .2 * (spx[d] - cash) + 1e-13 * (-1) ** int(d) for d in btc}
    assert record.s2_p({'standard_version': 2, 'daily_book': book, 'daily_btc': btc, 'daily_spx': spx}) == 0.


def test_the_same_daily_mix_passes_only_under_the_old_log_rule():
    rng = random.Random(3048)
    btc = {str(i): rng.gauss(0, 0.04) for i in range(721)}
    spx = {day: rng.gauss(0, 0.012) if int(day) % 7 < 5 else 0.0 for day in btc}
    book = {day: math.log(0.6 * math.exp(btc[day]) + 0.25 * math.exp(spx[day]) + 0.15 * math.exp(standard.CASH_DAY))
            for day in btc}
    series = {'daily_book': book, 'daily_btc': btc, 'daily_spx': spx}
    assert record.s2_p(dict(series, standard_version=2)) < standard.sidak(1000)
    assert record.s2_p(dict(series, standard_version=3)) == 1.0


def test_a_verdict_since_2026_11_21_is_checked_on_its_mix_and_alpha(tmp_path):
    lines = base(tmp_path)[:3]
    found = record.rows(write(tmp_path, [*lines, ('verdict', version_2_line(tmp_path, 3), OPENED)]).read_bytes())
    assert found[3]['r1'] and found[3]['s2']['passes'] and record.check(found, tmp_path / 'verdicts')['verdicts'] == 1
    # A Bitcoin series short of a day gives no alpha, so a line that claims one is refused.
    short = record.rows(write(tmp_path, [*lines, ('verdict', version_2_line(tmp_path, 3, btc_days=499), OPENED)],
                              name='short.jsonl').read_bytes())
    with pytest.raises(record.RecordError, match='do not give the S2 p-value'):
        record.check(short, tmp_path / 'verdicts')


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


@pytest.mark.parametrize('claim', ['procedure_hash', 'venue', 'r1'])
@pytest.mark.parametrize('with_bodies', [False, True])
def test_a_verdict_cannot_contradict_its_recorded_identity(tmp_path, claim, with_bodies):
    lines = base(tmp_path)[:3]
    row = version_2_line(tmp_path, 3)
    bodies = tmp_path / 'verdicts'
    doc = json.loads((bodies / f'{row["verdict_sha256"]}.json').read_bytes())
    if claim == 'venue':
        doc['store'] = {'venue': 'binance'}
    else:
        doc[claim] = record.sha256(b'another procedure') if claim == 'procedure_hash' else not row['r1']
    whole = json.dumps(doc, sort_keys=True).encode()
    row['verdict_sha256'] = record.sha256(whole)
    row['verdict'] = {k: v for k, v in doc.items() if k not in record.SERIES}
    (bodies / f'{row["verdict_sha256"]}.json').write_bytes(whole)
    found = record.rows(write(tmp_path, [*lines, ('verdict', row, OPENED)]).read_bytes())
    with pytest.raises(record.RecordError, match=claim):
        record.check(found, bodies if with_bodies else None)


@pytest.mark.parametrize('binding,expected', [
    ({'replay_version': 1}, 1), ({'replay_version': 2}, 2), ({'standard_version': 1}, 1),
    ({'standard_version': 1, 'replay_version': 2}, 2), ({'replay_version': 5}, 5),
])
def test_a_closed_window_keeps_its_recorded_replay(tmp_path, binding, expected):
    lines = closed(tmp_path)
    opening = lines[4][1]
    del opening['replay_version']
    opening.update(binding)
    found = record.rows(write(tmp_path, lines).read_bytes())
    assert windows.bound(found[4]) == expected
    assert record.check(found)['windows_closed'] == 1


@pytest.mark.parametrize('binding', [
    {}, {'standard_version': 2}, {'standard_version': True}, {'standard_version': 1.0},
    {'replay_version': 0}, {'replay_version': 99}, {'replay_version': True}, {'replay_version': 2.0},
    {'replay_version': '2'}, {'replay_version': None, 'standard_version': 1},
])
def test_a_rewritten_chain_cannot_use_an_unsupported_replay(tmp_path, capsys, binding):
    lines = closed(tmp_path)
    opening = lines[4][1]
    del opening['replay_version']
    opening.update(binding)
    path = write(tmp_path, lines)
    assert len(record.rows(path.read_bytes())) == len(lines)
    assert main(['verify', str(path)]) == 1
    said = capsys.readouterr()
    assert not said.out and 'record 5' in said.err and 'window replay' in said.err


@pytest.mark.parametrize('declared, version, valid', [
    (None, 1, True), (None, 2, True), (None, 5, False),
    (5, 1, False), (5, 2, False), (5, 5, True), (5.0, 5, False),
])
def test_the_window_matches_the_registered_replay(tmp_path, declared, version, valid):
    rows = record.rows(write(tmp_path, registered_window(declared, version)).read_bytes())
    if valid:
        assert record.check(rows)['windows_open'] == 1
    else:
        with pytest.raises(record.RecordError, match='window replay'):
            record.check(rows)


def test_an_opening_cannot_supply_two_replay_numbers(tmp_path):
    data = write(tmp_path, base(tmp_path)).read_bytes()
    edited = data.replace(b'"replay_version":2', b'"replay_version":99,"replay_version":2')
    with pytest.raises(record.RecordError, match='line 5'):
        record.rows(edited)


@pytest.mark.parametrize('venue', [STORE, 'binance'])
def test_a_procedure_cannot_open_overlapping_windows_on_any_store(tmp_path, venue):
    lines = base(tmp_path)
    first = lines[-1][1]
    lines.append(('window-open', {**first, 'venue': venue, 'start_ms': first['start_ms'] + BAR,
                                  'end_ms': first['end_ms'] + BAR}, OPENED + timedelta(hours=1)))
    with pytest.raises(record.RecordError, match='already has an open window'):
        record.check(record.rows(write(tmp_path, lines).read_bytes()))


def test_a_procedure_can_open_its_next_window_after_its_previous_close(tmp_path):
    lines = closed(tmp_path)
    when = lines[-1][2] + timedelta(hours=1)
    start, end = windows.opening(int(when.timestamp() * 1000), BAR)
    lines.append(('window-open', {'procedure_hash': PROC, 'venue': STORE, 'replay_version': 2,
                                  'start_ms': start, 'end_ms': end}, when))
    seen = record.check(record.rows(write(tmp_path, lines).read_bytes()), tmp_path / 'verdicts')
    assert seen['windows_open'] == seen['windows_closed'] == 1


@pytest.mark.parametrize('venue', [STORE, 'binance'])
def test_a_closed_window_cannot_be_reopened_as_a_backdated_overlapping_trial(tmp_path, venue):
    lines = closed(tmp_path)
    first = lines[4][1]
    lines.append(('window-open', {**first, 'venue': venue, 'start_ms': first['start_ms'] + BAR,
                                  'end_ms': first['end_ms'] + BAR}, OPENED + timedelta(hours=1)))
    with pytest.raises(record.RecordError, match='after its previous close was recorded'):
        record.check(record.rows(write(tmp_path, lines).read_bytes()), tmp_path / 'verdicts')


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


@pytest.mark.parametrize('field', ['start_utc', 'end_utc', 'first_close_utc', 'last_close_utc'])
@pytest.mark.parametrize('change', ['different instant', 'fractional millisecond', 'submicrosecond',
                                   'fractional offset', 'empty fraction', 'empty comma fraction',
                                   'repeated fraction', 'repeated offset fraction',
                                   'fractional minute', 'fractional offset minute',
                                   'invalid offset minute', 'invalid offset second', 'naive', 'invalid'])
def test_supplied_window_dates_must_match_the_exact_recorded_instants(tmp_path, capsys, field, change):
    lines = closed(tmp_path)
    opening, closing = lines[4][1], lines[-1][1]
    stamp = opening['start_ms' if field in ('start_utc', 'first_close_utc') else 'end_ms']
    when = datetime.fromtimestamp(stamp / 1000, timezone.utc)
    if change == 'different instant':
        value = (when + timedelta(hours=1)).isoformat()
    elif change == 'fractional millisecond':
        value = (when + timedelta(microseconds=1)).isoformat()
    elif change == 'submicrosecond':
        value = when.strftime('%Y-%m-%dT%H:%M:%S') + '.0000001Z'
    elif change == 'fractional offset':
        value = when.strftime('%Y-%m-%dT%H:%M:%S') + '+00:00:00.5'
    elif change in ('empty fraction', 'empty comma fraction'):
        value = when.strftime('%Y-%m-%dT%H:%M:%S') + ('.' if change == 'empty fraction' else ',') + '+00:00'
    elif change == 'fractional minute':
        value = when.strftime('%Y-%m-%dT%H:%M') + '.5+00:00:00.5'
    elif change == 'fractional offset minute':
        value = when.strftime('%Y-%m-%dT%H:%M:%S') + '.5+00:00.5'
    elif change in ('repeated fraction', 'repeated offset fraction'):
        suffix = '.0.0Z' if change == 'repeated fraction' else '+00:00:00.0.0'
        value = when.strftime('%Y-%m-%dT%H:%M:%S') + suffix
    elif change in ('invalid offset minute', 'invalid offset second'):
        delta = timedelta(hours=1) if change == 'invalid offset minute' else timedelta(minutes=1)
        offset = '+00:60' if change == 'invalid offset minute' else '+00:00:60'
        value = (when + delta).strftime('%Y-%m-%dT%H:%M:%S') + offset
    elif change == 'naive':
        value = when.replace(tzinfo=None).isoformat()
    else:
        value = None
    (closing['paper'] if field.endswith('close_utc') else opening)[field] = value
    path = write(tmp_path, lines)
    with pytest.raises(record.RecordError, match='window|replay'):
        record.check(record.rows(path.read_bytes()), tmp_path / 'verdicts')
    assert main(['verify', str(path)]) == 1
    said = capsys.readouterr()
    assert said.out == '' and 'Traceback' not in said.err


@pytest.mark.parametrize('format_', ['ordinary offset', 'compact offset', 'hour offset', 'long zeroes',
                                    'fractional offset', 'fine offset', 'negative fractional offset',
                                    'basic date', 'week date', 'dot separator'])
def test_supplied_window_dates_accept_equivalent_aware_formats(tmp_path, format_):
    lines = closed(tmp_path)
    opening, closing = lines[4][1], lines[-1][1]
    supported = True
    for edge, field in [('start', 'first_close_utc'), ('end', 'last_close_utc')]:
        when = datetime.fromtimestamp(opening[edge + '_ms'] / 1000, timezone.utc)
        if format_ == 'ordinary offset':
            opening[edge + '_utc'] = when.astimezone(timezone(timedelta(hours=2))).isoformat()
            closing['paper'][field] = when.isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        elif format_ in ('compact offset', 'hour offset'):
            other = when.astimezone(timezone(timedelta(hours=-4)))
            offset = other.strftime('%z') if format_ == 'compact offset' else '-04'
            opening[edge + '_utc'] = closing['paper'][field] = other.strftime('%Y-%m-%dT%H:%M:%S') + offset
        elif format_ in ('basic date', 'week date', 'dot separator'):
            pattern = {'basic date': '%Y%m%dT%H%M%S+0000', 'week date': '%G-W%V-%uT%H:%M:%SZ',
                       'dot separator': '%Y-%m-%d.%H:%M:%SZ'}[format_]
            opening[edge + '_utc'] = closing['paper'][field] = when.strftime(pattern)
        else:
            if format_ == 'negative fractional offset':
                when -= timedelta(seconds=1)
            suffix = {'long zeroes': '.000000000000Z', 'fractional offset': '.5+00:00:00.5',
                      'fine offset': '.0000001+00:00:00.0000001',
                      'negative fractional offset': ',75-00:00:00,25'}[format_]
            opening[edge + '_utc'] = closing['paper'][field] = when.strftime('%Y-%m-%dT%H:%M:%S') + suffix
            continue  # Fractional precision is independent of the runtime's ISO parser.
        try:
            datetime.fromisoformat(opening[edge + '_utc'].replace('Z', '+00:00'))
        except ValueError:
            supported = False
    found = record.rows(write(tmp_path, lines).read_bytes())
    if supported:
        assert record.check(found, tmp_path / 'verdicts')['windows_closed'] == 1
    else:
        with pytest.raises(record.RecordError):
            record.check(found, tmp_path / 'verdicts')


def test_timestamp_padding_is_independent_of_integer_and_decimal_runtime_limits(tmp_path):
    import sys
    from decimal import localcontext

    lines = closed(tmp_path)
    opening = lines[4][1]
    when = datetime.fromtimestamp(opening['end_ms'] / 1000, timezone.utc)
    stamp = when.strftime('%Y-%m-%dT%H:%M:%S')
    fraction = '123' + '0' * 4301 + '1'
    opening['end_utc'] = f'{stamp}.{fraction}+00:00:00.{fraction}'
    lines[-1][1]['paper']['last_close_utc'] = stamp + '.' + '0' * 4301 + 'Z'
    found = record.rows(write(tmp_path, lines).read_bytes())
    set_limit = getattr(sys, 'set_int_max_str_digits', None)
    limit = sys.get_int_max_str_digits() if set_limit else None
    try:
        if set_limit:
            set_limit(640)
        with localcontext() as context:
            context.prec = 2
            assert record.check(found, tmp_path / 'verdicts')['windows_closed'] == 1
            found[4]['end_utc'] += '1'
            with pytest.raises(record.RecordError, match='window boundary'):
                record.check(found, tmp_path / 'verdicts')
    finally:
        if set_limit:
            set_limit(limit)


@pytest.mark.parametrize('value', [False, 0.25, 0.0002])
def test_window_boundaries_must_be_integer_milliseconds(tmp_path, value):
    lines = closed(tmp_path)
    opening = lines[4][1]
    for edge in ('start', 'end'):
        stamp = opening[edge + '_ms']
        opening[edge + '_utc'] = datetime.fromtimestamp(stamp / 1000, timezone.utc).isoformat()
        opening[edge + '_ms'] = value if value is False else stamp + value
    with pytest.raises(record.RecordError, match='integer milliseconds'):
        record.check(record.rows(write(tmp_path, lines).read_bytes()))


@pytest.mark.parametrize('field', ['bars', 'markets'])
@pytest.mark.parametrize('value', [True, False, 0, -1, 1.0, '1', None, [], {}])
def test_scored_window_replay_counts_must_be_positive_integers_when_supplied(tmp_path, capsys, field, value):
    lines = closed(tmp_path)
    lines[-1][1]['paper'][field] = value
    path = write(tmp_path, lines)
    with pytest.raises(record.RecordError, match=f'replay {field} must be a positive integer'):
        record.check(record.rows(path.read_bytes()), tmp_path / 'verdicts')
    assert main(['verify', str(path)]) == 1
    said = capsys.readouterr()
    assert said.out == '' and f'replay {field}' in said.err and 'Traceback' not in said.err


@pytest.mark.parametrize('counts', [{}, {'markets': 1}, {'bars': 1}, {'markets': 5, 'bars': 1},
                                  {'markets': 5, 'bars': 300}])
def test_compact_and_sparse_scored_windows_keep_independent_optional_counts(tmp_path, capsys, counts):
    lines = closed(tmp_path)
    lines[-1][1]['paper'].update(counts)
    path = write(tmp_path, lines)
    assert record.check(record.rows(path.read_bytes()), tmp_path / 'verdicts')['windows_closed'] == 1
    assert main(['verify', str(path)]) == 0
    said = capsys.readouterr()
    assert '1 closed as opened' in said.out and said.err == ''


BAD_FIGURES = [None, False, True, '0', [], {}, float('nan'), float('inf'), -float('inf'), 10**400]
BAD_FIGURE_IDS = ['null', 'false', 'true', 'string', 'array', 'object', 'nan', 'infinity', 'negative-infinity', 'huge']


@pytest.mark.parametrize('field', ['return_pct', 'drawdown_pct', 'hold_return_pct', 'hold_drawdown_pct', 'fee_bps'])
@pytest.mark.parametrize('value', BAD_FIGURES, ids=BAD_FIGURE_IDS)
def test_scored_window_figures_are_finite_numbers(tmp_path, capsys, field, value):
    lines = closed(tmp_path)
    lines[-1][1]['paper'][field] = value
    path = write(tmp_path, lines)
    with pytest.raises(record.RecordError, match=f'replay {field} must be a finite number'):
        record.check(record.rows(path.read_bytes()), tmp_path / 'verdicts')
    assert main(['verify', str(path)]) == 1
    said = capsys.readouterr()
    assert said.out == '' and f'replay {field}' in said.err and 'Traceback' not in said.err


@pytest.mark.parametrize('field', ['return_pct', 'drawdown_pct'])
def test_scored_window_figures_require_both_replay_results(tmp_path, field):
    lines = closed(tmp_path)
    lines[-1][1]['paper'].pop(field)
    with pytest.raises(record.RecordError, match=f'replay {field} must be a finite number'):
        record.check(record.rows(write(tmp_path, lines).read_bytes()))


@pytest.mark.parametrize('paper', [None, [], False, ''])
def test_scored_window_figures_need_a_replay_object(tmp_path, capsys, paper):
    lines = closed(tmp_path)
    lines[-1][1]['paper'] = paper
    path = write(tmp_path, lines)
    with pytest.raises(record.RecordError, match='replay figures must be an object'):
        record.check(record.rows(path.read_bytes()))
    assert main(['verify', str(path)]) == 1
    assert 'replay figures must be an object' in capsys.readouterr().err


@pytest.mark.parametrize('field', ['testnet_return_pct', 'parity_return_pct'])
@pytest.mark.parametrize('value', BAD_FIGURES[1:], ids=BAD_FIGURE_IDS[1:])
def test_scored_window_figures_reject_invalid_supplied_hosted_returns(tmp_path, capsys, field, value):
    lines = closed(tmp_path)
    # A raw return is still a reported figure when adjusted parity is explicitly unavailable.
    lines[-1][1].update(parity_return_pct=None)
    lines[-1][1][field] = value
    path = write(tmp_path, lines)
    with pytest.raises(record.RecordError, match=f'{field} must be a finite number'):
        record.check(record.rows(path.read_bytes()))
    assert main(['verify', str(path)]) == 1
    said = capsys.readouterr()
    assert said.out == '' and field in said.err and 'Traceback' not in said.err


@pytest.mark.parametrize('hosted', [{}, {'testnet_return_pct': None}, {'testnet_return_pct': 900},
                                    {'testnet_return_pct': -90, 'parity_return_pct': -90}])
def test_scored_window_figures_withdraw_on_no_hosted_return(tmp_path, hosted):
    lines = closed(tmp_path)
    lines[-1][1].pop('testnet_return_pct')
    lines[-1][1].update(hosted)
    assert record.check(record.rows(write(tmp_path, lines).read_bytes()))['windows_closed'] == 1
    (tmp_path / 'withdrawn').mkdir()
    lines = closed(tmp_path / 'withdrawn', demoted=True)
    lines[-1][1].update(hosted)
    with pytest.raises(record.RecordError, match='withdrawal does not follow'):
        record.check(record.rows(write(tmp_path / 'withdrawn', lines).read_bytes()))


@pytest.mark.parametrize('zero', [0, 0.0])
def test_scored_window_figures_accept_real_zero_and_optional_comparisons(tmp_path, zero):
    lines = closed(tmp_path)
    lines[-1][1]['paper'] = dict.fromkeys(
        ('return_pct', 'drawdown_pct', 'hold_return_pct', 'hold_drawdown_pct', 'fee_bps'), zero)
    assert record.check(record.rows(write(tmp_path, lines).read_bytes()))['windows_closed'] == 1


@pytest.mark.parametrize('value', BAD_FIGURES, ids=BAD_FIGURE_IDS)
def test_scored_window_figures_need_a_numeric_referenced_stress_drawdown_even_after_failed_r1(tmp_path, capsys, value):
    lines = closed(tmp_path)
    judged = lines[3][1]
    judged['r1'] = False
    judged['verdict']['levels'][str(standard.FEE_BPS)]['return_pct'] = 20.0
    judged['verdict']['levels'][str(standard.STRESS_FEE_BPS)]['drawdown_pct'] = value
    bodies = tmp_path / 'verdicts'
    whole = json.loads((bodies / f'{judged["verdict_sha256"]}.json').read_bytes())
    data = json.dumps({**whole, **judged['verdict']}, sort_keys=True).encode()
    judged['verdict_sha256'] = record.sha256(data)
    (bodies / f'{judged["verdict_sha256"]}.json').write_bytes(data)
    path = write(tmp_path, lines)
    with pytest.raises(record.RecordError, match='verdict stress drawdown_pct must be a finite number'):
        record.check(record.rows(path.read_bytes()))
    assert main(['verify', str(path)]) == 1
    said = capsys.readouterr()
    assert said.out == '' and 'verdict stress drawdown_pct' in said.err and 'Traceback' not in said.err


@pytest.mark.parametrize('level', [None, {}, []])
def test_scored_window_figures_refuse_an_unreadable_referenced_stress_level(tmp_path, level):
    lines = closed(tmp_path)
    judged = lines[3][1]
    judged['r1'] = False
    judged['verdict']['levels'][str(standard.FEE_BPS)]['return_pct'] = 20.0
    judged['verdict']['levels'][str(standard.STRESS_FEE_BPS)] = level
    with pytest.raises(record.RecordError, match='verdict stress drawdown_pct must be a finite number'):
        record.check(record.rows(write(tmp_path, lines).read_bytes()))


def test_scored_window_figures_check_the_whole_verdict_without_boolean_numeric_aliases(tmp_path, capsys):
    lines = closed(tmp_path, demoted=True)
    judged = lines[3][1]
    bodies = tmp_path / 'verdicts'
    whole = json.loads((bodies / f'{judged["verdict_sha256"]}.json').read_bytes())
    judged['r1'] = False
    judged['verdict']['levels'][str(standard.FEE_BPS)]['return_pct'] = 20.0
    judged['verdict']['levels'][str(standard.STRESS_FEE_BPS)]['drawdown_pct'] = 0.0
    whole['levels'] = copy.deepcopy(judged['verdict']['levels'])
    whole['levels'][str(standard.STRESS_FEE_BPS)]['drawdown_pct'] = False
    data = json.dumps(whole, sort_keys=True).encode()
    judged['verdict_sha256'] = record.sha256(data)
    (bodies / f'{judged["verdict_sha256"]}.json').write_bytes(data)
    path = write(tmp_path, lines)
    with pytest.raises(record.RecordError, match='whole verdict stress drawdown_pct must be a finite number'):
        record.check(record.rows(path.read_bytes()), bodies)
    assert main(['verify', str(path), '--bodies', str(bodies)]) == 1
    assert 'whole verdict stress drawdown_pct' in capsys.readouterr().err


@pytest.mark.parametrize('bad', ['missing level', 'missing drawdown', 'null', 'object'])
def test_scored_window_figures_refuse_unreadable_stress_reached_by_r1(tmp_path, capsys, bad):
    lines = closed(tmp_path)
    judged = version_2_line(tmp_path, 3)
    assert judged['r1'] is True  # This comparison reaches stress instead of stopping at the ordinary cost.
    bodies = tmp_path / 'verdicts'
    whole = json.loads((bodies / f'{judged["verdict_sha256"]}.json').read_bytes())
    levels = judged['verdict']['levels']
    if bad == 'missing level':
        levels.pop(str(standard.STRESS_FEE_BPS))
    elif bad == 'missing drawdown':
        levels[str(standard.STRESS_FEE_BPS)].pop('drawdown_pct')
    else:
        levels[str(standard.STRESS_FEE_BPS)]['drawdown_pct'] = None if bad == 'null' else {}
    data = json.dumps({**whole, **judged['verdict']}, sort_keys=True).encode()
    judged['verdict_sha256'] = record.sha256(data)
    (bodies / f'{judged["verdict_sha256"]}.json').write_bytes(data)
    lines[3] = ('verdict', judged, OPENED)
    path = write(tmp_path, lines)
    with pytest.raises(record.RecordError, match='verdict stress drawdown_pct must be a finite number'):
        record.check(record.rows(path.read_bytes()), bodies)
    assert main(['verify', str(path)]) == 1
    said = capsys.readouterr()
    assert said.out == '' and 'verdict stress drawdown_pct' in said.err and 'Traceback' not in said.err


@pytest.mark.parametrize('drawdown, demoted, ok', [(-10.0, False, True), (-25.0, True, True),
                                                   (-25.0, False, False), (-10.0, True, False)])
def test_a_window_withdraws_its_strategy_exactly_when_it_should(tmp_path, drawdown, demoted, ok):
    found = record.rows(write(tmp_path, closed(tmp_path, drawdown=drawdown, demoted=demoted)).read_bytes())
    if ok:
        record.check(found)
    else:
        with pytest.raises(record.RecordError, match='withdrawal does not follow'):
            record.check(found)


@pytest.mark.parametrize('drawdown, demoted, line, ok', [
    (-25.0, False, -30.0, True), (-31.0, True, -30.0, True), (-25.0, True, -30.0, False), (-31.0, False, -30.0, False),
    (-25.0, False, -29.0, False), (-25.0, False, None, False), (-25.0, False, True, False)])
def test_a_close_with_a_line_follows_it_and_the_line_follows_the_verdict(tmp_path, drawdown, demoted, line, ok):
    found = record.rows(write(tmp_path, closed(tmp_path, drawdown=drawdown, demoted=demoted, line_pct=line)).read_bytes())
    if ok:
        record.check(found)
    else:
        with pytest.raises(record.RecordError, match='withdrawal does not follow|line_pct is not the line'):
            record.check(found)


def test_no_close_goes_back_to_the_old_line(tmp_path):
    def two(**later):
        lines = closed(tmp_path, line_pct=-30.0)
        opened, end = lines[4], lines[-1]
        start = int((end[2] + timedelta(days=1)).replace(hour=0, minute=0, second=0).timestamp() * 1000)
        lines.append(('window-open', {**opened[1], 'start_ms': start, 'end_ms': start + windows.FORWARD_DAYS * windows.DAY_MS}, end[2]))
        lines.append(('window-close', {**{k: v for k, v in end[1].items() if k != 'line_pct'}, 'window': 7, **later},
                      end[2] + timedelta(days=windows.FORWARD_DAYS + 2)))
        return record.rows(write(tmp_path, lines, f'{len(later)}.jsonl').read_bytes())

    record.check(two(line_pct=-30.0))
    with pytest.raises(record.RecordError, match='an earlier close has one'):
        record.check(two())


@pytest.mark.parametrize('kind', ['demotion', 'window-close'])
def test_a_window_s_closing_rows_must_name_its_procedure(tmp_path, kind):
    lines = closed(tmp_path, drawdown=-25.0, demoted=True)
    other = record.sha256(b'procedure two')
    # A second registered procedure is valid, but cannot replace this window's identity.
    lines.insert(5, ('register', {'procedure_hash': other}, lines[5][2]))
    at = next(i for i, (row_kind, _, _) in enumerate(lines) if row_kind == kind)
    _, body, when = lines[at]
    lines[at] = (kind, {**body, 'procedure_hash': other}, when)
    found = record.rows(write(tmp_path, lines).read_bytes())
    with pytest.raises(record.RecordError, match='different procedure'):
        record.check(found, tmp_path / 'verdicts')


@pytest.mark.parametrize('kind', ['demotion', 'window-close'])
def test_a_window_s_closing_rows_refuse_a_missing_procedure(tmp_path, capsys, kind):
    lines = closed(tmp_path, drawdown=-25.0, demoted=True)
    at = next(i for i, (row_kind, _, _) in enumerate(lines) if row_kind == kind)
    _, body, when = lines[at]
    lines[at] = (kind, {k: v for k, v in body.items() if k != 'procedure_hash'}, when)
    path = write(tmp_path, lines)
    with pytest.raises(record.RecordError, match='missing procedure_hash'):
        record.check(record.rows(path.read_bytes()), tmp_path / 'verdicts')
    assert main(['verify', str(path)]) == 1
    assert 'missing procedure_hash' in capsys.readouterr().err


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


def test_an_unscored_window_names_what_stalled_and_when(tmp_path):
    seen = record.check(unscored(tmp_path, lambda end: {'a source': end - 3 * windows.DAY_MS, 'another': end - 1}))
    assert seen['windows_unscored'] == 1 and seen['windows_open'] == 0


@pytest.mark.parametrize('stalled', [
    lambda end: {}, lambda end: {'': end - 1}, lambda end: {'a source': end}, lambda end: {'a source': 0},
    lambda end: {'a source': float(end - 1)}, lambda end: {'a source': True}, lambda end: ['a source'],
])
def test_an_unscored_window_needs_a_name_and_a_time_before_its_end(tmp_path, stalled):
    with pytest.raises(record.RecordError, match='stalled'):
        record.check(unscored(tmp_path, stalled))


def test_an_unscored_row_cannot_certify_a_source_without_the_registered_definition(tmp_path):
    lines = base(tmp_path)
    end = lines[-1][1]['end_ms']
    deadline = datetime.fromtimestamp(end / 1000, timezone.utc) + timedelta(days=windows.INPUT_GRACE_DAYS)
    lines.append(('window-unscored', {'window': 5, 'procedure_hash': PROC, 'stalled_inputs': {'source': end - 3 * windows.DAY_MS}}, deadline))
    with pytest.raises(record.RecordError, match='cannot identify'):
        record.check(record.rows(write(tmp_path, lines).read_bytes()))
