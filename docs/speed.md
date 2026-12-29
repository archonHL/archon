# Time a price rule

The quickest way to test a change is to run the same prices through both versions on one computer.
A change can be faster and still make a different decision on a tie. This check compares every
decision before it reports a time.

From a checkout, install the extra in a virtual environment and run the example.

```sh
python -m pip install '.[replay]'
archon-judge speed
```

The single-market example (`fixture`) covers 33,616 decisions. It includes repeated decimal prices, reversals and a move of
one floating point step. Each of four rules runs on each series and its negative. The negative
series tests the same calculation used for the short side. The example reads no account or network.

The separate `panel_fixture` times eleven long calculations on the same 64 closes across three
markets. A burst can follow the market itself, Bitcoin or either. The comparison also includes
a trailing breakout, a hold, mean reversion relative to the other markets, weekly momentum,
buys after a selloff (`flush`), stepped purchases (`dips`) and weekly rankings after accounting
for the average market move (`residual`). Daily panels also check momentum just after listing
(`listing`). Intraday panels use the other ten calculations. The example checks all 2,112 values, including zeros before
a market is ready and fractional purchases. The inputs include a later listing, a missing trade, a delayed
funding start and a market that stops trading. The results are raw signals before any filters,
orders or charges.

## Compare your own code

Pass a function you trust to `benchmark` in Python. Here the candidate calls the original rule so
you can check the setup. Replace that call with your own calculation.

```python
from archon_judge.speed import benchmark, reference

def candidate(name, params, prices, start):
    return reference(name, params, prices, start)

report = benchmark(candidate, markets=[[100.0, 103.0, 101.0, 102.0] * 100])
print(report["fixture"]["median_ns"])
print(report["supplied"]["median_ns"])
```

Each call receives the rule name, a fresh settings dictionary, an immutable array of prices
and the index of the first decision. The four names are `breakout`, `sma`, `momentum` and `cross`.
The first three use `n`. The last uses `fast` and `slow`. Return a flat list of floats or a
float64 array with one value per close from `start` onward. Return an empty sequence when there
are no decisions. Price histories you supply must be finite and positive.

For a calculation that needs several markets together, call `benchmark(panel_candidate=fn)`.
Your function takes `(proc, params, data)`. You can call `panel_reference(proc, params, data)`
from the same module to check the setup. Return one float64 per cell in the same shape as
`data.close`. The rows are closes and the columns are markets. `proc.interval` gives the bar
width. `data.grid` gives each close in UTC milliseconds so the ranking can change on Mondays.
`data.names` identifies Bitcoin and numbers the other columns. The read-only arrays
`first`, `last` and `funded` give the first price, last price and first funded row of each market.
The `observed` and `trading` masks are absent on older price histories.

To include an aligned panel read by the kit, pass it as `panel=` and look for `panel_supplied`.
Passing independent series as `markets=` runs only the single-market comparison on those series.
The two timings are separate. Compare candidates within the same group.

The check runs the example first. It compares the warmup and every measured run byte for byte,
including the sign of zero. A mismatch raises an error and returns no report. Each time in
`wall_ns` covers one full pass, including fresh settings and conversion of the results to bytes. Checking those bytes
and loading the data are outside the clock. The two implementations alternate who goes first.
`median_ns` is the middle time in nanoseconds across five passes by default.

Compare times on the same machine with matching input and output fingerprints, package versions
and runtime. A local run cannot establish that a supplied history is complete. The full comparison
also requires the complete market snapshot used for judging. The command posts no result.
