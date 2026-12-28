import hashlib
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from archon_judge import __version__, record, standard
from archon_judge.__main__ import main

ROOT = Path(__file__).resolve().parents[1]
STEADY, LUCKY = str(ROOT / 'examples/steady.csv'), str(ROOT / 'examples/lucky.csv')


class Terminal(io.StringIO):
    encoding = 'utf-8'

    def isatty(self):
        return True


def test_no_arguments_prints_a_guide(capsys):
    assert main([]) == 0
    out = capsys.readouterr().out
    for command in ('archon-judge luck', 'archon-judge test examples/steady.csv --tries 40', 'archon-judge demo'):
        assert command in out


def test_help_and_version_say_the_command_s_name(capsys):
    for args, text in ((['--help'], 'usage: archon-judge'), (['--version'], f'archon-judge {__version__}'),
                       (['test', '--help'], 'usage: archon-judge test')):
        with pytest.raises(SystemExit) as stop:
            main(args)
        assert stop.value.code == 0 and text in capsys.readouterr().out


@pytest.mark.parametrize('args', [['nothing'], ['cut'], ['cut', 'many'], ['verify']])
def test_wrong_usage_exits_2(args):
    with pytest.raises(SystemExit) as stop:
        main(args)
    assert stop.value.code == 2


def test_test_exits_0_on_a_pass_and_1_on_a_fail(capsys):
    assert main(['test', STEADY, '--tries', '40']) == 0
    steady = capsys.readouterr().out
    assert 'Beat what you could hold' in steady and 'More than luck' in steady and 'It passes.' in steady
    assert main(['test', LUCKY, '--tries', '40']) == 1
    lucky = capsys.readouterr().out
    assert 'It fails. It is not more than luck.' in lucky and 'You tried 40.' in lucky

    # Check the published examples against these same calls, including the numbers and line breaks.
    def lines(text):
        return '\n'.join(line.strip() for line in text.strip().splitlines())

    for page, answers in [('README.md', [lucky]), ('docs/your-own-strategy.md', [steady, lucky])]:
        blocks = re.findall(r'^```text\n(.*?)^```', (ROOT / page).read_text(), re.M | re.S)
        quoted = [block for block in blocks if 'p-value' in block]
        assert len(quoted) == len(answers), page
        for block, answer in zip(quoted, answers, strict=True):
            assert lines(block) in lines(answer), page


def test_test_says_why_it_needs_the_tries(capsys):
    assert main(['test', STEADY]) == 2
    said = capsys.readouterr()
    assert said.out == '' and 'each failure' in said.err


@pytest.mark.parametrize('args', [['test', 'no-such-file', '--tries', '1'], ['test', STEADY, '--tries', '0'],
                                  ['cut', '0'], ['book', 'no-such-file'], ['book', STEADY]])
def test_a_bad_value_or_file_is_one_line_and_exits_2(capsys, args):
    assert main(args) == 2
    said = capsys.readouterr()
    assert said.out == '' and said.err.startswith('archon-judge: ') and said.err.count('\n') == 1


