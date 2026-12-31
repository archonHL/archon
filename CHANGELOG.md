# What's new

## 3.56.0 · Sell a silent market at its next price

A strategy can hold a market that has no price when a half-year begins. The
judge now sells it at its next price, and counts the change in price, the
funding and the fee from that close. Until then the money in it can't buy
anything else. The judge used to stop without a result. It still stops when
the half-year or the test ends before the market trades again.

## 3.55.11 · Keep stopped shorts in the grouped calculation

A staggered long and short book now keeps the grouped calculation when a
short is bought back at its stop. Each stop still happens at its own close
and before that close's fees. A possible liquidation keeps the full replay.

## 3.55.10 · Group price and funding calculations between turns

A staggered book can now calculate its marks in groups for markets that
traded throughout the window. Each part still pays fees before every mark.
A settlement in another market keeps the same price and funding calculation
at that close. A settlement in this book keeps the full replay.

## 3.55.9 · Reuse fully funded positions at both fee levels

The reader can now calculate staggered volatility slot positions once
when all markets are tradable and the book stays funded at the higher
fee. It checks capital after every charge and price change. Each replay
still pays its own fees and funding.

## 3.55.8 · Calculate rebalance dates once per window

The reader checks closing dates together. When every position keeps its
slot in a full book, the reader skips a second comparison. It still
rebalances on schedule and when a market trades again after a gap.
Fees and funding are unchanged.

## 3.55.7 · Reuse matching trades in the higher-cost replay

When staggered volatility slots choose identical positions at both costs,
the reader can reuse the trades and price changes for that window. It
still charges the higher fee on every trade. A change in any weight or
a missing closing price keeps the calculations separate.

## 3.55.6 · Calculate fees faster for staggered positions

When all markets have a price at the close and share one fee rate, the
reader can calculate fees for all funded tranches together. Each tranche
still pays only on the positions it changes. Missing prices and separate
market rates keep their individual calculations.

## 3.55.5 · Calculate volatility when positions need sizing

A portfolio with a fixed number of positions may hold them for many
hours between trades. For long lookbacks, the reader now calculates
market volatility when it sizes the positions. Each calculation still
uses all returns in the lookback through that close. Fees and funding
apply on the same trades and dates.

## 3.55.4 · Replay staggered positions faster

When every close is present, the reader skips a trade for a group whose
weights stay the same outside its turn. It can also update several groups
at once, keeping price returns and funding in the same order. Older
versions of NumPy still calculate each group separately.

## 3.55.3 · Replay short positions with fewer checks

For a fixed set of target weights, the reader can skip tracking a short's
entry price when every close is present and the price stays below twice
even the lowest possible entry. At the boundary it still checks for a
liquidation. Positions, fees and funding use the same rules.

## 3.55.2 · Replay daily returns and signals faster

The reader now calculates daily returns together, starting from the last
close it saved. For a breakout or trend strategy it passes each market's
signals straight to the portfolio calculation. The rules for choosing
positions and charging costs stay the same.

## 3.55.1 · Replay short positions faster

When a strategy limits how many positions it can hold, the short squeeze
check now looks up entry prices only for open shorts. A stopped market
still has to clear its signal before it can open another short.

## 3.55.0 · Replay a portfolio inside another portfolio

For a closed rule 5 trial, the reader now follows a portfolio that holds
another portfolio. Both must use the same bar interval. If a loss and a
sale happen at the same close, the reader uses the surviving holdings
before that close's orders at both levels.

## 3.54.0 · Check a post against a saved reply

If you saved a reply when posting a target, use `receipt --post-reply`
with the closed trial's report and log. The reader checks the log up to
that post and still replays the entire trial at both costs.

## 3.53.1 · Reuse a portfolio's value at each close

When several short positions open together, the reader adds up the
portfolio once to check their limits. It keeps the same market order,
position limits and tie breaks.

## 3.53.0 · Replay staggered decisions

A closed long strategy can divide its capital into groups that take turns
trading. The reader checks their combined holdings at every close using
the registered schedule and the confirmed rule 5 market archive.

## 3.52.0 · Replay daily listings and withdrawn strategies

