# Check the prices of a closed trial

[Archon](../README.md) · [All pages](README.md) · [Replay a portfolio](book.md)

A trial records two fingerprints when it closes. One covers prices and funding. The other covers the extra
market data the strategy used, including trading charges. Keep the trial's timeline so you can check both
fingerprints again later.

## Try the first closed trial

For trial W3, the number in both addresses is 3. Use the number from the opening line of a trial.

```sh
curl -fsS 'https://app.archon.quest/api/desk/timeline?trial=3' -o timeline
curl -fsS 'https://app.archon.quest/api/desk/panels/3' -o prices.zip
uvx --from . archon-judge panel timeline prices.zip
```

Run the last command from a copy of this repository. It checks the opening, the close and the two
fingerprints, then prints the dates, bar width, market names and number of intervals. It reads the ZIP
directly. It never connects to the desk or to an account.

Closed trials that used market data alone can have an archive under replay rules 1, 2 and 5.
An open trial, a trial that ended without a score or a missing archive gives HTTP 404.

## Check when a market could trade

A market can have a price even when you could not trade at that close. Under rule 5 the judge can
carry a price forward to value a holding. It also records when the exchange settled a market in cash.

Run the same command on a rule 5 archive. Look for `"market_format": "archon-panel-v5"`.
The `trading_mask` counts all closes in `rows` and markets in `columns`. Its `tradable` count
tells you how many market and close pairs allowed trading. The `payouts` count covers forced
settlements. These counts include any history outside the trial.

