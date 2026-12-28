# Replay a portfolio

If you know how much a portfolio wanted to hold and what each market did next, you can follow its
value from one close to the next. From a copy of this repository, run the [made-up example](../examples/book.json).

```sh
PYTHONPATH=src python3 -m archon_judge book examples/book.json
```

The first market doubles at the second close. The portfolio earns none of that rise. Its first
instruction arrived exactly at the first close, so it could only trade at the second one. A second
instruction asks for cash at the third close. It takes effect at the fourth.

The command prints JSON. `ms` lists the closing times. Each entry in `curves` gives the base fee per
side in basis points and a list called `equity`. Both lists start at 1 and give the value just before
orders at each close. A value of 1.05 means a gain of 5%. The same instructions run once at the usual
cost and once at the higher cost. This calculation uses your inputs and makes no claim about when
they were recorded or whether the portfolio passed a trial.

## Bring your own closes

Keep the same market order in every list. Use whole UTC milliseconds since 1 January 1970 for `ms`.
Within each list the times must increase strictly.

- `markets` names the markets. `extra_fee_bps` gives the extra charge per side on each one over the
  [base fee](standard.md#costs). Give zero for a market with no extra charge.
- Each entry in `bars` gives `ms` and a positive `close` for every market. Starting with the second
  entry, include `funding` for the interval that just ended. A rate of 0.001 charges a long 0.1% and
  credits a short the same rate. Supply all the payments for that interval. Zero means no payment.
- Each entry in `posts` gives `ms` and a list of weights called `target`. Positive weights buy, negative weights
  sell short and zero closes a position. The sum of their absolute values may be at most 1.
  The latest instruction strictly before a close wins. Before the first instruction the portfolio
  holds cash. A weight that stays the same lets the position drift with its price.
- If a market has a value but cannot trade, put `false` at its place in the bar's optional `tradable`
  list. Its position stays put. The other markets can use only the remaining capital after fees.
  A bar can also give a `payout` list. A positive settlement price closes the old position in cash
  before any new order there. Use zero for the other markets.

The [short rules](../src/archon_judge/standard.py) limit each short to the default `cap_pct` at
entry. A rise of `squeeze_pct` from entry closes the short at the next tradable close that reaches
that threshold. A gap through twice the entry price exhausts the position's isolated margin.
The target must leave the short side before it can sell short again.

For Python, pass the same JSON object to `archon_judge.book.replay`. You supply the complete market
history and rates. The command has no network or account access.
