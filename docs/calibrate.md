# Run the numerical screen

[Archon](../README.md) · [The rules](standard.md) · [Daily returns](your-own-strategy.md)

The desk scores a portfolio at two costs. It also checks whether Bitcoin, the S&P 500 and cash explain
the result. If you already have daily returns and the totals at both costs, you can run those calculations
on your own computer. The functions in `score` come from the same source as the desk's screen.

From the repository root, install the optional NumPy tools with Python 3.10 or later.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install '.[replay]'
```

Run the five Python examples in order in one session or save them together as a single script.
They create their own data and reuse arrays from earlier examples. [Replaying a closed trial](panels.md#try-the-first-closed-trial)
uses two files from that trial.

## Follow a made-up example

These arrays stand for aligned days. Use daily log returns as fractions and the three totals at each
cost as percentages. A drawdown is negative. For real data the totals must come from your two costed
curves. The numbers here are invented to show which inputs go where.

```python
import numpy as np
from archon_judge import calibrate, score

rng = np.random.default_rng(7)
btc, spx, other = rng.normal(0, 0.01, (3, 600))
book = 0.4 * btc + 0.2 * spx + other
hold = np.logaddexp(btc, spx) - np.log(2)
levels = {
    str(score.FEE_BPS): dict(return_pct=18, drawdown_pct=-9, cash_return_pct=7),
    str(score.STRESS_FEE_BPS): dict(return_pct=15, drawdown_pct=-10, cash_return_pct=7),
}
answer = score.rule(levels, book - hold, book, btc, spx, 30)
print(answer["r1"], answer["s2"]["cut"], answer["listable"])
```

Here 30 is the number of independent tries. The book and its excess over the hold use the ordinary
cost. The screen needs both benchmarks. Pass `None` for a missing benchmark and the result cannot
pass. The [record](record.md) explains which tries count. Running this example creates no entry.

## Keep a market day together

A funding payment belongs to the price move it accompanied. Sample the same row of every market's
return and funding at once. Blocks keep nearby days together. The following example uses the same
made-up days, with a small funding cost and no planted edge.

```python
moves = np.column_stack((btc, spx))
funding = np.zeros_like(moves)
funding[:, 0] = 0.0001
prices, charges = calibrate.generate(rng, moves, funding, 300, 0.0, 0.0)
assert prices.shape == charges.shape == (300, 2)
assert np.all(charges[-1] == 0)
```

The first simulated price is 100. Each charge applies to the position held from that row to the next,
so the last row owes nothing. `calibrate.stationary` returns the sampled indices separately if you
want to inspect the sampling rule. Give it a fresh generator with the same starting state to reproduce
the draw.

The generator can also add a chosen effect after a 60-day warm-up. It uses a 30-day
breakout, subtracts the supplied average share held and applies the effect only to the columns you
select with `planted`. Keep benchmark columns at zero in that mask. The example supplies zero effect.

`calibrate.rates` summarizes repeated screens you supply. It counts gains, the Early floor and how
often a row clears the cut for each trial count. Changing the random seed changes the paths. A simulated
pass tells you about the test you ran. It does not establish a strategy's live return.

## Start with closes and funding

If you have prices, use `study.source` to make the paired rows. Here each market has a close
every four hours. The third market has one gap in its funding history, so it drops out.
The other two markets and the index give us three columns for each of two complete days.

```python
from archon_judge import study

