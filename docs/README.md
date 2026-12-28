# Archon's docs, page by page

[Archon](../README.md) · Start with: [The rules every strategy is judged by](standard.md)

Everything about how Archon's trading strategies are judged, in a good order to read. Each page starts
in plain words and saves the exact details for further down.

1. [The rules every strategy is judged by](standard.md): what each one has to prove, and why.
2. [Judge your own strategy](your-own-strategy.md): run your backtest past the same rules with one command.
3. [The record that can't be quietly rewritten](record.md): how each test is written down, and how you can check it.
4. [Recompute a verdict by hand](walkthrough.md): reach a verdict yourself in a few lines of Python.
5. [From an idea to an order](architecture.md): what happens between a strategy being written and your account trading.

[Recompute a closed trial](panels.md#recompute-the-published-result) from the published strategy, prices and funding.
You can also [test the settings on earlier prices](panels.md#test-the-settings-on-earlier-prices)
and [score that history](panels.md#score-the-history) with your own benchmark closes and trial count.

If you have weights, [use the prices of a closed trial](panels.md) or [supply your own](book.md) to replay a
portfolio at both cost levels. For daily returns and funding, you can also [run the numerical screen
and simulate new paths](calibrate.md). Then [measure how often a rule passes](calibrate.md#how-often-does-a-rule-pass)
with and without a known effect. To compare two implementations on one computer,
[time the price rules](speed.md) and check every decision.

The trading bot has its own docs at [archon.quest/docs](https://archon.quest/docs/).

## Run the commands

With Git and [uv](https://github.com/astral-sh/uv) there's nothing else to install. Put
`uvx --from git+https://github.com/archonHL/archon` in front of any `archon-judge` command on these pages:

```sh
uvx --from git+https://github.com/archonHL/archon archon-judge luck
```

From a copy of this repository, Python 3.10 or later is enough:

```sh
PYTHONPATH=src python3 -m archon_judge luck
```

In Windows PowerShell, run `$env:PYTHONPATH="src"` once, and then `py -m archon_judge luck`.

`luck` flips a thousand coins as if they were strategies, and shows the judge turning down the best of them.
It's a good first run.
