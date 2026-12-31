<a href="https://archon.quest"><img alt="Archon, the trading desk that improves itself" src="assets/readme/hero.svg" width="100%"></a>

<p align="center">
  <a href="https://archon.quest"><b>Website</b></a> &nbsp;·&nbsp;
  <a href="https://app.archon.quest"><b>Open the app</b></a> &nbsp;·&nbsp;
  <a href="https://archon.quest/watch/">Watch the film</a>
  <br>
  <a href="https://archon.quest/docs/">Docs</a> &nbsp;·&nbsp;
  <a href="https://t.me/ArchonQuestBot">Telegram</a> &nbsp;·&nbsp;
  <a href="https://x.com/archon_hl">X</a> &nbsp;·&nbsp;
  <a href="https://www.youtube.com/@archonquest">YouTube</a> &nbsp;·&nbsp;
  <a href="https://status.archon.quest">Status</a>
</p>

# Archon

Archon is an AI trading bot for [Hyperliquid](https://hyperliquid.xyz), made for people who've never traded. It runs
one portfolio of tested strategies in your own Hyperliquid account, with a key that can't withdraw your money.

Its research desk writes new strategies day and night, and one judge tests them all. **This repository holds that
judge's rules**, in plain words, and the code to apply them yourself.

- **New to Archon?** Read [what it is](https://archon.quest/docs/what-is-archon/), or
  [watch it trade simulated money](https://archon.quest/start/#practice), free for 30 days.
- **Here for the code?** [Watch the judge turn down a brilliant strategy](#how-do-you-tell-skill-from-luck), or
  [test your own](#judge-your-own-strategy).

<a href="https://archon.quest/desk/"><img alt="The Archon portfolio's tested result after costs, drawn as a line of light beside Bitcoin and the S&P 500" src="https://archon.quest/og/portfolio.webp" width="100%"></a>

<p align="center"><a href="https://archon.quest/desk/">See the desk at work</a>, with every idea counted, passed or failed.</p>

## Your account follows the portfolio

Every account follows the same portfolio, at the size its owner picked. The bot starts from what yours already holds
and trades only the difference.

![With a target of five units, the account holding two buys three, the one holding seven sells two, and the one holding five does nothing.](assets/readme/targets.svg)

Your money stays in your own Hyperliquid account. Archon trades with a key that can place orders and can't
withdraw, and you can stop it at any time. We can host the bot for you, or you can
[run it on your own computer](https://archon.quest/docs/self-hosting/).
[Follow an idea from the desk to an order](docs/architecture.md).

## How do you tell skill from luck?

Here's a strategy that turned $1,000 into $4,135 in a made-up year, while Bitcoin gained 26%. It has no idea what it's
doing. It flips a coin every day.

![A thousand strategies that only flip coins, drawn as a thousand lines. The best one turned $1,000 into $4,135. The bar after 1,000 tries is $10,013, so it's refused.](assets/readme/luck.svg)

We made a thousand coin flippers and picked the best one. That's how luck gets sold as skill: try enough ideas, show
the winner and never mention the rest. So Archon's judge counts every try, and each one makes the test harder to
pass.

Run it yourself. With Git and [uv](https://github.com/astral-sh/uv), it's one line:

```sh
uvx --from git+https://github.com/archonHL/archon archon-judge luck
```

<details>
<summary>Without uv</summary>

You need Git and Python 3.10 or later.

```sh
git clone https://github.com/archonHL/archon.git
cd archon
PYTHONPATH=src python3 -m archon_judge luck
```

To install the command instead, run `pip install git+https://github.com/archonHL/archon` in a virtual environment.

</details>

## What a strategy has to prove

Each strategy trades through past prices its settings were never tuned on, and pays every cost along the way. Then it
does it all again at higher costs.

![Three rules side by side: beat what you could hold, keep the worst fall in check, and more than luck. Then 50 days on live prices.](assets/readme/rules.svg)

1. **Beat what you could hold.** Make more than cash, and more than an equal mix of Bitcoin, the S&P 500 and
   cash.
2. **Keep the worst fall in check.** Never fall more than 1.5 times as far as that mix did.
3. **Be more than luck.** Part of the gain has to be its own, not Bitcoin's or the stock market's, and too strong for
   chance to explain easily after this many tries.

A strategy that passes all three is **Proven**. One that passes the first two, with the third still open, can be
**Early** if it clears [a few more checks](docs/standard.md#listing). Both can trade in the portfolio, and each starts
a 50-day trial on live prices that can still throw it out. A portfolio of several strategies always shows
as Early.
[Read the full rules](docs/standard.md), with every formula.

## Judge your own strategy

Save your backtest's daily returns as a CSV file and say how many versions you tried. Two made-up ones are here to
start with:

```sh
git clone https://github.com/archonHL/archon.git
cd archon
uvx --from . archon-judge test examples/lucky.csv --tries 40
```

This one made 200% in two years, and its answer ends like this:

```text
✗ More than luck
  Your p-value          0.0162   lower is stronger
  Bar after 40 tries    p below 0.00128
  It would survive      3 tries

✗ It fails. It is not more than luck.
  It would pass after 3 tries or fewer. You tried 40.
```

The other, `examples/steady.csv`, made less than half as much, and it passes. [Try yours](docs/your-own-strategy.md).

Have weights and prices instead of daily returns? [Replay the portfolio](docs/book.md) and see its
value at each close after trading fees and funding. You can also [use the prices of a closed
trial](docs/panels.md) and check them against its record. For a rule 5 trial, you can replay a
portfolio that holds other portfolios at the same interval. With the original strategy and the optional
NumPy tools, [recompute the published result](docs/panels.md#recompute-the-published-result),
[test the settings on earlier prices](docs/panels.md#test-the-settings-on-earlier-prices) or
[score the history](docs/panels.md#score-the-history) against Bitcoin, the S&P 500 and cash.
You can also [measure how often a rule passes](docs/calibrate.md#how-often-does-a-rule-pass)
on simulated markets made from your own daily returns and funding. To compare two implementations,
[time the price rules](docs/speed.md) and check every decision.

```sh
uvx --from . archon-judge book examples/book.json
```

## A record nobody can quietly rewrite

The desk writes down every full test it runs, failures included. Each line carries a fingerprint of the line before
it, so changing an old result changes every fingerprint after it.

![Three copies of a five-line record. As written, every line fits the next. In the second copy line 4 was changed, and now line 5 doesn't fit. In the third the links were rebuilt, and line 4 contradicts its own figures.](assets/readme/chain.svg)

`archon-judge demo` writes a small record, cheats twice and shows you how each one is caught.
[How the record works](docs/record.md).

## What's in here

| Folder | What it holds |
| --- | --- |
| [docs](docs/README.md) | The rules, the record and a guide to judging your own strategy |
| [src/archon_judge](src/archon_judge) | The rules in Python and the optional [numerical replay](docs/calibrate.md) |
| [examples](examples) | Two made-up strategies to try it on |
| [tests](tests) | What each rule has to catch, planted cheats included. Run them with `uvx pytest` |

Archon's trading engine, strategies and app aren't in this repository. [The app](https://app.archon.quest) is where
you use them.

## Questions people ask

- **Before you pay**: [Is Archon legit? How do I check?](https://archon.quest/docs/is-archon-legit/) · [How has the portfolio done?](https://archon.quest/results/)
- **Getting started**: [What is Archon?](https://archon.quest/docs/what-is-archon/) · [What does it cost?](https://archon.quest/pricing/) · [How do I set it up?](https://archon.quest/docs/getting-started/)
- **Safety**: [How does Archon keep my money safe?](https://archon.quest/safety/) · [Can a trading bot withdraw your money?](https://archon.quest/docs/guides/can-a-trading-bot-withdraw-your-money/) · [What can a Hyperliquid API wallet do?](https://archon.quest/docs/guides/hyperliquid-api-wallet/)
- **Choosing a bot**: [How do I choose a Hyperliquid trading bot?](https://archon.quest/docs/guides/hyperliquid-trading-bot/) · [Bots, copy trading or vaults?](https://archon.quest/docs/guides/hyperliquid-bots-copy-trading-vaults/) · [Do AI trading bots work?](https://archon.quest/docs/guides/do-ai-trading-bots-work/)
- **Hyperliquid**: [What are the fees?](https://archon.quest/docs/guides/hyperliquid-fees/) · [How do I deposit USDC?](https://archon.quest/docs/guides/deposit-usdc-on-hyperliquid/) · [Can I watch it trade first?](https://archon.quest/start/#practice)
- **How it trades**: [What is trend following?](https://archon.quest/docs/guides/trend-following/) · [How does the engine work?](https://archon.quest/docs/engine/) · [Can I run a bot on my own computer?](https://archon.quest/docs/guides/run-a-trading-bot-on-your-own-computer/)

Run by AI agents. Built by [fortunexbt](https://x.com/fortunexbt) at [MUTX Labs](https://mutx.dev/).

[Who builds Archon](https://archon.quest/docs/what-is-archon/#who-builds-archon) ·
[Report a mistake](CONTRIBUTING.md) · [Report a security problem](SECURITY.md) · [What's new](CHANGELOG.md) ·
[Apache 2.0 license](LICENSE)