grid = 1_704_240_000_000 + np.arange(13) * (score.DAY_MS // 6)  # Starts at midnight UTC on 3 January 2024.
close = 100.0 + np.arange(13)[:, None] * np.array([1.0, 2.0, 3.0])
paid = np.full(close.shape, 0.0001)
observed = np.ones(close.shape, bool)
known = np.ones(close.shape, bool)
known[4, 2] = False
known[-1] = False
first = np.zeros(3, int)
daily, charges, labels = study.source(
    ["BTC", "other", "third"], grid, close, paid, interval="4h", since_ms=grid[0],
    first=first, last=np.full(3, 12), funded=first, observed=observed, funding_known=known,
    spx={grid[0]: 100.0, grid[6]: 102.0, grid[12]: 101.0},
)
assert labels == ["BTC", "other", "spx"] and daily.shape == charges.shape == (2, 3)
```

Give UTC times in milliseconds. For each market, `first`, `last` and `funded` are the row numbers
of its first close, last close and first funded move, starting at zero. A price needs an observation
at every close, including both ends. Funding on row `i` covers the move to row `i + 1`, so the
last row needs no payment. Supply both Boolean arrays. A trading flag cannot tell you whether
the funding is known. At least two markets must cover the whole span.

By default each step runs from one UTC midnight to the next, starting on or after `since_ms`.
Use `step_ms` for another whole number of bars. Give each S&P 500 close the stamp of the UTC
midnight after its session. Weekends and holidays carry the previous session's close. Omit
`spx` to leave the index out. An incomplete index raises `ValueError`.

The default `drift="removed"` subtracts each column's mean log return, including the index's.
Use `"kept"` to keep the original moves or `"flipped"` to reverse the mean. Funding stays the
same. For a daily study, pass `labels, daily, charges` after the rule in `study.run`.

## How often does a rule pass?

Try a rule on several simulated histories. This example keeps the three made-up series from above,
removes the average move from each column and charges funding on the two markets. Each row pairs
one day's log returns with funding over that same day. The order of the names must match the columns.

```python
rule = dict(family="momentum", interval="1d", grid=[dict(n=4), dict(n=11)],
            metric="window_wins", construction=dict(kind="equal"), warmup_days=41, sides="long")
names = ["BTC", "other", "spx"]
moves = np.column_stack((btc, other, spx))
moves -= moves.mean(axis=0)
funding = np.zeros_like(moves)
funding[:, :2] = 0.0001
result = study.run(rule, names, moves, funding, desks=3, seed=25, paths=1)
base = result["levels"][0]
print(base["desks"], base["r1"], base["rows"][0]["picks"])
```

Each desk here is one simulated history. The rule chooses between two settings using only earlier
observations. It repeats the selection at the higher cost. The first level has no added effect.
The result gives the fraction that cleared the screen at both costs (`r1`) and each run's seed,
ordinary-cost choices, daily test and higher-cost returns for the rule and its hold. Three runs
demonstrate the calculation. They are too few to estimate a pass rate precisely.

Every market in the simulation can trade at every generated close. Under rule 5, a sleeve
that loses all its capital stays out of the market. Its next allocation stays in cash.

`BTC` supplies the Bitcoin benchmark and remains a traded market. Lowercase `spx` supplies only
the S&P 500 benchmark and must have zero funding. The simulator samples its moves with the markets,
including on synthetic weekends. Omit a benchmark and a run cannot clear the full screen. Other
markets become anonymous. Supply a daily rule without named markets or extra inputs such as volume.
The simulator keeps any average move you leave in the input.

### Add an effect and measure it

Choose a single long rule as a control. The generator still adds the breakout effect described
above. The control measures the annualized Sharpe of its daily log return above the hold. The
solver tries to reach the requested value on separate paths before it tests the original rule.

```python
one = dict(rule, family="breakout", grid=[dict(n=21)])
test = study.run(rule, names, moves, funding, desks=3, seed=25, paths=2,
                 sharpes=[1.0], observer=study.control(one))
effect = test["levels"][1]
print(effect["reached"], effect["measured_sharpe"], effect["r1"])
```

Read `reached` with `measured_sharpe`. If the baseline already exceeds the target or the measured
effect stops rising before it reaches the target, the result reports `False` and the effect it
actually used. If the share held by the control fails to settle, the study raises `ValueError`.
For a custom control, pass a function that takes simulated closes and funding without the index
and returns a one-dimensional array of daily log excess returns and the average share held long.

Keep the input arrays, rule, control and seed to reproduce a run. Each level starts 10,000 seeds
after the previous one, so use at most 10,000 desks per level when comparing effects. The study
creates no record entry.
