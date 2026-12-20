# From research to an order

[Archon](../README.md) · [Evaluation standard](standard.md) · [Record format](record.md) · [Python walkthrough](walkthrough.md)

The desk tests years of prices to choose a portfolio. At each close, the portfolio
sends the engine a target weight for each market and the time of the decision.

![The desk produces a portfolio and a record. The offline verifier checks the record. The planner combines portfolio weights and account state, then the trader sends orders to Hyperliquid.](../assets/readme/system.svg)

## What changes between experiments

The desk can change the strategy, the markets it considers or how it combines ideas.
Each change to the rules produces a new hash. The desk screens proposals on older data.
It counts each candidate before the main test, so even a failed run
[tightens the next statistical cutoff](standard.md#the-verdict).

Two strategies can both pass in isolation and still take the same side of the same
market on the same day. The desk tests the combined holdings, including what it costs
to move from one day’s portfolio to the next. The combination must qualify and start its live trial before it
can [become the Archon portfolio](https://archon.quest/docs/engine/#the-archon-portfolio).

A portfolio change gets a `flagship` entry in the [research record](record.md#kinds).
The verifier checks that the new entry names a registered strategy and correctly identifies
the one it replaces. The earlier strategy’s history stays available.

## One close, three plans

Suppose three accounts each have 1,000 units of capital. A market closes at 100 and
the portfolio assigns it half the capital. The target is five units of that market.

![At a target of five units, the planner adds three to a holding of two, trims two from seven and leaves five alone.](../assets/readme/targets.svg)

The first account gets an entry budget of 300. The second gets a reduce-only sale
of two units. The third needs no order. An entry specifies how much to spend, while
a reduction specifies how much of an existing position to close.

The planner is a pure Python function. Its caller supplies the decision, the account
snapshot and the saved state. That separation lets us run a close again with any one
input changed.

| Change one input | How the plan changes |
| --- | --- |
| An earlier order filled in part | Only the remainder is still due. |
| The account paused new entries | Exits still run. |
| The owner withdrew funds | The stored peak moves down by the withdrawal, keeping that transfer out of the halt calculation. |

The trader sends reductions first. Before a new entry it reads the account again.
A planned sale frees no room by itself. Even an acknowledged fill has to appear in
the account read before its proceeds can support the next order.
[Order handling](https://archon.quest/docs/engine/#orders) covers price limits,
post-only entries and immediate-or-cancel orders.

## When the reply goes missing

Two exits travel in one request. The connection drops before the response arrives.
One timeout now hides two potentially different results.

![The trader saves two order IDs before sending. A lookup confirms A. B is unseen until after a restart. Its later fill prevents a second send.](../assets/readme/recovery.svg)

This example combines two cases from the execution tests. Each attempt has its own ID,
saved before sending. A lookup finds that A filled. Hyperliquid has no record of B yet.
The original request could still arrive, so B stays pending. After a restart the trader
recovers its ID. A later lookup finds the fill and the trader drops the retry.

- **An unseen order can still arrive.** The trader lets the request expire and checks
  again before it treats an unseen attempt as unsent. If the lookup itself fails,
  the attempt stays unresolved.
- **A cancelled order can have traded.** If the order started at five units and the
  exchange cancelled the last two, the trader counts three executed units. The next
  plan starts from the exchange’s positions.

The [restart guide](https://archon.quest/docs/engine/#restarts) describes the separate
state for unfinished entries, unanswered requests and the halt. The private execution log
records what the bot observed. It never authorizes a retry.

## How we check the implementation

**Compare every close.** We run a simulated account and the research portfolio over the
same sequence of candles. At each close we compare the markets traded, each position’s
weight and the account value. A test that checked only the ending balance could miss a
trade in the wrong market. One regression test deliberately fills available places in
alphabetical order and checks that this diverges from the strategy’s ranking.

**Move prices between closes.** After all entries fill, the test moves prices up and
down and asks the planner for another check. With the same decision and no unfinished
entries, the planner must leave the account alone. These comparisons isolate sizing
and timing. We test [fees and funding](standard.md#costs) separately.

**Compute the verdict twice.** The desk uses Python and NumPy. The public verifier uses
the Python standard library. We feed both implementations the same daily series and
compare the benchmark, the statistical cutoff and the p-value. The public
[statistics tests](../tests/test_standard.py) include both a planted edge and pure noise.

## Where the code runs

| Component | Implementation |
| --- | --- |
| Research | Python and NumPy evaluate historical windows and assemble the portfolio. Each event adds a line to the SHA-256 chain. |
| Account | A FastAPI service exposes the portfolio decision and account controls. Hosted and [Self-hosted](https://archon.quest/docs/self-hosting/) run the same planner and trader. The Self-hosted Docker container signs locally. |
| Exchange | The trader uses the Hyperliquid Python SDK to sign orders. The next check reads positions from the exchange. |
| Verification | [`archon_contract`](../src/archon_contract/) reads JSON Lines and full verdicts offline. [Run it on a saved example](walkthrough.md). |