Use a confirmed daily market archive to check a long strategy that buys
new listings. The speed check covers this calculation on daily prices.
For a scored trial that withdrew a strategy, the reader checks the
withdrawal summary against the opening and closing lines.

## 3.51.1 · Check trial dates against the market archive

With the original opening and closing lines, both `panel` and `receipt`
check that a Rule 5 trial starts at the next close and lasts 50 days.
These checks work even when the strategy stays private. If the opening
also records the boundaries in milliseconds, they must match the dates.

## 3.51.0 · Compare ten price calculations

`archon-judge speed` now checks purchases after a selloff, buying in steps
and weekly residual rankings. It compares all 1,920 signals in the example
before reporting a time. With less than 30 days of history, the selloff rule
now waits for the full price history it needs.

## 3.50.0 · Replay three more long-only strategies

A confirmed Rule 5 archive now supports three more strategies. For `flush`,
the reader checks the earlier rise and both declines before a purchase. For
`dips`, it checks each increase in the target and when a rebound clears it.
For `residual`, it checks how the strategy accounts for wider market moves
before ranking returns each Monday.

## 3.49.0 · Replay inverse-volatility weights

In a completed Rule 5 archive, a long-only procedure can size each market by
the inverse of its volatility. The reader uses every market in the window to
set the weights, including markets with no position.

## 3.48.0 · Check funding payments

Supply `receipt --funding` with a second set of observations. The reader checks
the payment hours and each interval's total for every named market, even one
the book never held. Add `--panel` for the exact time of a forced payout.

## 3.47.0 · Replay a portfolio's largest positions

An archived Rule 5 portfolio can now use `top_per_side`. For example, a value of
two keeps the two largest target weights on each side. The replay keeps frozen
holdings and charges for the trades that can go through.

## 3.46.1 · Check links between published lines

`panel` now rejects a close that contradicts the preceding opening.
`receipt --panel` checks links across both timelines when they share a record head.
If the supplied record includes the market head, the reader checks both market
lines against it. A separate market archive still works for comparing prices.

## 3.46.0 · Replay volatility targets on a whole book

An archived Rule 5 trial can now use `book_vol_pct` on a strategy, a sleeve
or the portfolio that holds it. The replay waits for prices before changing
the allocation and keeps any cash reserve when the underlying book loses its capital.

## 3.45.0 · Check a book against a separate market archive