The command checks the market data against the two fingerprints. It also checks the replay rule
when the original lines are present. With both lines and the registered settings, `--procedure`
can check the rule 5 strategies described below. Use `--history` to test the same settings on earlier
prices and `--screen` to score that history. [Use your own weights](#use-your-own-weights) with `--book`.

## Check the two record lines

For a trial scored from market data alone, the single-trial timeline can also include the original opening
and closing lines. Each `line` is the exact JSON text before the newline. Its UTF-8 bytes must have the
SHA-256 shown in that entry. The command checks both fingerprints and checks that the displayed dates
and score agree with the lines. It refuses an incomplete pair. Under rules 1, 2 and 5 the reader
checks the venue and uses the archive's bar width to check that the 50 days start at the next close.
Any boundaries recorded in milliseconds must agree with the dates. These checks work even
when the strategy stays private.

`record_lines` is 2 when both checks pass. It is 0 for an older timeline or a trial whose lines are
withheld, including comparisons with hosted accounts. The market checks still run in either case.

If the trial led to a withdrawal, the timeline can show a summary between the two lines.
When the strategy is available, the reader checks that the summary names the same trial
and strategy and gives the reasons in the closing line. The count of original lines stays at two.

A match tells you the files agree with the timeline you saved. The two lines can be far apart.
[Checking the chain](record.md) takes a copy of the record.

## Check which strategy ran

A closed trial can include a `procedure` beside the two lines. It contains all the settings registered
before the trial. The opening line names the settings chosen for that trial, including each part of a
portfolio. Both original lines keep their fingerprints.

The command checks the definition against the hash in the opening. It checks that the chosen settings
belong to the definition, that the replay rules agree and that the 50 days start at the next close.
The market and bar interval must match the archive. A mismatch or a missing line stops the check.

`procedure_verified` is true when these checks pass. It is false when the definition is absent.
This checks the inputs. To check the result too, replay the strategy.

## Recompute the published result

Install the replay extra in a virtual environment, then use the two files you saved above.

```sh
python -m pip install '.[replay]'
archon-judge panel timeline prices.zip --procedure
```

The command reads the original settings, including the choices for each part of a portfolio. It takes
prices, funding and any extra charges from the archive. You can disconnect from the network after
installing the package and saving the files.

On a match, `replay.paper` contains the recomputed result. The check compares every field with the closing
line, including the strategy and hold returns, both worst falls and both fingerprints. `replay.stress`
reports the same comparisons at 8.5 basis points per side. The higher cost is a fresh
calculation. Only the ordinary cost of 5.5 basis points has a published result to compare.

The first rule starts a new portfolio at the opening close. The second carries the strategy from its
earlier January or July boundary, then measures the change over the trial. The opening decides which
rule to use. The command supports market data alone, fixed charges and portfolios with the same bar
interval in every part. It stops if the registration, record lines or required market inputs are missing.

Rule 5 also carries the strategy from its earlier boundary. The reader supports long
strategies on Hyperliquid perpetuals with fixed charges. The strategy can hold, trade a
breakout with or without a trailing exit, follow a simple moving average, trade a moving average crossover, follow momentum,
trade mean reversion or buy after a sharp rise. It can name markets and wait one bar before trading.

These strategies can use equal weights or a fixed number of slots. Each slot holds
one position. At entry it can take up to its share of the portfolio. Openings go
in order of strength, low volatility or the strategy's market list. When a holding
cannot trade, it keeps its slot until trading resumes or the market pays out.
With `inverse_vol`, each market's share is proportional to the reciprocal of its
recent volatility. For example, a market with half the volatility gets twice
the share. The strategy keeps an inactive market's share in cash.
With `vol_target`, quieter markets get more weight. The strategy reduces its
exposure when the portfolio's recent volatility exceeds its target. With
`slot_vol_target`, the same sizing applies to the markets that won slots.
Empty slots leave cash. If one market cannot trade, its position stays fixed
and the remaining trades must fit the available capital. A cross-sectional
momentum strategy (`xsmom`) can use slots or either volatility target.

A long `listing` strategy can buy a newly listed market after its warm-up,
even between half-year boundaries. It signals a purchase when the daily close
exceeds the close `n` bars earlier. The first daily price in the archive is day
one. The strategy stops signalling purchases after `days` bars. A missing
trade can delay the exit. The passive comparison skips markets that joined
after the boundary. This rule needs a confirmed daily archive and slots or
either volatility target. It cannot rank markets by liquidity at the opening.

A long `residual` strategy ranks the part of each market's return left after
accounting for Bitcoin, the average of Bitcoin and Ether, or the average
across eligible markets. Bitcoin and Ether stay out of the ranking when used
as reference markets. The strategy ranks at the first close of each half-year
window and at the start of each UTC week. It uses at least five days of bar
returns. It can rank their residual sum or adjust it for volatility, buying
the highest scores for trend or the lowest for reversal. It needs a confirmed
Rule 5 archive and uses slots or either volatility target.

A strategy can also select asset classes. For example, a strategy limited to stocks
can use a market labelled Stocks in the archive. It excludes unlabelled markets.
Each part of a portfolio can use a different set of classes.

A portfolio can combine these strategies at the same interval. Each part, called a sleeve,
uses rule 5. The portfolio can apply `btc_sma`, `btc_fall` or both to all its holdings.
One sleeve can itself hold several strategies. For example, a four-hour portfolio
can hold a four-hour strategy alongside a portfolio of two four-hour strategies.
Those inner strategies cannot hold more portfolios. Each portfolio applies its own
filters. If a loss triggers an exit, the reader uses the holdings that survived
before any new orders at that close.
The closing line must confirm the market archive. At a rebalance, a sleeve with a holding
that cannot trade keeps its capital. The reader charges only the transfers that can execute.
Money assigned to a liquidated sleeve stays in cash until its next book.

The registration can divide a long strategy or a whole portfolio into equal
groups called `tranches`. With four-hour bars and three groups, all three
start with the same target. Then one group updates every four hours, so
each group takes a turn every twelve hours. The others keep their holdings
as prices move. Fees, funding and forced payouts still apply. Each group's
share of the total changes with its value.

This schedule requires a confirmed rule 5 archive. The number of groups
must divide the number of bars in a UTC day. It applies to the whole
portfolio. Its sleeves cannot have schedules of their own.

With `top_per_side`, the portfolio keeps the largest target weights on each side.
Ties follow market order. The selected positions share the original exposure on
that side in proportion to their weights, up to 100% each. A holding that cannot
trade stays in the book even when it falls out of the selection.

The optional `book_vol_pct` setting targets annual volatility for one strategy, one
sleeve or the whole portfolio. The reader uses the last 60 daily returns
of the unscaled book to set exposure at the opening of each period and at UTC midnight.
It waits to resize if any holding lacks a price. If the underlying book loses all
its capital, any cash kept in reserve remains. The closing line must confirm the
market archive.

If a Bitcoin filter changes at a close, the portfolio waits for prices on every
position that would have to trade. A market that has already paid out needs no
sale. When a sleeve loses all its capital, only the surviving positions can
incur a fee on the switch.

A `burst` buys after a rise in the market, in Bitcoin or in either one. A rise qualifies when
the log return is at least `k` times its standard deviation over the last `z_days`, including
that close. The strategy holds for `hold` bars from the latest qualifying rise.

A `flush` buys after a broad selloff. Over the last `bars` bars, the average
decline in the selected markets must exceed `fall_pct` and the individual
market's decline must exceed `drop_pct`. The market must also have risen over
the 30 days ending one day before this close. Both declines use percentages.
The latest signal starts a new `hold` period in bars. This strategy needs a
confirmed Rule 5 archive and uses `slots`, `vol_target` or `slot_vol_target`.

A `dips` strategy buys in steps. Each of five signals adds a fifth of the
market's `inverse_vol` share to the target. Three signals track lows over
the last `n`, `2n` and `4n` closes. Two more track runs of three and four
falling closes. Each signal counts once and stays on until the market closes
above its average for the last `n` bars. A missing trade leaves the signals
unchanged. The closing line must confirm the Rule 5 archive.

With `liquid`, the strategy selects the eligible markets with the highest average traded value
over the specified number of days through the window's first close. The reader needs those
values in the archive. If a market traded before a forced payout in the same bar, the trade
counts toward the average. The payout price cannot be used to open a position.

For a trailing breakout (`breakout-trail`), `n` sets the channel and moving average length.
The rule enters at a channel high. It tracks the highest closing price since entry,
including across a half-year boundary. It exits when the close falls below the moving
average or drops by at least `trail_pct` percent from that high. With a high of 120 and
a 5% trail, a close of 114 triggers the exit. A later entry starts a new high.

For a moving average crossover (`sma-cross`), each candidate has two lengths in bars,
`fast` and `slow`. Both must be integers of at least two bars, with `fast` shorter than
`slow`. For example, a setting of 5 and 19 requires the average of the last five closes
to be above the average of the last nineteen. Equal averages give no long signal.

Rule 5 supports four filters. Every filter the strategy uses must pass at the decision close.

- `btc_sma` requires Bitcoin to close above its simple moving average over the registered number
  of days. The reader needs the BTC column even when the strategy trades other markets. The
  average includes carried Bitcoin prices during a gap.
- `btc_fall` measures how far Bitcoin has fallen from its highest close over the last `days`
  days, including the decision close. The strategy can trade at or below `max_fall_pct`.
  For example, a close of 75 after a high of 100 passes a 25% limit. The filter needs at
  least two days and a limit strictly between 0% and 100%. It uses carried prices during
  gaps and stays closed until Bitcoin has a full price history for the chosen period.
- `breadth` requires at least `min_pct` percent of the eligible markets to close above their own
  simple moving averages. A market counts only if the strategy includes it, it has enough history
  and it traded at that close. If none qualify, the filter stays closed.
- `funding` caps each market's annualised funding rate at `max_apr_pct`. The calculation uses
  the sum for the previous `days` days, ending at the decision close. It leaves out the payment
  for the next period. A market needs the full lookback before it can qualify.

Two trials can share archived prices and payments even if one started counting funding later.
For a rule 5 funding filter, the closing line must include `market_archive` set to `true`.
This confirms that funding starts at each market's first price and needs no separate coverage
data. Older closing lines still work for the other filters.

With `lag` set to 1, the strategy acts on a decision at the next close. Both closes must allow trading.
A missed decision does not carry over to the first close after a gap. At each January or July boundary
the strategy starts with no pending decision.

A missing quote freezes a position. A carried price cannot trigger an exit or reset a mean reversion trade.
If the strategy must sell it at a January or July changeover or value it at the end, the calculation
stops. A forced payout settles the position. The passive comparison keeps that cash until its next
rebalance, even if the market reopens.

### If the last decimal places differ

The command stops at any difference and names the fields. Keep both files. Array calculations
can differ between computers. We reproduced trials 17 and 104 exactly on x86-64 Linux with
CPython 3.12.16 and NumPy 2.5.4 linked to OpenBLAS. On an Apple silicon Mac with the same
Python and NumPy versions, both returns and trial 17's drawdown differed in the last decimal places.

[Save both files](#try-the-first-closed-trial) using the same trial number in both addresses.
To compare machines, use the same `timeline` and `prices.zip` beside `pyproject.toml` in each
checkout. On x86-64 Linux, use CPython 3.12.16 and check the reader version and NumPy library.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --only-binary=numpy 'numpy==2.5.4' '.[replay]'
archon-judge --version
python - <<'PYTHON'
import platform
import numpy as np
blas = np.__config__.CONFIG['Build Dependencies']['blas']['name']
print(platform.system(), platform.machine(), platform.python_version(), np.__version__, blas)
PYTHON
archon-judge panel timeline prices.zip --procedure
```

Our setup printed `Linux x86_64 3.12.16 2.5.4 scipy-openblas`. Only a successful replay
confirms that every field matches.

### Which markets can the rule use?

For rule 5 on `hyperliquid-all`, the closing line must confirm the archive with
`market_archive` set to `true`. The reader checks the fixed fee on each side of a trade.
First-party markets carry no extra charge. Markets with an exchange prefix pay an extra
4.5 basis points. An explicit list of markets can include a builder market by its full
name, including the prefix. The reader stops on a fee schedule that varies by date.

Look for `store` in the original definition. A rule that sets it to `hyperliquid` can use only
perpetuals with no exchange prefix and no extra fee. For example, a prefixed symbol stays out
even when its extra fee is zero. Naming an excluded market stops the replay.

An omitted or empty `store` leaves this restriction off. Any explicit list of markets, asset
classes or liquidity limits still applies. Each part of a portfolio can make its own choice.
The archive label `hyperliquid-all` describes the data available to the rules. It never sets
their choice. The historical test uses the same selection at each cost.

## Test the settings on earlier prices

With the replay extra installed, use the same two files to see how the strategy would have done on
past prices. You can try this with W3.

```sh
archon-judge panel timeline prices.zip --history
```

The calculation ends at the opening close. It leaves out later markets, the funding owed after that
close and every return earned during the trial. `history.through_utc` gives the cutoff and
`history.markets` counts markets with a price by then.

For rule 5, the calculation keeps the trading flags and cash settlements through that close.
Every setting needs a price for positions it must transfer or value at a period’s end. If a
comparison still holds a market without a price, `unresolved_marks` lists it and the strategy
gets no win against that comparison. A missing Bitcoin quote leaves the spot comparison blank.

At the first close on or after each January and July boundary, the test chooses settings using the
[earlier periods](standard.md). It then measures the next period with those settings. A change incurs
the cost of selling and buying the whole portfolio at the highest charge among its opening holdings.
The two runs choose independently, so higher fees can change which settings win. In each entry of
`history.levels`, look under `windows` for the period, the choice in `cell`, the return and worst fall,
and how buying and holding compared.

The archive can contain corrections received after the original test. This calculation tells you
what the published prices imply at the opening. It gives no place in the rankings.
Some trials have too little earlier history to make a choice. Others can omit inputs that only an
unchosen setting needs. A named market with no price by the opening can also leave its listing date
uncertain. The command stops in either case. You can still use `--procedure` on its own.

## Check the earlier choice

A trial can start hours or days after the test that chose its settings. When the opening names
that test, `--history` also returns `selection`. Its `seq` and `sha256` identify the earlier line in
the [record](record.md). Only a copy of the record containing that line can verify the reference.
An older trial without a reference has no `selection` result.

To check just that earlier test, use the same timeline and archive with `--selection`.

```sh
archon-judge panel timeline prices.zip --selection
```

This command requires an opening that identifies the earlier test. Under rule 5 a strategy
may name a market that had no trades yet. The reader keeps an empty column for that name
only when checking the earlier test against both recorded fingerprints. If the fingerprints
differ, it also tries keeping every market with no price anywhere in the archive. It checks
those extra columns together and requires both fingerprints to match.

The same archive can leave the opening date ambiguous, so `--history` still stops if a named
market has no price by then. You can use `--procedure` separately to check the trial itself.

The reader cuts the archive back to `selection.through_utc` and compares the prices, funding and
other market inputs for every setting with the two fingerprints in the opening. If either differs,
`inputs_match` is false and the comparison ends there. For example, a later price can turn what
looked like a market’s last trade into a gap in its history.

With matching inputs, `levels_match` compares the complete results at both costs. `cell_match`
compares the choice at the ordinary cost with the settings the trial used. These are exact checks.
Even a difference in the last decimal place can change a result.

The number of tries used in the test (`tested_neff`) can differ from the count at the time the
record was written (`record_neff`). With `--screen`, use `tested_neff` to compare your figures with
the original test. The extra `screen_match` checks the reported summary, including the benchmarks,
R1 and S2. A match alone cannot verify the daily index prices you supplied.

A closed trial can also include `daily_spx`, the S&P 500 log returns used in that earlier test.
With those returns, `--selection` or `--history` checks the earlier score without asking you for index prices.
It reconstructs the strategy, its excess over holding and Bitcoin from the archive.

- `index_match` checks the supplied index returns on their own. It can pass even when
  calculations on your computer differ from the original.
- `daily_match` checks the dates and values of all four series against the opening. The dates
  must match the book’s days exactly. A gap in the book stays a gap.
- When those series match, `recorded_match` checks the numerical summary using the original
  number of tries. Read this together with `levels_match` and `cell_match`.
- If you also supply `--screen`, `screen_match` still describes your comparison. You can change
  the count in your file without changing the check of the earlier result.

A trial without the daily evidence omits these checks. A match establishes what the test used.
It cannot tell you whether the provider’s prices were correct. Different computers can disagree
in the last decimal places of logarithms or regressions. An exact check still reports a difference.
The result alone cannot tell you why the numbers differ.

## Score the history

Save your S&P 500 closing levels and the number of strategies tried in a file called
`comparison`. This short example shows the format with invented numbers.

```json
{"neff": 7, "spx": {"2021-12-30": 4600, "2021-12-31": 4612.5, "2022-01-03": 4570}}
```

Use a positive integer for `neff`. It sets the [statistical cut](standard.md#what-counts-as-a-try). Include every strategy
tried in the comparison, even the failures. The command takes this count from you. The published
trial alone cannot establish it.

Use the New York session date for each positive close. Supply every trading day needed by the
history, including the last session before the first test day. The calendar covers 2019 through 2028.
Omit weekends and exchange holidays. The calculation uses each close from the next UTC midnight
and carries it across days when the exchange was shut. Bitcoin prices come from the market archive.

```sh
archon-judge panel timeline prices.zip --screen comparison
```

The result includes the same price history as `--history`. In `history.screen`, `r1` reports whether
the portfolio clears the return and drawdown tests at both costs. `s2` includes the trial count,
cut and p-value after accounting for the benchmarks. The daily series are log returns keyed by
UTC midnight in milliseconds. A missing S&P 500 close leaves `benchmarks` null and the screen
cannot pass. Under rules 1 and 2, an absent Bitcoin market gives the same result.

Rule 5 needs an observed Bitcoin price at UTC midnight by the opening close. A later listing
cannot supply that evidence. If the archive lacks it, you can still use `--history` alone.
Under every rule, a gap in the required Bitcoin prices stops the calculation.

Your inputs stay on your computer. The screen cannot authenticate the index data or give a
place in the rankings. Without the earlier reference, you also need an independent count of tries.

## Use your own weights

Save this as `weights` to put half the portfolio in Bitcoin from the first close. A time of 1 means
one millisecond after the start of 1970, before the trial began.

```json
{"markets":["BTC"],"posts":[{"ms":1,"target":[0.5]}]}
```

```sh
uvx --from . archon-judge panel timeline prices.zip --book weights
```

The `book` field holds the two [portfolio curves](book.md). Use only `markets` and `posts`. Every chosen market
needs a price at every close of the trial. The command takes the dates, prices, charges and funding from the
checked files. A trade can use a post only after its timestamp. The book command supports fixed charges.

Rule 5 needs both original lines and `market_archive` set to `true` on the close. A market that
cannot trade keeps its position and leaves less money for the other markets. A payout settles the
old position before trading can resume. The command stops if a position still needs an executable
price at the final close.

## Read the bytes yourself

The ZIP contains two files. Compare the SHA-256 of each uncompressed file with the field of the same name
followed by `_sha256` in the close's `paper`.

- `panel` starts with a JSON array of venue, bar width and ordered market names. The bytes after
  that array hold signed 64-bit UTC milliseconds, then a matrix of closing prices and a matrix
  of funding rates. Both matrices use 64-bit floating point numbers in row order with one column per market.
  All three arrays use little-endian bytes and have the same number of rows. The funding at a row applies
  from that close to the next. A missing price outside a market's lifetime is NaN.
- Under rule 5 the funding matrix is followed by `archon-panel-v5` and a zero byte. The next
  matrix has the same shape, with one byte per entry. A 1 means the market could trade, a 0 means
  it could not. Any remaining bytes are consecutive JSON arrays in market order. Each array holds
  the market name, settlement time in UTC milliseconds and cash per unit. The first close on or
  after that time carries the payout price and disallows trading. A later close can reopen the market.
- `inputs` starts with `archon-panel-inputs-v1` and a zero byte. For each field, read a JSON header through
  the next zero byte, then exactly the number of bytes in the last header entry. The first entries give
  the name and format. A numeric field uses `f8le` and includes its shape before its size. A `json` field
  gives its size directly after the format.

The full market history can extend on either side of the trial. The book uses the recorded first and last
closes and every row between them. Those dates are inclusive, so a trial of 300 intervals uses 301 closes.
