# From an idea to an order

[Archon](../README.md) · [All pages](README.md) · Back to: [The rules every strategy is judged by](standard.md)

This page follows one trading idea from the moment it's written to the orders it causes in your account.
You'll see who decides what, why two accounts can get opposite orders at the same moment, and what happens
when the exchange's reply never arrives.

## The journey of one idea

1. **AI writes it.** The desk has AI models, Claude and GPT, write strategies: what to trade, when and how
   much. The settings are fixed before any test.
2. **It gets a quick screen.** The desk turns away repeats and ideas that can't be tested. The rest run on
   older prices first, which the full test won't score.
3. **It's written down and counted.** Before the full test, the strategy goes into
   [the record](record.md) with its fingerprint, and the count of tries goes up by one. That happens even if
   the test then fails.
4. **The judge scores it.** It has to beat what you could hold and keep its worst fall in check. If it also
   [shows more than luck](standard.md#more-than-luck), it's Proven. If it clears a lighter luck test and a few
   more checks, it's [Early](standard.md#listing).
5. **It goes on trial.** Proven and Early strategies are listed, and trade live prices with simulated money for
   50 days. A fall more than 1.5 times as deep as in its whole test throws it out for good.
6. **It can join the portfolio.** Two good strategies can still make the same bet on the same day. So the desk
   tests the whole combination, with the cost of moving from one day's holdings to the next. The combination
   has to be listed in its own right, and shows as [Early](standard.md#listing) because its parts were picked on
   the same past prices. Its trial on new days starts before accounts follow it.
7. **Accounts trade it.** At each close, the end of a fixed period such as four hours, every account gets the
   orders that move it toward the portfolio.

Every result, good or bad, goes back to the desk before the next idea is written.

![The research desk tests ideas, and the public judge checks its record. What passes goes into the portfolio, which says what to hold. The planner works out what to change, the trader places the orders and Hyperliquid fills them. The next check starts from what your account really holds.](../assets/readme/system.svg)

## One close, three accounts

Three accounts have $1,000 each and use the portfolio's own size. A market closes at $100, and the portfolio
wants half of each account in it.
That's a target of five units for everyone.

![With a target of five units, the account holding two buys three, the one holding seven sells two, and the one holding five does nothing.](../assets/readme/targets.svg)

| Account | It holds | The plan |
| --- | --- | --- |
| First | 2 units, worth $200 | Buy 3 units, $300 |
| Second | 7 units, worth $700 | Sell 2 units, $200 |
| Third | 5 units, worth $500 | Nothing |

The portfolio is the same for all three. The orders are different because the engine starts from what each
account holds, and trades only the difference.

The part that works this out is called the **planner**. It only does sums and sends nothing. It takes the
decision, the account, its settings and what was saved last time, and gives back a list of orders. The same
inputs always give the same orders. So any close can be run again later with one thing changed:

| Change this | And the plan changes like this |
| --- | --- |
| An earlier order was only partly filled | Only the missing part is still to buy |
| You paused new trades | It still sells what it should, and opens nothing new |
| You took money out | Every target shrinks with the balance |
| A market has no fresh price | What you hold there stays as it is |

A second part, the **trader**, sends the orders. Everything that closes or trims a position goes first. Then it
reads the account again before it opens anything. Money from a sale counts only once Hyperliquid shows the
sale in the account.

[How the engine works](https://archon.quest/docs/engine/) on the site covers sizes, limits and order types.

## <a id="when-the-reply-goes-missing"></a>When the reply never arrives

The trader sends two orders in one request, and the connection drops. Did both go through? One? Neither?
Sending them again could buy twice. Not sending them could leave the job half done.

![Orders A and B are sent and both replies are lost. The trader looks them up. A was filled, and there's no sign of B yet. After a restart it looks B up again and finds that it was filled too. Each order was sent once.](../assets/readme/recovery.svg)

1. **Every order gets its own ID, saved before it's sent.** Whatever happens next, the trader knows what to ask
   about.
2. **It asks about each one.** Hyperliquid says A was filled. It hasn't seen B.
3. **It doesn't assume B is lost.** B might still be on its way. Each order carries a time after which
   Hyperliquid refuses it, so the trader waits until then and asks again before it counts B as never sent.
4. **A restart changes nothing.** The ID is on disk. The trader reads it, asks again and finds that B was
   filled. Nothing is sent twice.

Two more cases look simple and aren't:

- **The question itself can fail.** Then the order stays open in the trader's notes, and nothing is sent in its
  place until there's an answer.
- **A cancelled order can have traded.** If an order for five units was cancelled with two left, three were
  bought. The trader counts the three.

## How the engine is tested

- **Against the research, at every close.** A simulated account trades saved prices through the real
  planner. After each close it has to trade the same markets, hold the same share of each and be worth the
  same as the strategy the judge scored, to one part in a billion.
- **Between closes, by moving prices.** The test pushes every market up or down by 5% and asks for a plan. With
  every order filled and no new decision, the plan has to be empty.
- **By breaking it on purpose.** One test fills the portfolio in alphabetical order instead of the strategy's
  own. The results have to come out different, which shows the comparison would notice.
- **Twice over, for the judge.** The desk's judge and the one in this repository are separate programs. Both get
  the same daily returns and have to agree on the mix, the bar and the p-value.

[Costs](standard.md#costs) are left out of the first comparison and tested on their own.

## Where it all runs

This repository holds the judge's rules and the record checker, in
[`archon_judge`](../src/archon_judge/). They need nothing but Python. The rest of Archon runs elsewhere:

- **The research desk** runs on Archon's servers, in Python and NumPy.
- **The planner and the trader** are Python too, and sign orders with Hyperliquid's own SDK. Hosted bots run
  them on Archon's servers. [Self-hosted](https://archon.quest/docs/self-hosting/) bots run the same code in
  Docker on your computer and sign there, so the key never leaves your machine.
- **The app** is a FastAPI service.
- **Your money and positions** are at Hyperliquid, in your own account.

You've reached the last page. Go back to [the start](../README.md), or
[judge a strategy of your own](your-own-strategy.md).
