"""The schema and selected settings of a published market trial.

A registration commits to the complete set of choices. Each replay uses the opening's
one choice for the portfolio and for each of its components.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace

from . import record
from . import windows as stores
from ._prices import DIP_LOWS, FLUSH_RISE_DAYS, LONG_FIRST_DISJOINT, RESIDUAL_MIN_DAYS, _bars, _number
from .score import _count
from .standard import MAX_CELLS, SHORTS
from .windows import EXTRAS

OPTIONAL = ('markets', 'gates', *EXTRAS)
SCALE_DAYS = 60
SCALE_MOST = 1.5
SCALE_LEAST = 0.25
SCALE_BAND = 0.1
SCALE_HELD = SCALE_MOST / (1 - SCALE_BAND)
MAX_LEVERAGE = 3.0


MAX_WARMUP_DAYS = 730
FLOW_BASE_DAYS = 30
SLEEVE_DEPTH = 2
CLASSES = ('Crypto', 'Stocks', 'Indices', 'Commodities', 'FX', 'Rates')
LEAST = {
    'n': 2,
    'fast': 2,
    'slow': 2,
    'days': 1,
    'top': 1,
    'gate_days': 0,
    'hold': 1,
    'z_days': 2,
    'bars': 1,
    'every': 1,
    'target_vol_pct': 0,
    'pairs': 1,
}
NUMBERS = ('k', 'q', 'entry', 'exit', 'trail_pct', 'fall_pct', 'drop_pct', 'share')
RANKS = ('strength', 'low_vol', 'declared')
REBALANCES = ('bar', 'day', 'week', 'month')
METRICS = ('window_wins', 'excess_sharpe', 'calmar')
SIDES = ('long', 'long_short')
SCHEMA = {
    'properties': {
        'family',
        'interval',
        'grid',
        'metric',
        'construction',
        'warmup_days',
        'sides',
        'markets',
        'gates',
        *EXTRAS,
    }
}
FAMILIES = {
    'breakout': ('n',),
    'breakout-trail': ('n', 'trail_pct'),
    'momentum': ('n',),
    'listing': ('n', 'days'),
    'sma': ('n',),
    'sma-cross': ('fast', 'slow'),
    'xsmom': ('days', 'top', 'gate_days'),
    'hold': ('n',),
    'burst': ('k', 'hold', 'z_days', 'trigger'),
    'flush': ('bars', 'fall_pct', 'drop_pct', 'hold'),
    'dips': ('n',),
    'flow': ('signal', 'bars', 'every', 'q'),
    'carry': ('days', 'q'),
    'residual': ('factor', 'days', 'score', 'trade', 'q'),
    'revert': ('stretch', 'n', 'scope', 'entry', 'exit', 'hold'),
    'sleeves': ('target_vol_pct',),
}
CONSTRUCTIONS = {
    'equal': (),
    'slots': ('slots', 'rank', 'rank_days'),
    'inverse_vol': ('vol_days', 'rebalance'),
    'vol_target': ('vol_days', 'rebalance', 'target_vol_pct'),
    'slot_vol_target': (
        'slots',
        'rank',
        'rank_days',
        'vol_days',
        'rebalance',
        'target_vol_pct',
        'band_pct',
        'breadth_days',
        'breadth_floor_pct',
        'breadth_full_pct',
    ),
    'legs': (),
    'sleeves': ('vol_days', 'rebalance', 'floor_vol_pct', 'min_days', 'risk_days', 'risk_floor_pct', 'max_gross'),
}
GATES = {
    'btc_sma': ('days',), 'btc_fall': ('days', 'max_fall_pct'),
    'breadth': ('days', 'min_pct'), 'funding': ('days', 'max_apr_pct'),
}
CHOICES = {
    'trigger': ('own', 'btc', 'either'),
    'signal': ('av+', 'av-', 'condrev', 'ti+', 'ti-'),
    'stretch': ('z', 'rsi'),
    'scope': ('own', 'relative'),
    'factor': ('btc', 'btc_eth', 'universe'),
    'score': ('cum', 'z'),
    'trade': ('revert', 'trend'),
}


class ProcedureError(ValueError):
    """A procedure the standard cannot run as declared."""


@dataclass(frozen=True)
class Procedure:
    family: str
    interval: str
    grid: tuple
    metric: str
    construction: dict
    warmup_days: int
    sides: str
    markets: tuple = ()
    gates: tuple = ()
    liquid: dict = field(default_factory=dict)
    lag: int = 0
    shorts: dict = field(default_factory=dict)
    sleeves: tuple = ()  # (name, Procedure) pairs, in the order declared
    classes: tuple = ()
    store: str = ''
    tranches: int = 0
    costs: int = 0
    replay: int = 0

    def __post_init__(self):
        if self.store not in ('', record.HYPERLIQUID) or type(self.costs) is not int or self.costs != 0:
            raise ProcedureError('unsupported market or cost model')
        if type(self.replay) is not int or self.replay not in (0, stores.NEW_REPLAY) or any(
            child.replay != self.replay for _, child in self.sleeves
        ):
            raise ProcedureError('unsupported replay or nested market clock')
        if self.replay and self.sleeves:
            allowed = {'kind', *CONSTRUCTIONS['sleeves'], 'halflife_days', 'book_vol_pct', 'top_per_side'}
            if any(child.sleeves for _, child in self.sleeves) or self.construction.keys() - allowed:
                raise ProcedureError('replay 5 needs a single layer of long rules')
        elif self.replay and (
            self.family not in (
                'hold', 'breakout', 'breakout-trail', 'sma', 'sma-cross', 'momentum', 'revert', 'burst',
                'xsmom', 'flush', 'dips', 'residual', 'listing',
            )
            or self.construction.get('kind') not in ('equal', 'slots', 'inverse_vol', 'vol_target', 'slot_vol_target')
            or self.sides != 'long' or self.shorts
            or any(not isinstance(m, str) or not re.fullmatch(r'(?:[a-z0-9]{1,10}:)?[a-zA-Z0-9_.-]{1,20}', m)
                   or self.store and ':' in m for m in self.markets)
        ):
            raise ProcedureError('replay 5 needs a supported long rule and allocation')
        if self.family in ('sma-cross', 'breakout-trail', 'flush', 'dips', 'residual', 'listing') and not self.replay:
            raise ProcedureError(f'{self.family} needs replay 5')
        if self.family not in FAMILIES:
            raise ProcedureError(f'unknown family {self.family!r}')
        if self.metric not in METRICS or self.sides not in SIDES:
            raise ProcedureError(f'metric must be one of {METRICS} and sides one of {SIDES}')
        if not 1 <= len(self.grid) <= MAX_CELLS:
            raise ProcedureError(f'a grid holds 1 to {MAX_CELLS} cells, not {len(self.grid)}')
        if len({json.dumps(c, sort_keys=True) for c in self.grid}) != len(self.grid):
            raise ProcedureError('a grid cell is repeated')
        for cell in self.grid:
            if set(cell) != set(FAMILIES[self.family]):
                raise ProcedureError(f'{self.family} cells hold exactly {FAMILIES[self.family]}')
            for p, v in cell.items():
                if not (
                    v in CHOICES[p]
                    if p in CHOICES
                    else _number(v) and (0 <= v if p == 'exit' else 0 < v) and (p != 'q' or v <= 0.5)
                    if p in NUMBERS
                    else _count(v) and v >= LEAST[p]
                ):
                    raise ProcedureError(
                        f'{cell}: {p} is '
                        + (
                            f'one of {CHOICES[p]}'
                            if p in CHOICES
                            else 'a positive number, a share at most 0.5'
                            if p in NUMBERS
                            else f'a whole number from {LEAST[p]}'
                        )
                    )
            if self.family == 'residual' and cell['days'] < RESIDUAL_MIN_DAYS:
                raise ProcedureError(f'{cell}: a residual regresses on at least {RESIDUAL_MIN_DAYS} days')
            if self.family == 'sma-cross' and cell['fast'] >= cell['slow']:
                raise ProcedureError(f'{cell}: the fast average must be shorter than the slow one')
            if self.family == 'breakout-trail' and cell['trail_pct'] >= 100:
                raise ProcedureError(f'{cell}: trail_pct must be above 0 and below 100')
            if self.family == 'revert' and not (
                cell['exit'] < cell['entry'] and (cell['stretch'] != 'rsi' or cell['entry'] <= 50)
            ):
                raise ProcedureError(
                    f'{cell}: revert exits closer to zero than it enters, and an rsi stretch is at '
                    'most 50 points from 50'
                )
        c = self.construction
        kind = c.get('kind')
        named = {'kind', *CONSTRUCTIONS.get(kind, ())}
        if self.interval not in ('1h', '2h', '4h', '1d') or any(p.interval != self.interval for _, p in self.sleeves):
            raise ProcedureError('unsupported bar clock')
        if not _count(self.tranches) or self.tranches and not (
            self.replay and self.tranches >= 2 and int(stores.bars_per_day(self.interval)) % self.tranches == 0
        ):
            raise ProcedureError('tranches must split the bars per day into at least two equal groups on replay 5')
        optional = {'halflife_days'} if 'vol_days' in named else {'rank_ties'} if kind == 'legs' else set()
        optional.add('book_vol_pct')
        if kind == 'sleeves':
            optional.add('top_per_side')
        if 'book_vol_pct' in c and not (_number(c['book_vol_pct']) and 0 < c['book_vol_pct'] <= 100):
            raise ProcedureError('invalid book_vol_pct')
        if 'top_per_side' in c and not (_count(c['top_per_side']) and c['top_per_side'] >= 1):
            raise ProcedureError('invalid top_per_side')
        if kind not in CONSTRUCTIONS or not named <= set(c) <= named | optional:
            raise ProcedureError('unsupported allocation options')
        if 'rank_ties' in c and (self.family not in ('flow', 'carry') or c['rank_ties'] != LONG_FIRST_DISJOINT):
            raise ProcedureError('unsupported ranking')
        if (self.family == 'sleeves') != bool(self.sleeves) or bool(self.sleeves) != (kind == 'sleeves'):
            raise ProcedureError('the sleeves do not match their construction')
        if kind == 'sleeves' and not (
            all(_number(c[f]) and c[f] > 0 for f in ('floor_vol_pct', 'risk_floor_pct'))
            and all(_count(c[f]) for f in ('min_days', 'risk_days'))
            and 2 <= c['min_days'] <= min(c['vol_days'], c['risk_days'])
            and _number(c['max_gross'])
            and 0 < c['max_gross'] <= MAX_LEVERAGE
        ):
            raise ProcedureError(
                f'sleeves needs positive floor_vol_pct and risk_floor_pct, min_days from 2 to '
                f'vol_days and risk_days, and max_gross in (0, {MAX_LEVERAGE:g}]'
            )
        if c.get('rank') == 'declared' and not self.markets:
            raise ProcedureError("the declared rank is the order of the procedure's markets, and it names none")
        if self.family == 'hold' and self.sides != 'long':
            raise ProcedureError('hold is long: its short leg would cancel it')
        if kind == 'inverse_vol' and not self.replay:
            raise ProcedureError('inverse_vol needs replay 5')
        if self.family == 'dips' and kind != 'inverse_vol':
            raise ProcedureError('dips needs inverse_vol')
        if self.family == 'listing' and (self.interval != '1d' or self.liquid):
            raise ProcedureError('listing needs daily closes without an opening liquidity ranking')
        if self.family in ('flush', 'residual', 'listing') and kind not in ('slots', 'vol_target', 'slot_vol_target'):
            raise ProcedureError(f'{self.family} needs slots, vol_target or slot_vol_target')
        if self.family == 'xsmom' and kind in ('equal', 'inverse_vol'):
            # Both size over every market of the window, so holding the top k would invest about k/N.
            raise ProcedureError('xsmom is built with slots, vol_target, slot_vol_target or legs')
        if (self.family in ('flow', 'carry') and kind != 'legs') or (kind == 'legs' and self.sides != 'long_short'):
            raise ProcedureError('flow and carry are built as legs, and legs are long_short')
        if not (all(isinstance(m, str) and m for m in self.markets) and len(set(self.markets)) == len(self.markets)):
            raise ProcedureError('markets are distinct market names')
        if not (
            all(isinstance(k, str) for k in self.classes)
            and list(self.classes) == [k for k in CLASSES if k in self.classes]
        ):
            # One order, so one universe has one hash.
            raise ProcedureError(f'classes are distinct asset classes in the order {list(CLASSES)}')
        if 'slots' in c and not (
            _count(c['slots'])
            and c['slots'] >= 1
            and c['rank'] in RANKS
            and _count(c['rank_days'])
            and c['rank_days'] >= 1
        ):
            raise ProcedureError('slots needs a slot count, a rank in RANKS and rank_days of at least 1')
        if 'vol_days' in c and not (_count(c['vol_days']) and c['vol_days'] >= 2 and c['rebalance'] in REBALANCES):
            raise ProcedureError('volatility weights need vol_days of at least 2 and a rebalance in REBALANCES')
        if 'halflife_days' in c and not (_number(c['halflife_days']) and 0 < c['halflife_days'] <= c['vol_days']):
            raise ProcedureError('halflife_days is above 0 and at most vol_days')
        if 'target_vol_pct' in c and not (_number(c['target_vol_pct']) and c['target_vol_pct'] > 0):
            raise ProcedureError(f'{kind} needs a positive target_vol_pct')
        if kind == 'slot_vol_target' and not (
            _number(c['band_pct'])
            and 0 <= c['band_pct'] < 100
            and _count(c['breadth_days'])
            and c['breadth_days'] >= 0
            and _number(c['breadth_floor_pct'])
            and _number(c['breadth_full_pct'])
            and 0 <= c['breadth_floor_pct'] <= c['breadth_full_pct'] <= 100
        ):
            raise ProcedureError(
                'slot_vol_target needs band_pct in [0, 100), breadth_days of 0 or more and '
                '0 <= breadth_floor_pct <= breadth_full_pct <= 100'
            )
        for gate in self.gates:
            if (
                not isinstance(gate, dict)
                or not isinstance(gate.get('kind'), str)
                or gate['kind'] not in GATES
                or set(gate) != {'kind', *GATES[gate['kind']]}
            ):
                raise ProcedureError(f'gate {gate} must be one of {list(GATES)} with exactly its fields')
            if not (_count(gate['days']) and gate['days'] >= 1) or not all(
                _number(gate[f]) for f in ('min_pct', 'max_apr_pct', 'max_fall_pct', 'level') if f in gate
            ):
                raise ProcedureError(f'{gate}: days is a whole number of at least 1, and the levels are numbers')
            if gate['kind'] == 'btc_fall' and not (
                self.replay and gate['days'] >= 2 and 0 < gate['max_fall_pct'] < 100
            ):
                raise ProcedureError('btc_fall needs replay 5, at least two days and a fall above 0 and below 100')
            if gate['kind'] == 'breadth' and not 0 <= gate['min_pct'] <= 100:
                raise ProcedureError(f'{gate}: min_pct is a share of the universe, 0 to 100')
        if len({(g['kind'], g.get('series')) for g in self.gates}) != len(self.gates):
            raise ProcedureError('a gate kind is repeated (a signal gate: its series)')
        if self.liquid and not (
            set(self.liquid) == {'markets', 'days'} and all(_count(v) and v >= 1 for v in self.liquid.values())
        ):
            raise ProcedureError('liquid names a number of markets and of days, each at least 1')
        if self.lag not in (0, 1) or isinstance(self.lag, bool):
            raise ProcedureError('lag is 0 or 1 bar')
        if self.shorts and (
            self.sides != 'long_short'
            or not set(self.shorts) <= set(SHORTS)
            or not all(_number(v) and 0 < v <= 100 for k, v in self.shorts.items() if k != 'min_age_days')
            or not (_count(self.shorts.get('min_age_days', 0)) and self.shorts.get('min_age_days', 0) >= 0)
        ):
            raise ProcedureError(
                f'shorts holds some of {list(SHORTS)} on a long_short procedure: cap_pct and '
                'squeeze_pct in (0, 100], min_age_days a whole number'
            )
        if self.sleeves:
            self._check_sleeves()
        if not _count(self.warmup_days) or not 1 <= self.warmup_days <= MAX_WARMUP_DAYS:
            raise ProcedureError(f'warmup_days is a whole number of days from 1 to {MAX_WARMUP_DAYS}')
        if self.warm_bars < self.lookback:
            raise ProcedureError(
                f'warmup_days {self.warmup_days} is shorter than the {self.lookback} bars this procedure reads'
            )

    def _check_sleeves(self):
        names = [n for n, _ in self.sleeves]
        if (
            not all(isinstance(n, str) and n for n in names)
            or len(set(names)) != len(names)
            or not all(isinstance(p, Procedure) for _, p in self.sleeves)
        ):
            raise ProcedureError('sleeves are procedures under distinct names')
        procs = [p for _, p in self.sleeves]
        if self.markets or self.liquid or self.lag or self.shorts or self.classes or self.store:
            raise ProcedureError('a portfolio names no markets, liquid, lag, shorts, classes or store: its sleeves do')
        if any(g['kind'] not in ('btc_sma', 'btc_fall') for g in self.gates):
            raise ProcedureError('unsupported portfolio gate')
        if any(p.tranches for p in procs):
            raise ProcedureError('only the whole portfolio can have tranches')
        if self.warmup_days != max(p.warmup_days for p in procs):
            raise ProcedureError("a portfolio's warmup_days is its longest sleeve's")
        if (self.sides == 'long_short') != any(p.sides == 'long_short' for p in procs):
            raise ProcedureError('a portfolio is long_short exactly when a sleeve is')
        if self.depth > SLEEVE_DEPTH:
            raise ProcedureError('unexpected portfolio nesting')

    @property
    def lists(self) -> bool:
        return self.family == 'listing' or any(p.lists for _, p in self.sleeves)

    @property
    def depth(self) -> int:
        return 1 + max(p.depth for _, p in self.sleeves) if self.sleeves else 0

    @property
    def trade_gross(self):
        if 'top_per_side' in self.construction:
            return self.unconcentrated.limits['max_gross']
        if 'book_vol_pct' in self.construction:
            return self.unscaled.trade_gross * SCALE_HELD
        return self.construction.get('max_gross', 1.0)

    @property
    def untranched(self):
        return replace(self, tranches=0)

    @property
    def unscaled(self):
        return replace(self, construction={k: v for k, v in self.construction.items() if k != 'book_vol_pct'})

    @property
    def unconcentrated(self):
        return replace(self, construction={k: v for k, v in self.construction.items() if k != 'top_per_side'})

    @property
    def limits(self):
        if self.tranches:
            return {**self.untranched.limits, 'short_cap': 0.0}  # Only long books can use tranches here.
        if 'top_per_side' in self.construction:
            return self.unconcentrated.limits
        if 'book_vol_pct' in self.construction:
            lim = self.unscaled.limits
            return {**lim, 'max_gross': lim['max_gross'] * SCALE_HELD}
        if self.sleeves:
            squeeze = max(p.limits['squeeze_pct'] for _, p in self.sleeves)
            return dict(max_gross=self.construction['max_gross'] * (1 + squeeze / 100), squeeze_pct=squeeze)
        squeeze = float(self.short_rules.get('squeeze_pct', 0.0))
        return dict(max_gross=self.trade_gross * (1 + squeeze / 100), squeeze_pct=squeeze)

    @property
    def panel_inputs(self) -> list[str]:
        """The extra market inputs that can affect any of this procedure's cells, including its sleeves."""
        fields = {'extra_fee_bps'}
        if self.liquid or self.family == 'flow':
            fields.add('volume')
        if self.family == 'flow' and any(cell['signal'].startswith('ti') for cell in self.grid):
            fields.add('taker')
        if self.classes:
            fields.add('classes')
        for _, sleeve in self.sleeves:
            fields.update(sleeve.panel_inputs)
        return sorted(fields)

    @property
    def warm_bars(self) -> int:
        return _bars(self.warmup_days, self.interval)

    @property
    def lookback(self) -> int:
        """The most bars of history any decision of this procedure reads, signal and construction."""
        if self.sleeves:  # the combiner reads the sleeves' own curves, not bars; its gate reads BTC's
            width = stores.width_ms(self.interval)
            return max(
                [p.lookback * (stores.width_ms(p.interval) // width) for _, p in self.sleeves]
                + [_bars(g['days'], self.interval) + 1 for g in self.gates]
            )
        bars = lambda days: _bars(days, self.interval)  # noqa: E731
        if self.family == 'xsmom':
            need = max(bars(max(c['days'], c['gate_days'])) for c in self.grid)
        elif self.family == 'burst':
            need = max(bars(c['z_days']) + 1 for c in self.grid)
        elif self.family == 'flush':
            need = max(*(c['bars'] for c in self.grid), bars(FLUSH_RISE_DAYS + 1)) + 1
        elif self.family == 'dips':
            need = max(DIP_LOWS) * max(c['n'] for c in self.grid)
        elif self.family == 'flow':
            need = max(c['bars'] for c in self.grid) + bars(FLOW_BASE_DAYS)
        elif self.family in ('carry', 'residual'):
            need = max(bars(c['days']) + 1 for c in self.grid)
        else:
            need = max(c['slow'] if self.family == 'sma-cross' else c['n'] for c in self.grid)
        c = self.construction
        # A signal or market gate reads its series' history, not the market's bars, so it asks no warm-up of a market;
        # nor does a beta hedge, which reads what there is of its BETA_DAYS and holds 1 with fewer than half.
        days = max(
            [c.get(f, 0) for f in ('rank_days', 'vol_days', 'breadth_days', 'liquid_days')]
            + [g['days'] for g in self.gates if g['kind'] not in ('signal', 'market')]
            + [self.liquid.get('days', 0)]
        )
        return max(need, _bars(days, self.interval) + 1)

    @property
    def short_rules(self) -> dict:
        """What the short leg obeys (``SHORTS`` overridden by ``shorts``); empty for a long procedure."""
        return {**SHORTS, **self.shorts} if self.sides == 'long_short' and not self.sleeves else {}

    @property
    def ungated(self) -> Procedure:
        """This portfolio without its gates: the book ``gated`` holds while they are open."""
        return replace(self, gates=())

    def pinned(self, cell: dict) -> Procedure:
        """This procedure trading one cell (a portfolio's cell also names each sleeve's, under ``sleeves``)."""
        if not self.sleeves:
            if cell not in self.grid:
                raise ProcedureError(f"{cell} is not a cell of this procedure's grid")
            return replace(self, grid=(dict(cell),))
        own = {k: v for k, v in cell.items() if k != 'sleeves'}
        inner = cell.get('sleeves') or {}
        if own not in self.grid or set(inner) != {n for n, _ in self.sleeves}:
            raise ProcedureError(f"a portfolio's cell is one of its grid with a cell for every sleeve, not {cell}")
        return replace(self, grid=(own,), sleeves=tuple((n, p.pinned(inner[n])) for n, p in self.sleeves))

    def to_json(self) -> dict:
        """The procedure's document; an extra it does not use is left out, so older documents are unchanged."""
        extras = {
            'liquid': dict(self.liquid),
            'lag': self.lag,
            'shorts': dict(self.shorts),
            'sleeves': [{'name': n, 'procedure': p.to_json()} for n, p in self.sleeves],
            'classes': list(self.classes),
            'store': self.store,
            'tranches': self.tranches,
            'costs': self.costs,
            'replay': self.replay,
        }
        return {
            'family': self.family,
            'interval': self.interval,
            'grid': [dict(c) for c in self.grid],
            'metric': self.metric,
            'construction': dict(self.construction),
            'warmup_days': self.warmup_days,
            'sides': self.sides,
            'markets': list(self.markets),
            'gates': [dict(g) for g in self.gates],
            **{k: v for k, v in extras.items() if v},
        }

    @classmethod
    def from_json(cls, doc, *, venue: str | None = None) -> Procedure:
        """Read the entire registration before selecting the cell.

        A document may leave out an empty ``markets``, ``gates`` or any of ``EXTRAS``, as one recorded before
        they existed does.
        """
        keys = SCHEMA['properties']
        if not isinstance(doc, dict) or not keys - set(OPTIONAL) <= set(doc) <= keys:
            raise ProcedureError(f'a procedure holds exactly {list(keys)}, less {OPTIONAL} when empty')
        doc = {
            **{k: [] for k in ('markets', 'gates', 'sleeves', 'classes')},
            'liquid': {},
            'lag': 0,
            'shorts': {},
            'store': '',
            'tranches': 0,
            'costs': 0,
            'replay': 0,
            **doc,
        }
        if not all(isinstance(doc[k], str) for k in ('family', 'interval', 'metric', 'sides', 'store')):
            raise ProcedureError('family, interval, metric, sides and store are strings')
        if not (
            isinstance(doc['grid'], list)
            and all(isinstance(c, dict) for c in doc['grid'])
            and isinstance(doc['construction'], dict)
            and isinstance(doc['markets'], list)
            and isinstance(doc['gates'], list)
            and all(isinstance(g, dict) for g in doc['gates'])
            and isinstance(doc['liquid'], dict)
            and isinstance(doc['shorts'], dict)
            and isinstance(doc['sleeves'], list)
            and isinstance(doc['classes'], list)
            and all(isinstance(s, dict) and set(s) == {'name', 'procedure'} for s in doc['sleeves'])
        ):
            raise ProcedureError(
                'grid, gates and sleeves are lists of objects, markets and classes lists and '
                'construction, liquid and shorts objects'
            )
        if not all(
            isinstance(k, str)
            for k in [
                *doc['construction'],
                *(p for c in doc['grid'] for p in c),
                *(p for g in doc['gates'] for p in g),
                *doc['liquid'],
                *doc['shorts'],
            ]
        ):
            raise ProcedureError('parameter, gate and construction names are strings')
        if not all(isinstance(doc['construction'].get(f, ''), str) for f in ('kind', 'rank', 'rebalance')):
            raise ProcedureError('kind, rank and rebalance are strings')
        if not all(isinstance(v, (str, int, float)) for c in doc['grid'] for v in c.values()):
            raise ProcedureError('parameter values are numbers or names')
        proc = cls(
            **{
                **doc,
                'grid': tuple(dict(c) for c in doc['grid']),
                'construction': dict(doc['construction']),
                'markets': tuple(doc['markets']),
                'gates': tuple(dict(g) for g in doc['gates']),
                'liquid': dict(doc['liquid']),
                'shorts': dict(doc['shorts']),
                'classes': tuple(doc['classes']),
                'sleeves': tuple((s['name'], cls.from_json(s['procedure'], venue=venue)) for s in doc['sleeves']),
            }
        )
        if proc.replay and venue != record.HYPERLIQUID_ALL and any(':' in m for m in proc.markets):
            raise ProcedureError('a named builder market needs a combined archive')
        return proc

    @property
    def hash(self) -> str:
        return record._procedure_hash(self.to_json())
