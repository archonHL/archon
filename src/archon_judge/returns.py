"""Judge a strategy from its daily returns.

The two rules are ``standard.r1`` (beat what you could hold) and ``standard.alpha_p`` against ``standard.sidak``
(more than luck). Passing them here does not make a strategy Proven, which also needs Archon's own test on prices
the strategy was never tuned on.

    from archon_judge import returns
    verdict = returns.judge(strategy, bitcoin, sp500, tries=40)

Each series is a list of simple daily returns over the same days: 0.012 is a gain of 1.2%.

The luck test fits simple returns, just as the desk does. In log
returns a mix set back to fixed shares gains a little on its parts every day, which would read as skill.
"""
from __future__ import annotations

import csv
import math
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Sequence

from archon_judge import standard

MIN_DAYS = 180
# An average day bigger than this is a column in percent without its % signs.
MAX_MOVE = {'strategy': 0.1, 'bitcoin': 0.1, 'sp500': 0.03}
MAX_TRIES = 10 ** 9
HIGH_COST = 'strategy_high_cost'
REQUIRED = ('date', 'strategy', 'bitcoin', 'sp500')


def _same_moves(bitcoin: Sequence[float], sp500: Sequence[float]) -> bool:
    """A change of scale or a constant shift still gives the regression only one market."""
    low, a = min(zip(bitcoin, sp500))
    high, b = max(zip(bitcoin, sp500))
    if a == b:  # Both columns vary. A horizontal line cannot contain all the observations.
        return False
    # Compare positions between the two extreme Bitcoin days. Measure rounding in the original
    # columns as a shift can leave the daily range small next to the values being subtracted.
    dx = max(math.ulp(low), math.ulp(high)) / (high - low)
    dy = max(math.ulp(a), math.ulp(b)) / abs(b - a)
    return all(abs((x - low) / (high - low) - (y - a) / (b - a)) <= 4 * (dx + dy)
               for x, y in zip(bitcoin, sp500))


def judge(strategy: Sequence[float], bitcoin: Sequence[float], sp500: Sequence[float], tries: int,
          high_cost: Sequence[float] | None = None) -> dict:
    """The verdict on ``strategy`` after ``tries`` tries, as a plain dict.

    ``tries`` counts every time the idea was tried, each change and each failure, including this one. ``high_cost`` is
    the same strategy at the higher trading cost. Without it, "beat what you could hold" is checked at one cost.
    """
    if not isinstance(tries, int) or isinstance(tries, bool) or not 1 <= tries <= MAX_TRIES:
        raise ValueError(f'tries is a whole number from 1 to {MAX_TRIES:,}')
    given = {'strategy': strategy, 'bitcoin': bitcoin, 'sp500': sp500}
    if high_cost is not None:
        given[HIGH_COST] = high_cost
    days = len(strategy)
    if any(len(series) != days for series in given.values()):
        raise ValueError('every series needs the same number of days')
    if days < MIN_DAYS:
        raise ValueError(f'{days} days are too few to judge; give at least {MIN_DAYS}')
    logs = {}
    for name, series in given.items():
        if not all(math.isfinite(r) and r > -1 for r in series):
            raise ValueError(f'every return in {name} has to be a number above -1, which is -100%')
        size = math.fsum(map(abs, series)) / days
        if size > MAX_MOVE.get(name, MAX_MOVE['strategy']):
            raise ValueError(f'{name} moves {size:.0%} on an average day; if you meant percent, add a % sign to each value')
        if name in ('bitcoin', 'sp500') and max(series) == min(series):
            raise ValueError(f'{name} never moves; give it its own returns')
        logs[name] = [math.log1p(r) for r in series]
    if high_cost is not None and math.fsum(logs[HIGH_COST]) > math.fsum(logs['strategy']):
        raise ValueError(f'{HIGH_COST} makes more than strategy; higher costs can only take away')

    same_market = 'bitcoin and sp500 move as one. Give each its own returns.'
    if _same_moves(bitcoin, sp500):
        raise ValueError(same_market)
    factors = [logs['bitcoin'], logs['sp500']]
    try:
        p = standard.alpha_p(logs['strategy'], factors)
    except ZeroDivisionError:
        raise ValueError(same_market) from None
    cash = math.expm1(standard.CASH_DAY * days) * 100

    def level(series: list[float]) -> dict:
        curve = [1.0]
        for r in series:
            curve.append(curve[-1] * math.exp(r))
        return {'return_pct': standard.return_pct(curve), 'drawdown_pct': standard.drawdown_pct(curve),
                'cash_return_pct': cash}

    at_cost = level(logs['strategy'])
    at_high = level(logs[HIGH_COST]) if high_cost is not None else None
    mix = standard.mix(*factors)
    beat = standard.r1({str(standard.FEE_BPS): at_cost, str(standard.STRESS_FEE_BPS): at_high or at_cost}, mix)
    bar = standard.sidak(tries)
    return {'days': days, 'tries': tries, 'passes': beat and p < bar,
            'beat_what_you_could_hold': {
                'passes': beat, 'costs_checked': 2 if at_high else 1, 'strategy': at_cost, 'high_cost': at_high,
                'mix': mix, 'cash_return_pct': cash, 'deepest_fall_allowed_pct': standard.MIX_FALL * mix['drawdown_pct']},
            'more_than_luck': {'passes': p < bar, 'p': p, 'bar': bar, 'survives_tries': survives(p)}}