def test_book_uses_only_earlier_posts_and_pays_for_what_it_holds(capsys):
    assert main(['book', str(ROOT / 'examples/book.json')]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['ms'] == [1000, 2000, 3000, 4000]
    # The first post misses the doubling. Its long then gains 5%, the short 0.4%, and funding costs 0.042%.
    # The next post misses the last rise too, so the long earns another 5.5% of starting capital.
    low, high = result['curves']
    for run, bps in ((low, standard.FEE_BPS), (high, standard.STRESS_FEE_BPS)):
        net = 1 - (0.5 * bps + 0.04 * (bps + 2)) / 10_000
        assert run['fee_bps'] == bps
        assert run['equity'] == pytest.approx([1, 1, net * 1.05358, net * 1.10858])


@pytest.mark.parametrize('old, new', [
    ('0.5, -0.04', '0.99, -0.04'), ('"ms": 2000', '"ms": 1000'), ('0.001, 0.002', '0.001'),
    ('0.001', 'NaN'), ('"funding"', '"missing"'), ('"A", "B"', '"A", "A"'),
    ('100, 50', '0, 50'), ('"posts":', '"posts": [], "posts":'),
])
def test_book_refuses_incomplete_or_ambiguous_inputs(tmp_path, capsys, old, new):
    path = tmp_path / 'book.json'
    path.write_text((ROOT / 'examples/book.json').read_text().replace(old, new, 1))
    assert main(['book', str(path)]) == 2
    assert capsys.readouterr().out == ''


def test_cut_states_the_bar(capsys):
    assert main(['cut', '51']) == 0
    assert f'{standard.sidak(51):.6g}' in capsys.readouterr().out


def test_demo_keeps_the_record_only_on_request(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(['demo']) == 0
    demo = capsys.readouterr()
    assert demo.err == '' and not list(tmp_path.iterdir())
    assert demo.out.count('refused') == 2
    assert 'refused: line 5' in demo.out and 'refused: record 4' in demo.out

    assert main(['demo', '--save', 'sample']) == 0
    saved = capsys.readouterr()
    assert saved.err == '' and 'Saved the original' in saved.out
    path, bodies = tmp_path / 'sample/record.jsonl', tmp_path / 'sample/verdicts'
    assert set(path.parent.iterdir()) == {path, bodies}
    found = record.rows(path.read_bytes())
    assert [r['kind'] for r in found] == ['genesis', 'register', 'spend', 'verdict', 'window-open']
    assert found[3]['r1'] is True
    whole = json.loads((bodies / f'{found[3]["verdict_sha256"]}.json').read_bytes())
    assert all(len(whole[key]) == 730 for key in ('daily_book', 'daily_btc', 'daily_spx'))

    assert main(['verify', str(path)]) == 0
    checked = capsys.readouterr()
    assert checked.err == '' and 'The record checks out' in checked.out and 'recomputed' in checked.out


@pytest.mark.parametrize('kind', ['file', 'directory'])
def test_demo_refuses_an_existing_destination(tmp_path, capsys, kind):
    dest = tmp_path / 'sample'
    if kind == 'file':
        dest.write_text('keep this')
    else:
        dest.mkdir()
    assert main(['demo', '--save', str(dest)]) == 2
    said = capsys.readouterr()
    assert said.out == '' and f'{dest} already exists' in said.err
    if kind == 'file':
        assert dest.read_text() == 'keep this'
    else:
        assert not list(dest.iterdir())


def test_verify_refuses_a_line_with_a_missing_field(tmp_path, capsys):
    path = tmp_path / 'record.jsonl'
    record.append(path, 'genesis', {'prior_groups': {}}, written_utc='2026-01-01T00:00:00+00:00')
    record.append(path, 'spend', {}, written_utc='2026-01-01T00:00:00+00:00')
    assert main(['verify', str(path)]) == 1
    said = capsys.readouterr()
    assert said.out == '' and 'missing a field' in said.err


def test_verify_reveal_reports_only_the_check_and_handles_file_errors(tmp_path, capsys):
    salt, body = tmp_path / 'salt', tmp_path / 'body'
    salt.write_bytes(b'\x00example salt\n')
    body.write_bytes(b'{"label":"example"}')
    digest = hashlib.sha256(salt.read_bytes() + body.read_bytes()).hexdigest()
    args = ['verify-reveal', digest, '--salt-file', str(salt), str(body)]
    assert main(args) == 0
    said = capsys.readouterr()
    assert 'The supplied salt and body match the commitment.' in said.out and said.err == ''
    body.write_bytes(b'{"label":"changed"}')
    assert main(args) == 1
    said = capsys.readouterr()
    assert said.out == '' and 'do not match' in said.err and 'changed' not in said.err
    body.write_bytes(b'{"hidden":"unpublished detail", "hidden":0}')
    assert main(args) == 1
    said = capsys.readouterr()
    assert said.out == '' and 'unpublished detail' not in said.err and 'unique keys' in said.err
    salt.unlink()
    assert main(args) == 2
    said = capsys.readouterr()
    assert said.out == '' and 'no such file' in said.err and 'refused' not in said.err


def test_a_record_that_is_not_there_is_not_called_refused(tmp_path, capsys):
    assert main(['verify', str(tmp_path / 'mistyped.jsonl')]) == 2
    said = capsys.readouterr()
    assert 'mistyped.jsonl: no such file' in said.err and 'refused' not in said.err


SCREENS = [[], ['luck', '--tries', '200', '--days', '90'], ['test', STEADY, '--tries', '40'],
           ['test', LUCKY, '--tries', '40'], ['cut', '51'], ['demo']]


@pytest.mark.parametrize('args', SCREENS, ids=['guide', 'luck', 'steady', 'lucky', 'cut', 'demo'])
def test_every_screen_fits_80_columns_and_colour_changes_no_word(monkeypatch, args):
    def screen(**env):
        monkeypatch.delenv('NO_COLOR', raising=False)
        monkeypatch.setenv('TERM', 'xterm')
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        out = Terminal()
        monkeypatch.setattr(sys, 'stdout', out)
        monkeypatch.setattr(sys, 'stderr', io.StringIO())
        main(args)
        return out.getvalue()

    colour, plain = screen(), screen(NO_COLOR='1')
    assert '\033[' in colour and '\033[' not in plain
    assert '\033[' not in screen(TERM='dumb')
    strip = colour
    for code in ('0', '1', '2', '31', '32', '36'):
        strip = strip.replace(f'\033[{code}m', '')
    assert strip == plain
    assert max(map(len, plain.splitlines())) <= 80


def test_a_terminal_without_the_marks_gets_plain_ones():
    env = {**os.environ, 'PYTHONPATH': str(ROOT / 'src'), 'PYTHONIOENCODING': 'ascii',
           'PYTHONDONTWRITEBYTECODE': '1'}
    run = subprocess.run([sys.executable, '-m', 'archon_judge', 'test', STEADY, '--tries', '40'], env=env,
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0 and '+ It passes.' in run.stdout and '\033' not in run.stdout
