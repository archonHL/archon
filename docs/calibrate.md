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

Run the four Python examples in order in one session or save them together as a single script.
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

## How often does a rule pass?

Try a rule on several simulated histories. This example keeps the three made-up series from above,
removes the average move from each column and charges funding on the two markets. Each row pairs
one day's log returns with funding over that same day. The order of the names must match the columns.

```python
from archon_judge import study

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
