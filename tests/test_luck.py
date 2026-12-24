import math
import random

import pytest

from archon_judge import luck, standard
from archon_judge.__main__ import main


def test_every_number_comes_from_the_functions_that_judge_a_real_strategy():
    found = luck.run(tries=60, days=200, seed=3)
    rng = random.Random(3)
    bitcoin, sp500 = luck.market(rng, 200)
    factors = [[math.log1p(r) for r in bitcoin], [math.log1p(r) for r in sp500]]
    judged = [(math.fsum(book), standard.alpha_p(book, factors)) for book in luck.books(rng, bitcoin, 60)]
    gain, p = max(judged)
    assert found['best']['p'] == p
    assert found['best']['return_pct'] == math.expm1(gain) * 100
    assert found['best']['number'] == judged.index((gain, p)) + 1
    assert found['bar'] == standard.sidak(60)
    assert found['alone'] == sum(p < standard.FWER for _, p in judged)
    assert found['through'] == sum(p < standard.sidak(60) for _, p in judged)


def test_a_coin_pays_one_side_to_start_and_two_to_switch():
    side = standard.FEE_BPS / 10_000
    bitcoin = [0.01, -0.02, 0.03, 0.01]
    rng = random.Random(11)
    flips = [random.Random(11).getrandbits(4) >> day & 1 for day in range(4)]
    (book,) = luck.books(rng, bitcoin, 1)
    for day, (r, now) in enumerate(zip(bitcoin, flips)):
        cost = side if day == 0 else 2 * side * (now != flips[day - 1])
        assert book[day] == pytest.approx(math.log1p((r if now else -r) - cost), abs=1e-15)


def shown(monkeypatch, capsys, found, *options) -> str:
    """What the command prints for a run already made, after checking it asked for that run."""
    def made(tries, days, seed, progress=None):
        assert (tries, days, seed) == (found['tries'], found['days'], found['seed'])
        return found

    monkeypatch.setattr(luck, 'run', made)
    assert main(['luck', *options]) == 0
    return capsys.readouterr().out


def test_the_first_run_is_a_typical_one_and_the_best_coin_is_refused(monkeypatch, capsys):
    found = luck.run()
    out = shown(monkeypatch, capsys, found)
    assert not found['best']['passes'] and found['through'] == 0
    assert found['best']['p'] < standard.FWER  # it would pass if nobody counted the others
    assert f'${found["best"]["ends_with"]:,.0f}' in out and 'Refused' in out and 'made up' in out
    assert f'{found["alone"]} of 1,000' in out


def test_the_rare_coin_that_gets_through_is_reported_as_one(monkeypatch, capsys):
    found = luck.run(tries=20, days=90, seed=78)
    out = ' '.join(shown(monkeypatch, capsys, found, '--tries', '20', '--days', '90', '--seed', '78').split())
    assert found['best']['passes']
    assert 'gets through, and it was still a coin' in out and 'Refused' not in out


def test_other_coins_under_the_bar_are_not_hidden(monkeypatch, capsys):
    found = {**luck.run(tries=20, days=90), 'through': 2}
    out = shown(monkeypatch, capsys, found, '--tries', '20', '--days', '90', '--seed', str(luck.SEED))
    assert '2 other coins got under the bar' in ' '.join(out.split())


def test_progress_counts_to_the_end():
    seen = []
    luck.run(tries=120, days=90, progress=seen.append)
    assert seen == [50, 100]


@pytest.mark.parametrize('options', [['--tries', '0'], ['--days', '2'], ['--tries', '10000000']])
def test_luck_refuses_a_size_it_cannot_run(capsys, options):
    assert main(['luck', *options]) == 2
    said = capsys.readouterr()
    assert said.out == '' and options[0] in said.err
