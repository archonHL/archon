# The rules every strategy is judged by

[Archon](../README.md) · [All pages](README.md) · Next: [Judge your own strategy](your-own-strategy.md)

Archon's desk writes trading strategies day and night, and one judge tests them all. These are the
judge's rules. The first part tells you what a strategy has to prove. After that, each rule has its
own short section with the exact definition, the formula and the reason it's there.

![The three rules side by side. A strategy has to make more than a mix of Bitcoin, the S&P 500 and cash, keep its worst fall within a limit set by that mix, and show a gain too steady to be luck.](../assets/readme/rules.svg)

## The rules in plain words

Each strategy trades through past prices it was never tuned on, and pays every cost along the way.
To pass, it has to do three things.

1. **Beat what you could hold.** It has to make more than an equal mix of Bitcoin, the S&P 500 and
   cash. Anyone can hold that mix without a bot. It also has to make more than cash alone.
2. **Keep the worst fall in check.** Its deepest fall from a high can be at most 1.5 times
   as deep as the mix's.
3. **Show more than luck.** Try enough strategies and one of them will look brilliant by chance. So
   the more the desk tries, the harder this rule gets.

A strategy that passes all three is **Proven**. One that passes the first two, with the third still open,
can be [**Early**](#listing) if it clears a few more checks. Either way it then trades live prices with
simulated money for 50 days. That trial can throw a strategy out. It can't let one in.

The code and the record use short names. **R1** is the first two rules together, and **S2** is the
third.

## <a id="the-verdict"></a>Beat what you could hold

**The mix** is a third each in Bitcoin, the S&P 500 and cash that earns 4% a year. It
goes back to equal thirds every day, starts when the strategy's test starts and pays no costs.

The strategy pays all of its own [costs](#costs). At both cost levels it has to return more than the
mix, and more than cash over the same days. Coming out level isn't enough.

**Why it's there.** You could hold the mix yourself. A strategy that makes less has added nothing.

<details>
<summary>The mix, exactly</summary>

The mix is worth 1 at the start. Each day it grows by the average of its three parts:

```math
V_d = V_{d-1} \cdot \frac{e^{b_d} + e^{x_d} + e^{c}}{3}
```

Here $`b_d`$ and $`x_d`$ are the day's log returns of Bitcoin and the S&P 500, and $`c`$ is one day of
cash, `ln(1 + 4/100) / 365.25`.

- Bitcoin's price is its close at each UTC midnight, from the same market data as the strategy.
- The S&P 500's price is the close of each trading day, counted from the UTC midnight after it. It
  holds still over weekends and holidays.
- If the market data has no Bitcoin price there is no mix, and the strategy fails R1 and S2. If an
  S&P 500 close is late, the desk waits for it before it judges.

Each verdict also reports Bitcoin, the S&P 500 and cash on their own, and what holding an equal
amount of every market in the data would have made. Those figures are there to read. They don't
decide anything.

In the code: [`standard.mix`](../src/archon_judge/standard.py) and
[`standard.r1`](../src/archon_judge/standard.py).

</details>

## Keep the worst fall in check

**The worst fall** (drawdown) is the furthest the account ever dropped from its best value, as a
percentage. If the mix's worst fall was 20%, the strategy's can be 1.5 times that and no
deeper, at both cost levels.

**Why it's there.** A strategy can make more just by betting bigger. In a good year that looks like
skill. The limit on the fall gives it away.

<details>
<summary>The worst fall, exactly</summary>

```math
D = \min_t \left( \frac{V_t}{\max_{s \le t} V_s} - 1 \right)
```

$`D`$ is zero or negative. The strategy passes when `D_strategy >= 1.5 * D_mix`, so a fall of
exactly the limit still passes. The strategy's value is read at every close it trades on, the mix's
once a day.

In the code: [`standard.drawdown_pct`](../src/archon_judge/standard.py).

</details>

## More than luck

Flip a thousand coins ten times each and expect one of them to land heads every time. That coin isn't
special. A desk that tests thousands of strategies has the same problem, so this rule asks two
questions.

**How much of the gain is the strategy's own?** When Bitcoin or the stock market goes up, a strategy
that leans the same way goes up with it. The test takes out cash and everything those two moves
explain. What's left is called alpha.

**Could that leftover be chance?** The p-value answers this. It's how often a strategy with no edge
would show a leftover at least this strong. Small is good, and it has to be below a bar.

![A thousand strategies that only flip coins. The best of them looks brilliant, and it still falls short of the bar for a thousand tries.](../assets/readme/luck.svg)

**The bar moves.** Test one strategy with no edge and it has a 5% chance of getting under
0.05. Test a hundred and about 5 will. So the bar gets harder to clear with every try the
desk makes, because the p-value it asks for gets smaller:

| Tries so far | The p-value has to be below |
| ---: | :--- |
| 1 | 0.05 |
| 10 | 0.00512 |
| 100 | 0.000513 |
| 1,000 | 0.0000513 |

A strategy can lose its place without a single price changing. A p-value of 0.001 passes at 51 tries
and fails at 52.

![Four steps that rise with the number of tries. A strategy with a p-value of 0.001 clears the step at 51 tries, where it needs less than 0.00100525. It runs into the step at 52, where it needs less than 0.000985923.](../assets/readme/cut.svg)

Ask for the bar yourself with `archon-judge cut 51`. To watch it turn down a thousand coin flippers,
run `archon-judge luck`. ([How to run the commands](README.md#run-the-commands).)

**Why it's there.** Without it, a desk could find a "winner" just by testing for long enough.

<details>
<summary>The luck test, exactly</summary>

The strategy's day runs from UTC midnight to UTC midnight, at the lower of the two [cost levels](#costs).
For this test use simple returns for the strategy, Bitcoin, the S&P 500 and cash. Convert each stored log
return $`z`$ to $`e^z - 1`$. Take a day of cash off every series, then fit by ordinary least squares:

```math
r_d - c = \alpha + \beta_B (b_d - c) + \beta_S (x_d - c) + \varepsilon_d
```

The p-value is one-sided:

```math
p = 1 - \Phi\left( \frac{\hat\alpha}{\mathrm{SE}} \right)
```

- The error $`\mathrm{SE}`$ is the larger of two: the ordinary one, and the Newey-West one with Bartlett weights
  over `floor(4 * (n/100)^(2/9))` lags, where $`n`$ is the number of days. Streaky returns can widen the
  error and never narrow it.
- $`\Phi`$ is the normal distribution.
- With fewer than five days, or a series that never moves, the p-value is 1.
- Version 2 used log returns. They give a mix set back to fixed shares a small gain of its own. Version 3
  uses simple returns so that gain doesn't pass as skill. Version 3 also gives a p-value of 1 when only
  rounding error remains. The check on a version 2 record keeps its original regression.

S2 passes when $`p`$ is below the Sidak cut for $`N`$ tries:

```math
\mathrm{cut} = 1 - (1 - 0.05)^{1/N}
```

$`N`$ is the number of [tries](#what-counts-as-a-try) on the strategy's market data, which the code
calls a *store*. For a fixed number of independent tries with exact p-values, the cut holds the chance
that luck alone passes S2 for any strategy on that store to 5%. A p-value equal to the cut
fails.

In the code: [`standard.alpha_p`](../src/archon_judge/standard.py) and
[`standard.sidak`](../src/archon_judge/standard.py).

</details>

## What counts as a try

The luck test only works if every try is counted, the bad ones above all.

- **It's counted before it runs.** The desk writes the strategy down and adds one to the count, then
  starts the test. A test that crashes still counts.
- **Any change is a new strategy.** The written-down strategy gets a fingerprint. Change anything in it
  and the fingerprint changes, so it has to be written down and counted again.
- **Its settings count once, together.** A strategy can bring up to 100 parameter settings,
  fixed in advance. The test picks among them using earlier prices only, so the whole list is one try.
- **Each set of market data has its own count.** Testing the same strategy on a second set adds a try
  there. Hyperliquid's three sets share one count, so moving between them doesn't buy an easier bar.
- **Tries from before the record count too.** The record's first line says how many there were.
- **The first screen doesn't count.** Ideas are screened on older prices before the full test, and those
  days aren't scored again.

As new days of prices arrive, the desk can judge the same strategy again. That isn't a new try, because
nothing in the strategy has changed. The latest verdict replaces the one before it, whether it's better or
worse.

<details>
<summary>Hyperliquid's three sets</summary>

| Store | What's in it |
| --- | --- |
| `hyperliquid` | Hyperliquid's own perpetual markets |
| `hyperliquid-all` | The same, plus the markets other companies run on Hyperliquid (HIP-3) |
| `hyperliquid-spot` | Spot markets, for research |

$`N`$ for any of the three is the sum of their earlier tries and every try counted on any of them.

</details>

## Prices it never saw

A strategy can always be tuned to fit the past. So its settings are scored only on prices that came after
the ones they were tuned on. This is called a walk-forward.

![Three rounds of the test, each half a year later than the last. Every round chooses its settings from all the earlier prices and is scored on the next six months.](../assets/readme/walk-forward.svg)

1. History is cut into six-month windows that start on 1 January and 1 July, UTC.
2. The first scored window starts at least 365 days after the first window begins.
3. Each scored window trades the settings that did best on all the windows before it.
4. The scored windows are joined into one curve. That curve is what the rules above judge.

Changing settings between two windows isn't free: the test pays to sell everything and buy it again.

**Why it's there.** Settings picked with hindsight always look good. Here, no window helps choose the
settings it's scored on.

<details>
<summary>Markets that come and go, and gaps in the data</summary>

- Most strategies choose their markets at the first close of each window. Some can add markets later,
  once those have enough history.
- A perpetual market joins only from its first recorded funding payment.
- When a price is missing, the test can carry the last one across the gap. Some strategies also look at
  the next close to decide whether a market still trades. So adding another day of history can change an
  earlier simulated position.
- `verify` checks [the figures in a record](record.md#what-verify-checks). It doesn't trade the strategy
  again.

</details>

## Costs

Every change of position is charged 5.5 bps a side. One bp is 0.01%, so buying and later
selling costs twice that. Then the whole test runs again at 8.5 bps, choice of settings
included. A strategy has to pass R1 both times.

Holding a position has a cost too. On perpetual markets the two sides pay each other **funding**, and
the test charges it as it was paid. When the rate is positive, a bet on a rise pays and a bet on a fall
receives.

**Why it's there.** Many ideas lose their profit to fees. The second run asks how the strategy would
choose and trade if costs were higher from the start. It can pick different settings. A pass leaves
open how the original trades would fare at worse prices.

<details>
<summary>Costlier markets and missing payments</summary>

- Some markets cost more to trade, such as the ones other companies run on Hyperliquid. They pay an
  extra charge on top, at both levels.
- For strategies written down since 23 December 2026, that charge follows each market's own exchange fee and
  adds an allowance for its spread, larger where less is traded. Earlier ones pay one flat extra charge. A
  strategy keeps the charges it was written down with.
- After a gap in the data, one step of the test can include several funding payments.
- When an hourly payment on Hyperliquid was never made, the test charges the market's highest recent
  rate in its place. That can help a bet on a fall.

</details>

## <a id="listing"></a>Proven and Early

A strategy can be listed in one of two tiers. If it was tested on several sets of market
data, it has to qualify on every one of them.

**Proven** means every verdict passes R1 and S2, with the count of tries as it stands today.

**Early** is for a strategy that passes R1 while S2 still falls short. It has to clear all of this on
every verdict:

- It made money at both cost levels.
- It has at least 548 tested days.
- It has at least 8 independent bets, so a lucky month or two can't carry it.
- It made an annual return of at least 10% at the higher cost.
- Its luck test gives a p-value below 0.05.

It also can't have lost money, or ended flat, in a finished live trial while falling as far as holding its markets did.

A strategy moves between the tiers as the count of tries grows. If it fails R1 anywhere, it isn't
listed. Nothing keeps the list full: when no strategy qualifies, it's empty.

A portfolio of several strategies always shows as Early, even when it passes S2. The count takes it as one
try, but its parts were picked on the same past prices it's tested on.

<details>
<summary>Independent bets, ranking and what Hosted offers</summary>

**Independent bets.** Add up the daily log returns in blocks of 30 days, $`B_1`$ to $`B_k`$:

```math
\mathrm{bets} = \frac{\left( \sum_i |B_i| \right)^2}{\sum_i B_i^2}
```

If every block matters equally this is the number of blocks. If one block carries the result, it's
close to 1.

**Annual return.** The total return at the higher cost, compounded to a year of 365.25 days.

**Ranking.** Proven comes first. Within a tier, strategies rank by the annual Sharpe ratio of their
daily return over holding their markets, then by how much shallower they fell than holding at the higher
cost. When two strategies move almost alike, only the better one is listed.

**Hosted.** Archon Hosted offers a listed strategy only while its tested days, run again on the markets
Hosted trades, still make money and beat holding on both return and worst fall.

**Reported, never judged.** Each verdict also gives the share of windows that beat holding on both
return and worst fall, the median window's lead, and the average lead without the two best windows.

</details>

## <a id="forward-windows"></a>50 days on live prices

Past prices are known to everyone. Tomorrow's aren't. So a strategy also goes on trial in a
50-day forward window, trading one fixed setting on live Hyperliquid prices with simulated
money.

![A trial is written down first, runs for 50 days on live prices and gets one score at the end. Missing data gets 14 days to arrive. The trial can remove a strategy that falls too far, and it can never add one.](../assets/readme/window.svg)

- **The dates are fixed first.** The trial is written into the record before its first price exists. It's
  never shortened, moved or scored early.
- **It's scored once.** After the last day, the strategy runs over the trial's prices with the same costs
  as the test.
- **It can only throw a strategy out.** If the strategy falls more than 1.5 times as far in the trial as in
  its whole test at 8.5 bps, it's withdrawn for good. That line is never deeper than
  30%, unless the test itself fell further.
- **Missing data doesn't become a guess.** If something the strategy reads is still missing
  14 days after the end, the trial closes without a score. The strategy can start another.

**Why it's there.** 50 days are too few to tell skill from luck, so a good trial proves
little. A strategy as good as its test still falls a little past its old worst now and then. A fall half as deep
again is a clear warning.

A hosted account can run the same trial with real orders on Hyperliquid's test network. Its return is
written beside the score and doesn't decide anything.

In the code: [`windows.py`](../src/archon_judge/windows.py).

## Every number in one place

| What | Value |
| --- | --- |
| Charge on each change of position, `FEE_BPS` | 5.5 bps a side |
| The same, in the second run, `STRESS_FEE_BPS` | 8.5 bps a side |
| Interest on cash, `CASH_PCT_YEAR` | 4% a year |
| Days in a year, `YEAR_DAYS` | 365.25 |
| Deepest fall allowed, against the mix's, `MIX_FALL` | 1.5 times |
| Chance that luck passes any strategy on one set of data, `FWER` | 5% |
| Settings one strategy can bring, `MAX_CELLS` | 100 |
| Wait before the first scored window, `FIT_DAYS` | 365 days |
| Length of a live trial, `FORWARD_DAYS` | 50 days |
| Wait for missing data after a trial, `INPUT_GRACE_DAYS` | 14 days |
| Early: tested days | 548 or more |
| Early: independent bets, in blocks of 30 days | 8 or more |
| Early: annual return at the higher cost | 10% or more |
| Early: p-value | under 0.05 |

The names are the ones in [`standard.py`](../src/archon_judge/standard.py) and
[`windows.py`](../src/archon_judge/windows.py). The desk applies the Early numbers when it makes the
list, and this page is where they're published.

## What changed on 21 November 2026

Until then, a strategy was compared with holding an equal amount of every market in its data, and its
luck test was the probabilistic Sharpe ratio of its daily lead over that. Verdicts from before the change
stay in the record as they were, and `verify` checks each one by the rules it was judged under.

Next: [judge your own strategy](your-own-strategy.md) with these rules, or read how
[the record](record.md) keeps the count honest.