Add [`--panel`](docs/record.md#check-the-market-data) to a receipt replay to compare
prices, funding, trading flags, payouts and fees. This catches differences even in
markets the book never held.

## 3.44.1 · Count a revealed entry once

The reader now refuses a record that reveals the same entry under two
different commitments. An entry can still start a later trial on its
original receipt.

## 3.44.0 · Compare a completed book with holding

Use [`receipt --hold`](docs/record.md#compare-a-book-with-holding) to see how
a named book did against buying its opening markets once. The comparison gives
returns and drawdowns at both costs and the daily difference at the usual cost.

## 3.43.1 · Check trading flags throughout the book

For a book registered with market names, `receipt` now refuses a report
that omits trading flags at any close. Earlier registrations without a list
of markets still accept reports without those flags.

## 3.43.0 · Replay positions sized by volatility

Rule 5 now uses the desk's calculation for volatility targets, both across
eligible markets and in ranked slots. The replay keeps a position that cannot
trade, accounts for its payout and refuses an ending with no final valuation.

## 3.42.0 · Replay ranked positions

Rule 5 can now replay strategies that fill a set number of slots, including
cross-sectional momentum. A position that cannot trade keeps its place until
it can trade again or the market pays out. The speed comparison now checks
weekly ranking across markets.

## 3.41.1 · Download both files for a completed book

The [replay guide](docs/record.md#replay-a-completed-book) shows how to fetch
the original posts and report by opening line number and check both cost curves.

## 3.41.0 · Replay a strategy by asset class

Rule 5 can now limit a strategy or a part of a portfolio to its registered asset
classes. The reader uses the labels in the original market archive. An unlabelled
market stays out of a class selection.

## 3.40.0 · Replay a breakout with a trailing exit

The reader can follow a rule 5 breakout from entry through the highest close and its
trailing exit. The speed comparison includes an example that reaches the exit price exactly.

## 3.39.0 · Build a study from closes and funding

`study.source` pairs each price move with the funding paid over the same
period. Supply price and funding coverage separately. A gap in either
removes that market from the sample. You can include index closes and
choose how to treat each series’ average return.

## 3.38.1 · Simulate a portfolio after one part loses all its capital

In a rule 5 study, money allocated to a sleeve that has lost all its capital
stays in cash. Earlier simulations could put that money back into the market.
The replay of completed trials already followed this rule.

## 3.38.0 · Replay portfolios with Bitcoin filters

In a completed trial under rule 5, the whole portfolio can use Bitcoin’s moving
average, its fall from a recent high, or both. A holding without a tradable
price can delay the switch. A forced payout leaves no position to sell.

## 3.37.3 · Reuse the opening markets in historical comparisons

The continuous hold now starts with the markets already selected for the first
test window. Prices, fees and trading dates stay the same throughout the replay.

## 3.37.2 · Reuse memory for long price histories

Replay now accumulates funding and market totals in blocks on wide histories.
Each market still adds its observations in date order. A replay that resumes
from a saved total uses the same calculation as before.

## 3.37.1 · Keep the correct short through a trading freeze

After a liquidation, a frozen holding can use all available capital. Rounding could
open a tiny short or drop one that had filled. A later price rise then stopped the
wrong position. Book replay now follows the original order of operations for the
remaining capital and holdings. To reproduce an exact report made with 3.37.0,
use that version (public revision `9676b7bb288d`). Even the last decimal place
can change a report fingerprint.

## 3.37.0 · Replay a completed outside book

Supply the original [post log and report](docs/record.md#replay-a-completed-book)
to `receipt`. It checks both files against the closing line and recalculates the
two cost curves across the whole trial. It lists the evidence still missing.

## 3.36.0 · Replay portfolios through gaps in trading

For a completed rule 5 trial, [replay the portfolio](docs/panels.md) from its original
selection. If a holding has no executable price, its part of the portfolio keeps its
capital. The reader charges transfers on the parts that can trade.

## 3.35.0 · Check a completed trial against a saved record

Use [`receipt --record`](docs/record.md#check-one-completed-outside-trial) to check the
three lines and the published head against your copy. The attempt counts stop at the
head you saved, even when the record has grown.

## 3.34.0 · Replay fixed fees across Hyperliquid markets

The [panel reader](docs/panels.md#which-markets-can-the-rule-use) can now check rule 5
trials that include builder markets. It checks the charge on each market before fitting
the strategy or replaying the trial. For an [earlier choice](docs/panels.md#check-the-earlier-choice),
it can also recover columns of markets that never traded. Both recorded fingerprints
must match before it runs the test.

## 3.33.0 · Check one completed outside trial

Run [`archon-judge receipt`](docs/record.md#check-one-completed-outside-trial) on a
saved timeline to check that the revealed entry matches its original receipt.
The result lists which links you could check and what still needs the full record.

## 3.32.0 · Check the dates and reveals of sealed trials

The [record reader](docs/record.md#sealed-attempts) checks that an outside trial starts
after its opening line and that the reveal matches the earlier commitment. It counts
active trials across both tracks for each alias. An attempt without a score still counts.

## 3.31.0 · Recognize wallet checks on sealed attempts

The [record reader](docs/record.md#sealed-attempts) accepts receipts that say the writer
checked the wallet signature. The receipt keeps the wallet and signature private. Older
attempts still count, including those recorded before this check was available.

## 3.30.0 · Replay more market strategies

The [reader](docs/panels.md) can check moving average crossovers, sharp price moves and
Bitcoin drawdown limits under rule 5. You can also try your own weights on a rule 5
archive with confirmed funding. The reader follows the trading hours and settlement
prices in the archive and checks the value of any position still open at the end.
When the strategy selects markets by traded value,
the reader checks that selection against the original archive. The [timing command](docs/speed.md)
also compares five calculations that need several markets on the same clock.
If a trial never recorded the earlier test, the reader reports that before asking for
the replay tools or calculating a result.

## 3.29.0 · Read sealed receipts with a private archive

The [record reader](docs/record.md#sealed-attempts) recognizes the archive marker on new
outside attempts. Earlier receipts still count. The line reveals neither the salt nor the
submitted strategy.

## 3.28.1 · Replay low-volatility choices faster

When several markets compete for a free position, the reader now measures their price
variation in batches. It keeps the same prices, tie order and waiting period for a new market.

## 3.28.0 · Check a funding limit

The [reader](docs/panels.md) can now test a rule 5 funding limit when the closing line confirms
that the archive covers the trial. Sharing the same price and funding files with another trial
does not establish that.

## 3.27.0 · Check market breadth

The [reader](docs/panels.md) can check a rule 5 strategy that buys only when enough markets
close above their moving averages. A market without a trade at that close drops out of
the count. It can count again when trading resumes.

## 3.26.0 · Count sealed attempts

The [record reader](docs/record.md#sealed-attempts) can check an outside attempt before
its strategy is revealed. It counts procedures and portfolios separately and rejects a
repeated commitment. Neither count changes the bar for the desk's strategies.

## 3.25.0 · Check a Bitcoin moving average

The [reader](docs/panels.md) can now check a rule 5 strategy that takes long positions only
when Bitcoin closes above its moving average. The strategy can trade other markets without
holding Bitcoin.

## 3.24.0 · Replay changes in holdings together

The reader can now check several closes at once when it calculates how much an equal-weight
portfolio traded. It keeps each market’s weight before the trade so fees still apply to the
same changes in holdings.

## 3.23.0 · Check a one-bar delay

The [reader](docs/panels.md) can now replay all five supported rule 5 strategies with a one-bar
delay. It checks that the market could trade at both the decision close and the next close.

## 3.22.0 · Replay portfolio weights

The reader now uses the same function as the desk to divide capital among strategies.
When each strategy has a full history and each day counts equally, it can calculate their
volatilities together.

## 3.21.0 · Check the original test on its own

Use [`panel --selection`](docs/panels.md#check-the-earlier-choice) to check the test that chose
the strategy’s settings. This can work even when a named market had no trades by the opening
and the archive cannot establish its listing date.

## 3.20.0 · Check three more strategies across gaps in trading

[Replay a completed trial](docs/panels.md#check-which-strategy-ran) for a moving average,
momentum or mean reversion under rule 5. You can also check a registration that names its
markets. A carried price can value a holding without triggering a decision.

## 3.19.0 · Check every day behind a trial’s earlier test

On trials that include the [daily index returns](docs/panels.md#check-the-earlier-choice),
`--history` now checks the dates and values for all four series before it checks the original
score. You can run this comparison without your own S&P 500 closing prices.

## 3.18.0 · Trace a trial’s settings to the test that chose them

When an opening names the earlier test, [check its settings](docs/panels.md#check-the-earlier-choice)
on the closes available then. The reader checks both market files against that earlier test before
comparing the results. Older openings keep their original evidence.

## 3.17.0 · Score the history of a rule 5 trial

[Compare the historical returns](docs/panels.md#score-the-history) with Bitcoin, the S&P 500
and cash. Supply the index closes and the number of strategies tried. A rule 5 screen needs
observed Bitcoin prices by the opening close.

## 3.16.0 · Test rule 5 settings on earlier prices

[Fit the registered settings](docs/panels.md#test-the-settings-on-earlier-prices) at both costs
through the opening close. The calculation keeps missing prices and cash settlements in their
original order. It stops if a position needs to change hands without a price.

## 3.15.0 · Replay a trial across missing prices and cash settlements

[Replay the registered strategy](docs/panels.md#check-which-strategy-ran) on a rule 5 archive.
For a long, equal-weight hold or breakout on first-party Hyperliquid markets, the reader now checks
the original result and calculates it again at the higher cost. A missing price can prevent a sale.
A forced payout leaves cash in the comparison even if the market reopens.

## 3.14.0 · Check which markets could trade

[Check a closed trial](docs/panels.md#check-when-a-market-could-trade) under replay rule 5.
The reader checks which markets could trade at each close and when a forced payout replaced a price.
It reports the evidence without calculating a new return.

## 3.13.0 · Time the price rules

[Compare a calculation](docs/speed.md) with the published rules on the same machine.
The new `speed` command reports wall time for a fixed example. The Python function can also check
prices you supply. One changed decision stops the comparison.

## 3.12.1 · Faster replays of recent windows

A replay calculates volatility from its first decision onward. That decision still uses the full
price history it needs. An earlier window can reuse the same prices and recover the full series.

## 3.12.0 · Replay a strategy limited to first-party perpetuals

[Check which markets a rule may use](docs/panels.md#which-markets-can-the-rule-use) when an archive
includes several exchanges. Each part of a portfolio keeps the choice made at registration.

## 3.11.0 · Measure how often a rule passes

[Repeat the screen on simulated markets](docs/calibrate.md#how-often-does-a-rule-pass) using your own
daily returns and funding. Try the same rule with and without a planted effect. Each run shows the
settings selected, the result at both costs and whether the simulation reached the requested effect.

## 3.10.0 · Score a strategy on earlier prices

[Run the historical screen](docs/panels.md#score-the-history) with your own S&P 500 closes and count of
strategies tried. See which costs the portfolio clears and how much of the result the benchmarks explain.

## 3.9.0 · Check which settings would have won on past prices

[Run the historical test](docs/panels.md#test-the-settings-on-earlier-prices) through the opening close
of a published trial. Compare the settings chosen every January and July at two trading costs.

## 3.8.0 · Recompute a closed trial

[Replay the registered strategy](docs/panels.md) on its original prices and funding. The optional
command compares all the published figures and calculates a second result at the higher trading cost.
It follows the first two sets of market replay rules.

## 3.7.0 · Run the numerical screen

[Check the two cost levels](docs/calibrate.md) against cash and the daily mix. The optional Python
modules include the desk's scoring functions, the Early thresholds and a way to resample returns
and funding together. Existing commands still work without NumPy.

## 3.6.0 · Check the strategy behind a closed trial

When a [trial](docs/panels.md) includes its strategy definition, `archon-judge panel` verifies the opening
against that definition and the market archive. Saved timelines without a definition still work.

## 3.5.0 · Check the opening and closing lines

`archon-judge panel` now checks the [two record lines](docs/panels.md) when the timeline includes them.
It reports how many lines it verified, including zero for an older timeline.

## 3.4.0 · Check the prices of a closed trial

`archon-judge panel` checks prices, funding and charges against the closing record.
[Use your own weights](docs/panels.md) to replay a portfolio over the same dates.

## 3.3.0 · Replay a portfolio from its weights

Run `archon-judge book examples/book.json` to follow a portfolio through each close. The two curves
include trading fees and funding. [See how the timing works](docs/book.md).

## 3.2.0 · Check which rules a live trial follows

- **`verify` reads replay 5.** When a record includes the strategy definition, the trial must follow
  the replay that strategy chose. Earlier trials keep their original rules and fingerprints.

## 3.1.1 · Check each market has its own returns

The judge now flags a rescaled copy of a benchmark in your file. Previously, rounding could let it
report a verdict from just one market. The checks on archived records are unchanged.

## 3.1.0 · A live trial allows for a bad stretch

- **A live trial withdraws a strategy at 1.5 times its tested worst fall**, and no deeper than 30% unless the test fell
  further. The old line was the tested fall itself, which a strategy as good as its test often passes.
- **Each close names its line** in `line_pct`, and `verify` works it out again. Closes without one are checked against the
  old line, so earlier records verify as before.

## 3.0.0 · Archon's judge, as a tool you can run

- **`archon-judge luck`** makes a thousand strategies that flip coins, shows how brilliant the best one looks and
  turns it down.
- **`archon-judge test`** judges your own strategy from a CSV file of daily returns. Two made-up examples come with
  it.
- **Every command explains its answer** in plain words, and tells you what's wrong with a file and where.
- **One line runs it**, with nothing to install but [uv](https://github.com/astral-sh/uv).
- **The docs start from zero.** Each page opens in plain words and keeps the formulas below.
- **New name.** The package was `archon_contract` and is now `archon_judge`. Change your imports and commands to
  match. `cut`, `demo`, `verify` and `verify-reveal` work as before.
- **A plain mix isn't skill.** Hold Bitcoin and the S&P 500 in fixed shares and the test of your own returns won't
  call it more than luck.
- **Unscored trials.** The record has to name the data that ran late, with a time before the trial ended, and wait
  out the full grace period.
- **Newer strategies verify.** A record can hold strategies that choose how their costs are charged.
