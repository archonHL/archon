# The standard

[Archon](../README.md) · [Architecture](architecture.md) · [Record format](record.md) · [Python walkthrough](walkthrough.md)

A candidate has to beat cash and an equal mix of Bitcoin, the S&P 500 and cash at two
cost levels. How much evidence remains after accounting for market moves and the number
of attempts determines which [listing tier](#listing) it can earn.

[`standard.py`](../src/archon_contract/standard.py) implements the benchmark, R1, the
luck test and its cutoff. [`windows.py`](../src/archon_contract/windows.py) implements
the timing and withdrawal rules.

## One strategy is one trial

A strategy is written down and hashed before anything runs it. It names its signal and bar
width, a grid of up to 100 parameter settings fixed in advance, how each test window's
setting is picked from the windows before it, how its positions become one book, and the markets
it may trade. Before a run, the strategy is counted on the store it's tested on (one venue's
market data), so a run that crashes still counts.

The settings are chosen inside the walk-forward, on earlier prices only, so a grid of many
settings is still one trial. A strategy that changes in any way is a new strategy, with a new
hash and a new count.

## The walk-forward

![Each row represents one more six-month test. Only earlier windows influence the setting used in the next test.](../assets/readme/walk-forward.svg)

- **Markets, as known at the time.** A market joins a window when, at the window's first bar, it
  has the history the strategy needs, still trades, and has funding on record for every hour it
  could be held. Flat candles from before a market listed are dropped before anything reads them.
- **Windows.** Six-month windows start on 1 January and 1 July (UTC). Every setting is measured
  on every window. The first test window starts at least 365 days after the first
  window, and each test window trades the setting that scored best on all the windows before it.
  A test window is never scored with settings fitted on it.
- **One curve.** The test windows chain into one curve, and changing settings between windows
  pays to rebuild the whole book.
- **No look-ahead.** A decision at a close reads prices up to that close and nothing after it.

## Costs

At the base rate each change of position is charged 5.5 bps a side. The whole
walk-forward, including the choice of settings, runs again at 8.5 bps.
Both runs add the surcharge for each market’s cost class, including builder-deployed
markets. Funding follows the actual settlements. At a positive rate the long pays and
the short receives.

## The benchmark

The benchmark is what a person could hold instead: an equal mix of Bitcoin, the S&P 500 and cash
at 4% a year, rebalanced every day, bought at the first test bar with no costs.
Bitcoin is its close at each UTC midnight in the same store; the S&P 500 is its close each trading
day, counted from the UTC midnight after it, and holding over weekends and holidays. Bitcoin, the
S&P 500 and cash alone are reported beside it, and so is holding an equal-weight basket of the
store's markets, which verdicts before 2026-11-21 were judged against.

## The verdict

- **R1, beat what you could hold.** At both costs the curve makes more than the mix and more than
  cash, and its worst fall is no deeper than 1.5 times the mix's. Level with the mix
  isn't beating it.
- **S2, more than luck.** The strategy's daily log return (UTC midnight to midnight, at the base
  cost) less cash's is regressed on Bitcoin's and the S&P 500's over the same days less cash's.
  The intercept is its alpha: what it made beyond cash and beyond what their own moves explain. Its
  one-sided p-value uses the larger of the Newey-West error (Bartlett weights,
  `floor(4 * (n/100)^(2/9))` lags) and the ordinary one, and must fall below the Sidak cut
  `1 - (1 - 0.05)^(1/Neff)`,
  where Neff counts every strategy tried on that store: the ones tried before the record opened
  and every one counted since, whether or not it reached a verdict. For a fixed number of
  independent trials with no edge and uniformly distributed p-values, the cut holds the chance that
  luck alone passes S2 for any strategy on that store to 5%. The cutoff tightens with every count.
  Hyperliquid's crypto store, its store including builder-deployed markets and its spot research
  share one Neff: their prior counts and every evaluation on any of them. Moving a strategy
  between these stores cannot give it a looser luck-test bar. Other stores retain separate counts.
  Without Bitcoin and the S&P 500 on every tested day there is no mix and no alpha, so the verdict
  fails both. Verdicts judged before 2026-11-21 held R1 against holding the store's markets and
  tested the probabilistic Sharpe of the daily log return over holding instead (`psr_p`), and the
  record keeps them as they were.
- **Verdict pass** exactly when R1 and S2 both pass. The listing tiers below distinguish this
  result from an Early listing.

Every verdict also reports, without judging on them, the share of test windows that beat their
hold on both counts, the median window's edge, and the mean edge without the two best windows.

![An example p-value of 0.001 clears S2 at 51 attempts and misses at 52.](../assets/readme/cut.svg)

For this example, run `python -m archon_contract cut 51` and `python -m archon_contract cut 52`
with the package installed. The comparison is strict. A p-value equal to the cutoff fails S2.

## Listing

A strategy is listed from its verdict on the markets Hyperliquid trades. That verdict and its
latest verdict on every other store it was tested on must meet the applicable tier's requirements
under the current standard:

- **Proven.** Every verdict passes R1 and S2, each at its store's Neff today.
- **Early.** Every verdict passes R1 and made money at both costs, but S2 is not met on at least
  one store. Each also
  needs at least 548 tested days, at least 8 independent bets, an
  annual return of at least 10% at the higher cost, and a luck-test p-value
  below 0.05. No closed forward window may have fallen as far as holding did over the
  same days.

Independent bets measure how broadly returns are spread across consecutive 30-day blocks,
rather than being carried by a few blocks. The Early floor does not replace S2's across-trial
luck control: an Early strategy has not earned Proven status.

A failure of R1 on any store withholds the strategy. A forward-window demotion withdraws it
from both tiers. As later counts tighten S2, a Proven strategy can fall to Early if it still
qualifies. Entries rank Proven first, then by annual excess Sharpe, then by drawdown advantage
at the higher cost; near-duplicates list once. A strategy is offered for Hosted only while its
tested span, replayed on the market data it trades on, still makes money and beats holding on
return and worst fall.

Nothing keeps the catalogue full. When no strategy passes, nothing is listed.

## Forward windows

![Register before the first close. After the fixed end, score the replay or wait for missing inputs. A window still missing inputs after the grace period can end unscored.](../assets/readme/window.svg)

A 50-day forward window trades one setting of a strategy on live Hyperliquid
prices from the next close after it's written. It's never shortened, re-dated or scored early. Once
it ends, it's scored once, by replaying the strategy on the window's closed prices with the same
book and costs as the test. If a required signal or cohort capture still falls short
14 days after the last close, the trial can end without a score. The record names
each stalled source and its last observation. The strategy can enter another trial.

A window can withdraw a strategy, never list one. Either of these conditions triggers a
permanent withdrawal.

- A hosted run of the same window strays from the replay by more than 2 points of
  return after its funding is priced on the replay venue.
- The window falls deeper than the strategy fell over its whole walk-forward at
  8.5 bps.
