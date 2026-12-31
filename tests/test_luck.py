import math
import random

import pytest

from archon_judge import luck, standard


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
