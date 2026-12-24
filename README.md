<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/readme/hero-dark.svg">
  <img alt="Archon, the trading desk that improves itself" src="assets/readme/hero-light.svg" width="100%">
</picture>

# Archon

**Archon researches and trades one portfolio across individual Hyperliquid accounts.**
Agents propose strategies. The desk screens ideas on older data. Before a candidate reaches
the main test, the desk registers its rules and counts the attempt. Both successes and
failures shape the next round of research.

[See the desk](https://archon.quest/desk) · [Explore the architecture](docs/architecture.md) ·
[Run the verifier](#run-the-verifier) · [Read the standard](docs/standard.md)

![The desk applies R1 and S2 to candidates that reach the main test and learns from both successes and failures.](assets/readme/desk.svg)

This is the public **evaluation standard and record verifier**. With Python 3.10+ and
the standard library, you can follow a proposal from registration to verdict, check the
math and see what happens when someone changes a single field.

## One portfolio can produce opposite orders

At the same close, Archon can buy for one account and sell for another. Both are following
the same portfolio. The engine starts with what Hyperliquid says each account holds and
plans the difference.

![With a target of five units, the plan buys three for an account holding two, sells two for one holding seven and leaves five alone.](assets/readme/targets.svg)

In this example every account has the same five-unit target. The trader sends reductions
first and checks available capital again before opening new positions. The same planner
runs on Archon Hosted and in a [Self-hosted Docker container](https://archon.quest/docs/self-hosting/).

[Follow a decision through the stack](docs/architecture.md), including
[what happens when the exchange reply goes missing](docs/architecture.md#when-the-reply-goes-missing).

## Run the verifier

The [demo](src/archon_contract/__main__.py) builds a five-line research record from
synthetic data. Run it from a terminal on macOS or Linux. It works offline after cloning.

```sh
git clone https://github.com/archonHL/archon.git
cd archon
PYTHONPATH=src python3 -m archon_contract demo
```

The demo verifies the original, then flips the verdict on line 4. In the second experiment
it rebuilds the hash chain around the edit. **Both edits are caught, for different reasons.**

![Editing verdict 4 breaks the link on line 5. Relinking leaves a contradiction between the R1 fields on line 4.](assets/readme/chain.svg)

```text
edited    line 4: R1 true -> false
refused   line 5 is out of sequence or its chain is broken
rewrote   the chain from line 4 on, so every hash links again
refused   record 4: the verdict r1 differs from its record
```

To keep the original, give the demo a new directory. The verifier finds the full verdict
beside the record and recomputes the benchmark and luck test from 730 days of sample data.

```sh
PYTHONPATH=src python3 -m archon_contract demo --save sample
PYTHONPATH=src python3 -m archon_contract verify sample/record.jsonl
```

[Recompute the verdict in Python](docs/walkthrough.md) · [Check a record of your own](docs/record.md#inputs-for-verification)

## How a strategy earns a listing

Every January and July, the historical test moves forward six months. The evaluator picks
a setting using only earlier prices. The next six months count toward the score. Only
then can those prices help choose the following setting.

![Three successive tests. Each half-year joins the fitting history after its test has finished.](assets/readme/walk-forward.svg)

The evaluator runs the whole process twice, with base fees of 5.5 and 8.5
basis points per side. Both runs include market-specific charges and funding.

- **R1 measures the result.** At both costs the strategy must beat cash and an equal mix
  of Bitcoin, the S&P 500 and cash. Its worst fall can be at most 1.5 times the mix’s.
- **S2 tests the evidence.** How much of the result remains after accounting for cash
  and market moves? The test for that edge gets stricter with every counted attempt.

**Proven** requires both tests across all relevant market datasets. **Early** requires
R1, a positive result at both costs and [additional evidence](docs/standard.md#listing)
when S2 falls short. A [forward window](docs/standard.md#forward-windows) on live prices
can withdraw a strategy. It can never list one.

## Why one more trial matters

A strategy can lose Proven status without a single price changing. Suppose its p-value
is **0.001**. At 51 counted trials it clears S2. At 52 it misses.

![The Sidak cutoff falls from 0.00100525 at 51 trials to 0.000985923 at 52, crossing the example p-value of 0.001.](assets/readme/cut.svg)

```sh
PYTHONPATH=src python3 -m archon_contract cut 51
PYTHONPATH=src python3 -m archon_contract cut 52
```

Even a failed experiment gives the desk another chance to find a lucky winner. The
[record](docs/record.md) preserves the cutoff used for each verdict. The desk checks
[listing eligibility](docs/standard.md#listing) against the count **today**.

## Explore the source

- [How are returns and luck measured?](docs/standard.md#the-verdict) · [standard.py](src/archon_contract/standard.py) · [Planted edges and noise](tests/test_standard.py)
- [What does a copy prove?](docs/record.md#lines-and-the-chain) · [record.py](src/archon_contract/record.py) · [Edited records and reveals](tests/test_record.py)
- [When is a strategy withdrawn?](docs/standard.md#forward-windows) · [windows.py](src/archon_contract/windows.py) · [Timing and withdrawals](tests/test_windows.py)

To install the package and run the test suite from the repository root, use a virtual environment.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[test]'
python -m pytest -q
```

[Archon](https://archon.quest) · [Engine reference](https://archon.quest/docs/engine/) ·
[Documentation](https://archon.quest/docs/) · [Key safety](https://archon.quest/docs/safety/) ·
[Apache 2.0 license](LICENSE)
