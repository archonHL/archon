import json
import re
from pathlib import Path

import pytest

from archon_judge import record, standard
from archon_judge.__main__ import main

ROOT = Path(__file__).resolve().parents[1]
STEADY, LUCKY = str(ROOT / 'examples/steady.csv'), str(ROOT / 'examples/lucky.csv')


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


def test_verify_refuses_a_line_with_a_missing_field(tmp_path, capsys):
    path = tmp_path / 'record.jsonl'
    record.append(path, 'genesis', {'prior_groups': {}}, written_utc='2026-01-01T00:00:00+00:00')
    record.append(path, 'spend', {}, written_utc='2026-01-01T00:00:00+00:00')
    assert main(['verify', str(path)]) == 1
    said = capsys.readouterr()
    assert said.out == '' and 'missing a field' in said.err
