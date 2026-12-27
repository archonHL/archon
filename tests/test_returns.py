import json
import math
import random
from datetime import date, timedelta
from pathlib import Path

import pytest

from archon_judge import returns, standard
from archon_judge.__main__ import main

EXAMPLES = Path(__file__).resolve().parents[1] / 'examples'
# seed, mean daily gain of its own, its own daily noise, how much of Bitcoin's move it takes
MADE_UP = {'steady': (45, 0.0007, 0.0055, 0.1), 'lucky': (78, 0.0014, 0.017, 0.25)}
MARKET_SEED = 8  # both trade the same two years
HEADER = 'date,strategy,bitcoin,sp500'


def example(name: str) -> str:
    """The made-up returns in examples/, two years of days from a fixed seed."""
    seed, drift, noise, share = MADE_UP[name]
    market, rng = random.Random(MARKET_SEED), random.Random(seed)
    lines = [f'{HEADER},{returns.HIGH_COST}']
    for i in range(731):
        day = date(2024, 1, 1) + timedelta(days=i)
        bitcoin = round(market.gauss(0.0008, 0.028), 5)
        sp500 = round(market.gauss(0.0006, 0.009), 5) if day.weekday() < 5 else 0.0
        own = drift + share * bitcoin + rng.gauss(0, noise)
        dear = own - (0.0003 if rng.random() < 0.2 else 0)
        lines.append(f'{day},{own:.5f},{bitcoin:.5f},{sp500:.5f},{dear:.5f}')
    return '\n'.join(lines) + '\n'


def columns(name):
    found = returns.read(EXAMPLES / f'{name}.csv')
    return [found[key] for key in ('strategy', 'bitcoin', 'sp500')], found[returns.HIGH_COST]


@pytest.mark.parametrize('name', MADE_UP)
def test_the_examples_are_the_made_up_returns_their_seed_gives(name):
    assert (EXAMPLES / f'{name}.csv').read_bytes() == example(name).encode()


def test_the_steady_example_passes_both_rules():
    series, high = columns('steady')
    verdict = returns.judge(*series, tries=40, high_cost=high)
    assert verdict['passes']
    assert verdict['beat_what_you_could_hold']['costs_checked'] == 2
    assert verdict['more_than_luck']['survives_tries'] > 100


def test_the_lucky_example_looks_better_passes_alone_and_fails_once_its_tries_count():
    steady, _ = columns('steady')
    series, high = columns('lucky')
    alone = returns.judge(*series, tries=1, high_cost=high)
    counted = returns.judge(*series, tries=40, high_cost=high)
    assert alone['passes'] and not counted['passes']
    assert counted['beat_what_you_could_hold']['passes'] and not counted['more_than_luck']['passes']
    assert (counted['beat_what_you_could_hold']['strategy']['return_pct']
            > returns.judge(*steady, tries=40)['beat_what_you_could_hold']['strategy']['return_pct'] + 50)


def test_the_verdict_is_the_standard_s_own_maths():
    (mine, bitcoin, sp500), high = columns('steady')
    verdict = returns.judge(mine, bitcoin, sp500, 40, high)
    logs = [[math.log1p(r) for r in series] for series in (mine, bitcoin, sp500)]
    assert verdict['more_than_luck']['p'] == standard.alpha_p(logs[0], logs[1:])
    assert verdict['more_than_luck']['bar'] == standard.sidak(40)
    assert verdict['beat_what_you_could_hold']['mix'] == standard.mix(*logs[1:])
    assert verdict['beat_what_you_could_hold']['strategy']['return_pct'] == pytest.approx(
        (math.prod(1 + r for r in mine) - 1) * 100)
    assert returns.judge(mine, bitcoin, sp500, 40)['beat_what_you_could_hold']['costs_checked'] == 1


@pytest.mark.parametrize('days', [1, 7, 30])
def test_a_mix_of_bitcoin_and_stocks_is_not_skill(days):
    """Half and half, set back every so many days. In log returns alone the first two pass at a million tries."""
    (_, bitcoin, sp500), _ = columns('steady')
    held, made = [0.5, 0.5], []
    for i, (b, x) in enumerate(zip(bitcoin, sp500)):
        before = sum(held)
        if i % days == 0:
            held = [before / 2, before / 2]
        held = [held[0] * (1 + b), held[1] * (1 + x)]
        made.append(sum(held) / before - 1)
    luck = returns.judge(made, bitcoin, sp500, tries=1)['more_than_luck']
    assert not luck['passes'] and luck['p'] > 0.2
    if days < 30:
        logs = [[math.log1p(r) for r in series] for series in (made, bitcoin, sp500)]
        assert standard._alpha_test(logs[1:], len(made), version_2=True)(logs[0]) < standard.sidak(1_000_000)


