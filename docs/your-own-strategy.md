# Judge your own strategy

[Archon](../README.md) · [All pages](README.md) · Next: [The record that can't be quietly rewritten](record.md)

If you have a backtest, you can test it by the rules that score Archon's strategies. Give it your
daily returns and the number of versions you tried. It tells you whether you beat what you could simply have
held, whether you fell too far on the way, and whether luck could explain the rest.

## Try it on an example

Two made-up strategies come with this repository. You need Git and [uv](https://github.com/astral-sh/uv).

```sh
git clone https://github.com/archonHL/archon.git
cd archon
uvx --from . archon-judge test examples/steady.csv --tries 40
```

```text
steady.csv
731 days, 2024-01-01 to 2025-12-31, judged after 40 tries.

✓ Beat what you could hold
                              made    worst fall
  Your strategy             +92.8%         -7.5%
    at the higher cost      +84.1%         -7.7%
  The mix                   +25.1%        -28.9%
  Cash                       +8.2%
  The mix is Bitcoin, the S&P 500 and cash in equal parts. To pass you have
  to make more than the mix and more than cash, and fall no further than
  -43.4%, which is 1.5x the mix.

✓ More than luck
  Your p-value          0.00022   lower is stronger
  Bar after 40 tries    p below 0.00128
  It would survive      232 tries

✓ It passes.
```

The other one made more than twice as much, and it's refused. Run `examples/lucky.csv` with the same 40 tries and
the answer ends like this:

```text
✗ More than luck
  Your p-value          0.0162   lower is stronger
  Bar after 40 tries    p below 0.00128
  It would survive      3 tries

✗ It fails. It is not more than luck.
  It would pass after 3 tries or fewer. You tried 40.
```

## Make your file

Save your daily returns as a CSV file with these columns. The names in the first line have to match, and
other columns are ignored.

```text
date,strategy,bitcoin,sp500
2025-01-01,0.4%,1.2%,0
2025-01-02,-0.1%,2.6%,-0.2%
```

| Column | What goes in it |
| --- | --- |
| `date` | The day, like `2025-01-31`. Oldest first, one row for every day, weekends too |
| `strategy` | What your whole account made that day, after every cost |
| `bitcoin` | What Bitcoin did that day |
| `sp500` | What the S&P 500 did that day. Use `0` when the market was shut |
| `strategy_high_cost` | Optional. Your strategy again, with higher trading costs |

- **Write returns as `0.012` or `1.2%`.** Both mean a gain of 1.2%.
- **Need prices?** [FRED](https://fred.stlouisfed.org) has free daily closes for both, as `CBBTCUSD` and `SP500`.
- **Going from account values?** A day's return is today's value divided by yesterday's, minus 1.
- **Use the same clock for every column.** Archon ends each day at midnight UTC.
- **Use each market's own returns.** The judge rejects a copy of the other market, even if you
  multiply every return by the same number or add the same amount each day.
- **Give it at least 180 days.** More is better. A short history can't say much about luck.

If something in the file is off, the command names the line and the column.

## Count your tries

`--tries` is how many versions you tried, this one included and the failures too. It matters as much as the
returns do. Test forty versions, keep the best, and the best will look good even if none of them works. So
[the bar gets harder with every try](standard.md#more-than-luck).

| What you did | Tries |
| --- | --- |
| Tested one idea once and stopped | 1 |
| Tested five ideas and kept the best | 5 |
| Ran one idea with ten values of one setting and eight of another | 80 |
| Saw the result, changed something and ran it again | One more each time |
| Took it from someone who had tested others | Theirs too |
| Combined the winners of earlier tries | No count is enough. Judge the combination on days after you picked them |

There's one way to test many settings and count once: let the test itself pick them, using only prices from
before the days it's scored on. [That's how the desk does it](standard.md#prices-it-never-saw).

Not sure of the number? Look at the line `It would survive`. If you might have tried more than that, treat
it as a fail.

## Read the answer

**Beat what you could hold** puts your strategy beside the mix: a third each in Bitcoin, the S&P 500 and cash,
set back to thirds every day. You have to make more than the mix and more than cash. Your worst fall can be at
most 1.5 times the mix's.

**More than luck** takes out what Bitcoin's and the stock market's own moves explain, then asks how often
chance alone would leave a gain this strong. That's your p-value. It has to be below the bar for your number of
tries.

| Beat what you could hold | More than luck | What it means |
| --- | --- | --- |
| Passes | Passes | It did better than holding, and luck is a poor explanation. The next test is days it has never seen |
| Passes | Fails | It did well, but luck could explain it. More days will tell you |
| Fails | Passes | Luck is a poor explanation of its gain, but it made less than the mix or cash, or fell too far |
| Fails | Fails | Holding the mix was the better choice, and nothing here points to skill |

The judge can only read the returns you give it. Three things make them look better than they are:

- **Tuning on the same days.** Settings chosen by looking at a day will always do well on that day. Keep
  only the days after the ones you tuned on.
- **Seeing the future.** A trade can use only prices that were known when it was made.
- **Leaving out costs.** Take off fees, funding and the gap between the price you saw and the price you'd get.
  Then do it again with more, as `strategy_high_cost`. [Archon's judge always checks both](standard.md#costs).

Passing here doesn't put a strategy on Archon's list. Those are tested by the desk itself, on prices they were
never tuned on, and then [go on trial](standard.md#forward-windows).

## Use it from Python

```python
from archon_judge import returns

data = returns.read("examples/steady.csv")
verdict = returns.judge(data["strategy"], data["bitcoin"], data["sp500"], tries=40,
                        high_cost=data.get("strategy_high_cost"))

print(verdict["passes"])
print(verdict["more_than_luck"]["p"], verdict["more_than_luck"]["bar"])
```

`read` turns a file into lists. You can skip it and pass your own lists of daily returns to `judge`, as
fractions. The answer is a plain dictionary:

- `passes` is `True` when it passes everything.
- `days` and `tries` are what it was judged on.
- `beat_what_you_could_hold` holds the return and worst fall of your strategy and the mix, the return on cash,
  the deepest fall allowed, and how many cost levels were checked.
- `more_than_luck` holds your p-value, the bar, and the most tries the p-value would survive.

In a script, `archon-judge test` can do the same: `--json` prints that dictionary. The command ends with exit
code 0 for a pass, 1 for a fail and 2 when it can't use the file or the options.

<details>
<summary>How this matches the rules exactly</summary>

- It runs the same functions the record is checked with: [`standard.mix`](../src/archon_judge/standard.py),
  `standard.r1`, `standard.alpha_p` and `standard.sidak`. The definitions are on
  [the rules page](standard.md).
- The desk stores log returns but fits the luck test on simple returns, the kind you give it. That keeps the
  gain from setting a mix back to fixed shares every day from passing as skill.
- Without `strategy_high_cost`, "beat what you could hold" is checked at one cost level instead of two. The
  luck test always uses the `strategy` column.
- Your worst fall is read once a day. The desk reads it at every close a strategy trades on, so it can come
  out deeper there.
- The most tries a p-value survives is the largest number whose bar is still above it.

The code is in [`returns.py`](../src/archon_judge/returns.py).

</details>

Next: [the record that can't be quietly rewritten](record.md), where the desk counts its own tries.
