"""A thousand coin flips: how good the best of many strategies with no skill can look.

The prices are made up. Each strategy flips a coin every day to be long or short Bitcoin and pays
``FEE_BPS`` a side on what it trades. Each is then judged by ``standard.alpha_p``, the same function that
judges a real one, against the same bar, ``standard.sidak``.
"""
from __future__ import annotations

import math
import random
from typing import Callable

from archon_judge import standard

TRIES = 1000
DAYS = 365
SEED = 90
STAKE = 1000
MIN_DAYS = 90
MAX_TRIES = 1_000_000
MAX_DAYS = 36_500


def market(rng: random.Random, days: int) -> tuple[list[float], list[float]]:
    """Made-up daily returns for Bitcoin and the S&P 500, as fractions."""
    bitcoin = [math.expm1(rng.gauss(0.0005, 0.03)) for _ in range(days)]
    sp500 = [math.expm1(rng.gauss(0.0003, 0.01)) for _ in range(days)]
    return bitcoin, sp500


def books(rng: random.Random, bitcoin: list[float], tries: int):
    """Each coin flipper's daily log returns, after costs. Going long or short costs one side of a trade on the
    first day, and switching costs two: one to get out and one to get in."""
    side = standard.FEE_BPS / 10_000
    # One table per (yesterday, today): 0 is short, 1 is long.
    days = len(bitcoin)
    table = {(was, now): [math.log1p((r if now else -r) - (0 if was == now else 2 * side)) for r in bitcoin]
             for was in (0, 1) for now in (0, 1)}
    opening = [[math.log1p(-bitcoin[0] - side)], [math.log1p(bitcoin[0] - side)]]
    for _ in range(tries):
        bits = rng.getrandbits(days)
        flips = [bits >> day & 1 for day in range(days)]
        book = opening[flips[0]][:]
        book += [table[flips[day - 1], flips[day]][day] for day in range(1, days)]
        yield book


def run(tries: int = TRIES, days: int = DAYS, seed: int = SEED,
        progress: Callable[[int], None] | None = None) -> dict:
    """Flip ``tries`` coins over ``days`` days, judge each one, and report the best and how many pass."""
    if not 1 <= tries <= MAX_TRIES:
        raise ValueError(f'--tries is a whole number from 1 to {MAX_TRIES:,}')
    if not MIN_DAYS <= days <= MAX_DAYS:
        raise ValueError(f'--days is a whole number from {MIN_DAYS} to {MAX_DAYS:,}')
    rng = random.Random(seed)
    bitcoin, sp500 = market(rng, days)
    factors = [[math.log1p(r) for r in bitcoin], [math.log1p(r) for r in sp500]]
    test = standard._alpha_test(factors, days)
    bar = standard.sidak(tries)
    best_gain, best_p, best_number = -math.inf, 1.0, 0
    alone = through = 0
    for number, book in enumerate(books(rng, bitcoin, tries), start=1):
        p = test(book)
        alone += p < standard.FWER
        through += p < bar
        gain = math.fsum(book)
        if gain > best_gain:
            best_gain, best_p, best_number = gain, p, number
        if progress and number % 50 == 0:
            progress(number)
    return {'tries': tries, 'days': days, 'seed': seed,
            'bitcoin_return_pct': math.expm1(math.fsum(factors[0])) * 100,
            'best': {'number': best_number, 'return_pct': math.expm1(best_gain) * 100,
                     'ends_with': STAKE * math.exp(best_gain), 'p': best_p, 'passes': best_p < bar},
            'alone': alone, 'bar': bar, 'through': through}