def survives(p: float) -> int:
    """The most tries a p-value would pass after: the largest N with ``sidak(N) > p``. 0 if it fails even alone,
    and never more than ``MAX_TRIES``."""
    if not p < standard.sidak(1):
        return 0
    if p <= standard.sidak(MAX_TRIES):
        return MAX_TRIES
    low, high = 1, MAX_TRIES  # sidak(low) > p >= sidak(high)
    while high - low > 1:
        middle = (low + high) // 2
        low, high = (middle, high) if standard.sidak(middle) > p else (low, middle)
    return low


def _value(text: str, where: str) -> float:
    text = text.strip()
    if not text:
        raise ValueError(f'{where}: blank; every day needs a return, 0 if nothing moved')
    number = text[:-1].strip() if text.endswith('%') else text
    if not re.fullmatch(r'[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?', number):
        raise ValueError(f'{where}: {text[:40]!r} is not a return; write 0.012 or 1.2%')
    value = float(number) / (100 if text.endswith('%') else 1)
    if not value > -1:
        raise ValueError(f'{where}: {text} loses 100% or more, which no day can'
                         + ('' if text.endswith('%') else f'; if you meant percent, write {text}%'))
    if not math.isfinite(value) or (value > 1 and not text.endswith('%')):
        raise ValueError(f'{where}: {text} is a gain of over 100% in a day; if you meant percent, write {text}%')
    return value


def read(path: Path) -> dict:
    """The columns of a CSV of daily returns: ``date`` as dates, the rest as fractions. Raises ValueError with one
    line that names the line and column."""
    path = Path(path)
    try:
        with path.open(newline='', encoding='utf-8-sig') as handle:
            reader = csv.reader(handle)
            header = [name.strip().lower() for name in next(reader, [])]
            for mark, called in ((';', 'semicolons'), ('\t', 'tabs')):
                if len(header) == 1 and mark in header[0]:
                    raise ValueError(f'line 1: {called} split the columns; save the file with commas between them')
            missing = [name for name in REQUIRED if name not in header]
            if missing:
                raise ValueError(f'line 1: missing column {", ".join(missing)}; the header needs {",".join(REQUIRED)}')
            names = [*REQUIRED, *([HIGH_COST] if HIGH_COST in header else [])]
            twice = [name for name in names if header.count(name) > 1]
            if twice:
                raise ValueError(f'line 1: column {twice[0]} appears twice')
            columns: dict = {name: [] for name in names}
            for row in reader:
                if not any(cell.strip() for cell in row):
                    continue
                line = f'line {reader.line_num}'
                if len(row) > len(header):
                    raise ValueError(f'{line}: more values than the header has columns; write decimals with a point')
                cells = dict(zip(header, row + [''] * (len(header) - len(row))))
                text = cells['date'].strip()
                try:
                    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
                        raise ValueError
                    day = date.fromisoformat(text)
                except ValueError:
                    raise ValueError(f'{line}, column date: {text[:40]!r} is not a date like 2025-01-31') from None
                if columns['date']:
                    before = columns['date'][-1]
                    if day == before:
                        raise ValueError(f'{line}, column date: {day} appears twice')
                    if day < before:
                        raise ValueError(f'{line}, column date: {day} comes after {before}; sort oldest first')
                    if day - before > timedelta(days=1):
                        raise ValueError(f'{line}, column date: {day} follows {before}; give every day a row, '
                                         'with 0 for a shut market')
                columns['date'].append(day)
                for name in names[1:]:
                    columns[name].append(_value(cells[name], f'{line}, column {name}'))
    except UnicodeDecodeError:
        raise ValueError(f'{path.name} is not UTF-8 text; in Excel, save it as "CSV UTF-8"') from None
    except csv.Error as exc:
        raise ValueError(f'{path.name} is not a CSV: {exc}') from None
    if len(columns['date']) < MIN_DAYS:
        raise ValueError(f'{len(columns["date"])} days are too few to judge; give at least {MIN_DAYS}')
    return columns
