# Run the numerical screen

[Archon](../README.md) · [The rules](standard.md) · [Daily returns](your-own-strategy.md)

The desk scores a portfolio at two costs. It also checks whether Bitcoin, the S&P 500 and cash explain
the result. If you already have daily returns and the totals at both costs, you can run those calculations
on your own computer. The functions in `score` come from the same source as the desk's screen.

From a copy of this repository, install the optional NumPy tools in a virtual environment.

```sh
python -m pip install '.[replay]'
```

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