def test_holding_the_market_itself_is_not_skill():
    (_, bitcoin, sp500), _ = columns('steady')
    assert returns.judge(sp500, bitcoin, sp500, tries=1)['more_than_luck']['p'] == 1.0


@pytest.mark.parametrize('change, said', [
    ({'sp500': lambda r: r * 10}, 'sp500 moves'), ({'bitcoin': lambda r: r / 0.028 * 0.2}, 'bitcoin moves'),
    ({'strategy': lambda r: abs(r) * 40}, 'strategy moves'), ({'sp500': lambda r: 0.0}, 'sp500 never moves'),
    ({'strategy_high_cost': lambda r: r + 0.001}, 'makes more than strategy')])
def test_a_column_that_cannot_be_right_is_refused(change, said):
    (mine, bitcoin, sp500), high = columns('steady')
    given = {'strategy': mine, 'bitcoin': bitcoin, 'sp500': sp500, returns.HIGH_COST: high}
    for name, how in change.items():
        given[name] = [how(r) for r in given[name]]
    with pytest.raises(ValueError, match=said):
        returns.judge(given['strategy'], given['bitcoin'], given['sp500'], 40, given[returns.HIGH_COST])


@pytest.mark.parametrize('p', [0.049, 0.01, 0.00025, 3e-7, standard.sidak(returns.MAX_TRIES)])
def test_the_tries_a_p_value_survives_is_the_last_bar_above_it(p):
    n = returns.survives(p)
    assert standard.sidak(n) > p >= standard.sidak(n + 1)


def test_survives_at_the_ends():
    assert returns.survives(0.051) == returns.survives(1.0) == 0
    assert returns.survives(0.0) == returns.MAX_TRIES


def test_the_largest_allowed_try_count_obeys_the_same_strict_bar(monkeypatch, capsys):
    limit = returns.MAX_TRIES
    bar = standard.sidak(limit)
    series, _ = columns('steady')
    for p in (bar, math.nextafter(bar, 0.0)):
        monkeypatch.setattr(standard, 'alpha_p', lambda *_: p)
        verdict = returns.judge(*series, tries=limit)
        luck = verdict['more_than_luck']
        assert verdict['passes'] == luck['passes'] == (p < bar)
        assert (luck['survives_tries'] == limit) == (p < bar)
    assert main(['test', str(EXAMPLES / 'steady.csv'), '--tries', str(limit)]) == 0
    assert f'at least {limit:,} tries' in capsys.readouterr().out


def test_the_higher_cost_can_fail_the_first_rule():
    (mine, bitcoin, sp500), _ = columns('steady')
    verdict = returns.judge(mine, bitcoin, sp500, 1, [r - 0.001 for r in mine])
    assert not verdict['beat_what_you_could_hold']['passes'] and not verdict['passes']
    assert verdict['more_than_luck']['passes']


@pytest.mark.parametrize('change, message', [
    (dict(tries=0), 'tries'), (dict(tries=2.5), 'tries'), (dict(tries=True), 'tries'),
    (dict(bitcoin=[0.0] * 10), 'same number'), (dict(strategy=[0.0] * 10, bitcoin=[0.0] * 10, sp500=[0.0] * 10), 'few'),
    (dict(strategy=[-1.0] * 200), 'above -1'), (dict(sp500=[float('nan')] * 200), 'above -1'),
])
def test_judge_refuses_what_it_cannot_judge(change, message):
    rng = random.Random(1)
    series = {name: [rng.gauss(0, 0.01) for _ in range(200)] for name in ('strategy', 'bitcoin', 'sp500')}
    with pytest.raises(ValueError, match=message):
        returns.judge(**{**series, 'tries': 1, **change})


def test_judge_refuses_two_markets_that_are_one():
    moves = [0.01, -0.01] * 100
    with pytest.raises(ValueError, match='move as one'):
        returns.judge([0.02, -0.01] * 100, moves, moves, 1)


@pytest.mark.parametrize('scale,shift', [(-1, 0), (0.25, 0), (0.4, 0.002), (0.001, 0.002)])
def test_judge_refuses_a_rescaled_benchmark(scale, shift):
    moves = [(i % 11 - 5) * 0.005 for i in range(200)]
    copy = [scale * r + shift for r in moves]
    with pytest.raises(ValueError, match='move as one'):
        returns.judge([0.02, -0.01] * 100, moves, copy, 1)
    with pytest.raises(ValueError, match='move as one'):
        returns.judge([0.02, -0.01] * 100, copy, moves, 1)


