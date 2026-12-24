import random

import pytest

from archon_judge import standard


def level(ret, dd, hold_ret, hold_dd):
    return {'return_pct': ret, 'drawdown_pct': dd, 'hold': {'return_pct': hold_ret, 'drawdown_pct': hold_dd}}


def levels(base, stress):
    return {str(standard.FEE_BPS): base, str(standard.STRESS_FEE_BPS): stress}


@pytest.mark.parametrize('neff', [1, 2, 31, 1000])
def test_the_cut_holds_the_false_listing_chance_at_fwer(neff):
    cut = standard.sidak(neff)
    assert 1 - (1 - cut) ** neff == pytest.approx(standard.FWER)


def test_the_cut_tightens_with_every_procedure_tried():
    cuts = [standard.sidak(n) for n in range(1, 200)]
    assert cuts[0] == pytest.approx(standard.FWER)
    assert all(a > b for a, b in zip(cuts, cuts[1:]))


@pytest.mark.parametrize('neff', [0, -1, 2.0, True])
def test_the_cut_needs_a_count_of_at_least_one(neff):
    with pytest.raises(ValueError):
        standard.sidak(neff)


def test_a_series_with_no_spread_or_too_few_days_proves_nothing():
    assert standard.psr_p([0.001] * 500) == 1.0
    assert standard.psr_p([0.01, 0.02]) == 1.0


def test_a_planted_edge_passes_and_its_negative_fails():
    rng = random.Random(1)
    edge = [rng.gauss(0.002, 0.01) for _ in range(730)]
    assert standard.psr_p(edge) < standard.sidak(31)
    assert standard.psr_p([-x for x in edge]) > 0.99


def test_noise_passes_about_as_often_as_the_cut_allows():
    rng = random.Random(2)
    hits = sum(standard.psr_p([rng.gauss(0, 0.01) for _ in range(365)]) < 0.05 for _ in range(1000))
    assert 25 <= hits <= 80


def test_heavy_tails_and_left_skew_widen_the_doubt():
    # One crash day among small gains: same mean as a plain series, but a far weaker case.
    plain = [0.001 + (0.004 if i % 2 else -0.004) for i in range(400)]
    mean = sum(plain) / len(plain)
    crash = [0.0025] * 399
    crash.append(mean * 400 - sum(crash))
    assert standard.psr_p(crash) > standard.psr_p(plain)


def test_drawdown_is_the_deepest_fall_from_a_running_high():
    assert standard.drawdown_pct([100, 120, 90, 130, 104]) == pytest.approx(-25.0)
    assert standard.drawdown_pct([1, 2, 3]) == 0.0
    assert standard.return_pct([100, 150]) == pytest.approx(50.0)


def test_r1_until_2026_11_21_needs_more_return_and_a_shallower_fall_than_holding_at_both_costs():
    win = level(30.0, -20.0, 25.0, -40.0)
    assert standard.r1_hold(levels(win, win))
    assert not standard.r1_hold(levels(win, level(24.0, -20.0, 25.0, -40.0)))  # the stress cost loses on return
    assert not standard.r1_hold(levels(level(30.0, -45.0, 25.0, -40.0), win))  # more return by falling further
    assert not standard.r1_hold(levels(level(25.0, -20.0, 25.0, -40.0), win))  # level with holding is not beating it
    with pytest.raises(KeyError):
        standard.r1_hold({str(standard.FEE_BPS): win})                          # one cost is not both


def mixed(ret, fall, cash=5.0):
    lv = {'return_pct': ret, 'drawdown_pct': fall, 'cash_return_pct': cash}
    return {str(standard.FEE_BPS): lv, str(standard.STRESS_FEE_BPS): lv}


def test_r1_beats_the_mix_and_cash_and_falls_at_most_half_again_as_far_as_the_mix():
    rng = random.Random(5)
    mix = standard.mix([rng.gauss(0, 0.03) for _ in range(600)], [rng.gauss(0.0003, 0.01) for _ in range(600)])
    up = mix['return_pct'] + 10
    assert standard.r1(mixed(up, 1.5 * mix['drawdown_pct']), mix)
    assert not standard.r1(mixed(up, 1.5 * mix['drawdown_pct'] - 0.01), mix)  # further than half again
    assert not standard.r1(mixed(mix['return_pct'], 0.0), mix)                 # level with the mix
    assert not standard.r1(mixed(up, 0.0, cash=up + 1), mix)                  # behind cash


def test_proven_needs_r1_and_s2():
    rng = random.Random(3)
    btc = [rng.gauss(0, 0.03) for _ in range(730)]
    spx = [rng.gauss(0.0003, 0.01) for _ in range(730)]
    edge = [0.003 + 0.5 * b + 0.2 * x + rng.gauss(0, 0.01) for b, x in zip(btc, spx)]
    up = mixed(standard.mix(btc, spx)['return_pct'] + 50, -1.0)
    assert standard.proven(up, edge, btc, spx, 31)
    assert not standard.proven(mixed(-50.0, -1.0), edge, btc, spx, 31)
    assert not standard.proven(up, [0.5 * b + rng.gauss(0, 0.01) for b in btc], btc, spx, 31)


def test_s2_is_alpha_over_cash_btc_and_the_sp500_not_their_own_rise():
    rng = random.Random(4)
    rising = [0.004 + rng.gauss(0, 0.03) for _ in range(730)]  # BTC up about 330% a year
    spx = [0.0004 + rng.gauss(0, 0.01) for _ in range(730)]
    follower = [standard.CASH_DAY + 1.5 * (b - standard.CASH_DAY) + 0.5 * (x - standard.CASH_DAY) + rng.gauss(0, 0.01)
                for b, x in zip(rising, spx)]
    assert standard.psr_p([f - standard.CASH_DAY for f in follower]) < 0.001  # its Sharpe over cash looks like skill
    assert 0.01 < standard.alpha_p(follower, [rising, spx]) < 0.99              # its alpha is none
    planted = [f + 0.002 for f in follower]
    assert (standard.alpha_p(planted, [rising, spx]) < standard.sidak(31)
            < standard.alpha_p([-x for x in planted], [rising, spx]))
    assert standard.alpha_p([0.001] * 500, [rising[:500], spx[:500]]) == 1.0
    assert standard.alpha_p(planted[:3], [rising[:3], spx[:3]]) == 1.0
    assert standard.nw_lags(680) == 6


def test_noise_has_alpha_about_as_often_as_the_cut_allows():
    rng = random.Random(2)
    hits = 0
    for _ in range(400):
        btc = [rng.gauss(0, 0.03) for _ in range(365)]
        spx = [rng.gauss(0, 0.01) for _ in range(365)]
        hits += standard.alpha_p([0.7 * b + 0.3 * x + rng.gauss(0, 0.01) for b, x in zip(btc, spx)], [btc, spx]) < 0.05
    assert 8 <= hits <= 34


def test_judging_many_books_at_once_gives_alpha_p_to_the_last_bit():
    rng = random.Random(9)
    factors = [[rng.gauss(0, 0.03) for _ in range(300)], [rng.gauss(0, 0.01) for _ in range(300)]]
    test = standard._alpha_test(factors, 300)
    for drift in (-0.002, 0.0, 0.001, 0.004):
        book = [drift + 0.5 * b + rng.gauss(0, 0.01) for b in factors[0]]
        assert test(book) == standard.alpha_p(book, factors)
    assert test([0.001] * 300) == standard.alpha_p([0.001] * 300, factors) == 1.0
    flat = [factors[0], [0.0] * 300]
    assert standard._alpha_test(flat, 300)(factors[0]) == standard.alpha_p(factors[0], flat) == 1.0