def test_a_market_with_one_distinct_move_is_still_a_second_benchmark():
    moves = [0.01, -0.01, 0.02, 0.005] * 50
    other = [r / 4 for r in moves]
    other[-1] += 0.0001
    result = returns.judge([0.02, -0.01] * 100, moves, other, 1)
    assert result['days'] == len(moves)


def table(rows: int = 200) -> list[str]:
    start = date(2025, 1, 1)
    return [HEADER, *(f'{start + timedelta(days=i)},0.00{i % 7},-0.00{i % 5},0.00{i % 3}' for i in range(rows))]


def saved(tmp_path, lines) -> Path:
    path = tmp_path / 'mine'
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return path


def test_read_takes_percent_signs_spaces_extra_columns_a_byte_mark_and_empty_lines(tmp_path):
    lines = [line + ',note' for line in table()]
    lines[0] = 'Date, Strategy ,BITCOIN,sp500,comment'
    lines[1] = '2025-01-01, 1.2% ,-0.5 %,0,hello'
    lines[2] = '2025-01-02,150%,1.2e-3,.5%,'
    lines.insert(3, '')
    path = saved(tmp_path, lines)
    path.write_bytes(b'\xef\xbb\xbf' + path.read_bytes())
    found = returns.read(path)
    assert found['strategy'][:2] == [0.012, 1.5]
    assert found['bitcoin'][:2] == [-0.005, 0.0012]
    assert found['sp500'][1] == 0.005
    assert len(found['date']) == 200 and returns.HIGH_COST not in found


@pytest.mark.parametrize('at, text, message', [
    (0, 'date,strategy,bitcoin', 'line 1: missing column sp500'),
    (0, 'date;strategy;bitcoin;sp500', 'line 1: semicolons split the columns'),
    (3, '2025-01-03,-3.44,0,0', "if you meant percent, write -3.44%"),
    (0, HEADER + ',sp500', 'line 1: column sp500 appears twice'),
    (3, '01/03/2025,0,0,0', 'line 4, column date'),
    (3, '2025-02-30,0,0,0', 'line 4, column date'),
    (3, '2025-01-02,0,0,0', 'line 4, column date: 2025-01-02 appears twice'),
    (3, '2024-12-31,0,0,0', 'line 4, column date: 2024-12-31 comes after'),
    (3, '2025-01-09,0,0,0', 'line 4, column date: 2025-01-09 follows 2025-01-02; give every day a row'),
    (3, '2025-01-03,,0,0', 'line 4, column strategy: blank'),
    (3, '2025-01-03,0,0', 'line 4, column sp500: blank'),
    (3, '2025-01-03,0,n/a,0', "line 4, column bitcoin: 'n/a' is not a return"),
    (3, '2025-01-03,nan,0,0', 'line 4, column strategy'),
    (3, '2025-01-03,0,-1,0', 'line 4, column bitcoin: -1 loses 100%'),
    (3, '2025-01-03,-100%,0,0', 'line 4, column strategy: -100% loses 100%'),
    (3, '2025-01-03,1.2,0,0', 'if you meant percent, write 1.2%'),
    (3, '2025-01-03,0,012,0,0', 'line 4: more values'),
])
def test_read_names_the_line_and_column(tmp_path, at, text, message):
    lines = table()
    lines[at] = text
    with pytest.raises(ValueError) as caught:
        returns.read(saved(tmp_path, lines))
    assert message in str(caught.value) and '\n' not in str(caught.value)


def test_read_needs_enough_days_and_a_text_file(tmp_path):
    with pytest.raises(ValueError, match=f'at least {returns.MIN_DAYS}'):
        returns.read(saved(tmp_path, table(returns.MIN_DAYS - 1)))
    path = tmp_path / 'sheet'
    path.write_bytes(b'\xff\xfe\x00')
    with pytest.raises(ValueError, match='not UTF-8 text'):
        returns.read(path)


def test_the_json_output_is_the_api_s_verdict(capsys):
    assert main(['test', str(EXAMPLES / 'lucky.csv'), '--tries', '40', '--json']) == 1
    series, high = columns('lucky')
    assert json.loads(capsys.readouterr().out) == returns.judge(*series, tries=40, high_cost=high)
