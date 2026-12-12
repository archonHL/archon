# Recompute a verdict

[Archon](../README.md) · [Architecture](architecture.md) · [Evaluation standard](standard.md) · [Record format](record.md)

Start with synthetic data from the [demo](../src/archon_contract/__main__.py). By the end
you’ll have checked a hash link, reconstructed the trial count and recomputed the benchmark and
luck test from daily returns.

## Save the inputs

From the repository root, use Python 3.10 or later. If you already saved `sample/`
in the [quickstart](../README.md#run-the-verifier), go straight to `verify`.

```sh
PYTHONPATH=src python3 -m archon_contract demo --save sample
PYTHONPATH=src python3 -m archon_contract verify sample/record.jsonl
```

The first command keeps the original files and runs the two edits on temporary copies.
It refuses to overwrite an existing directory. The second command reads the saved record
and automatically finds the adjacent `verdicts/` directory.

![The record supplies links and reported decisions. The verdict hash identifies the file containing the daily series for the benchmark and S2.](../assets/readme/evidence.svg)

## Read the five lines

Start a Python session with `PYTHONPATH=src python3`. Run the following blocks in order
in that session.

```python
from pathlib import Path
from archon_contract import record, standard, windows

root = Path("sample")
data = (root / "record.jsonl").read_bytes()
rows = record.rows(data)
genesis, registration, spend, result, opening = rows
print([(r["seq"], r["kind"]) for r in rows])
```

| Line | Event | What to look for |
| --- | --- | --- |
| 1 | `genesis` | Two earlier attempts on the Hyperliquid store |
| 2 | `register` | The hash identifying this strategy |
| 3 | `spend` | One more counted attempt |
| 4 | `verdict` | R1, the S2 p-value and cutoff, and the full verdict’s hash |
| 5 | `window-open` | The start and end of the forward window |

Try one link by hand. Hash line 4 exactly as stored, without its terminating newline.
Line 5 must name that digest. Reformatting the JSON before hashing would change the bytes.

```python
lines = data.split(b"\n")
assert record.sha256(lines[3]) == opening["prev_sha256"]
assert registration["procedure_hash"] == spend["procedure_hash"] == result["procedure_hash"]
assert opening["end_ms"] - opening["start_ms"] == windows.FORWARD_DAYS * windows.DAY_MS
```

## Reconstruct the cutoff

For this sample, the two earlier attempts and one new `spend` give a count of three.
The real [counting rule](standard.md#the-verdict) pools three Hyperliquid stores.
The verifier applies that rule as each verdict appears.

```python
summary = record.check(rows)
count = summary["neff"][spend["store"]]
cut = standard.sidak(count)
assert count == 3 and result["s2"]["neff"] == count
assert cut == result["s2"]["cut"]
print(count, round(cut, 6))
```

You should see `3 0.016952`. In a longer record, `summary` reports the **final** counts.
A later attempt can change the current cutoff without changing this line.

## Recompute the benchmark and S2

The full verdict adds three series of daily log returns. The keys are day numbers written
as strings. Sort them numerically so day 10 follows day 9.

```python
import json
from math import isclose

digest = result["verdict_sha256"]
raw = (root / "verdicts" / f"{digest}.json").read_bytes()
assert record.sha256(raw) == digest
body = json.loads(raw)
days = sorted(body["daily_book"], key=int)

def daily(key):
    return [body[key][d] for d in days]

book, btc, spx = map(daily, ("daily_book", "daily_btc", "daily_spx"))
mix = standard.mix(btc, spx)
p = standard.alpha_p(book, [btc, spx])
assert mix == body["benchmarks"]["mix"]
assert isclose(p, result["s2"]["psr_p"], rel_tol=1e-9, abs_tol=1e-12)
assert (p < cut) == result["s2"]["passes"]
assert standard.r1(body["levels"], mix) == result["r1"]
print(record.check(rows, root / "verdicts"))
```

The final call checks one verdict and one open window. The demo supplies constructed
figures for the two cost levels. R1 compares those figures with the benchmark.
The daily series let you independently calculate the benchmark and S2.
Replaying individual trades would require the original market data and strategy.

## Try a different input

Run these commands from the shell. The first uses a record copy on its own. The second
supplies the full verdicts explicitly. Look for `each S2 recomputed from its daily series`
in the second result.

```sh
mkdir sample/chain-only
cp sample/record.jsonl sample/chain-only/
PYTHONPATH=src python3 -m archon_contract verify sample/chain-only/record.jsonl
PYTHONPATH=src python3 -m archon_contract verify sample/chain-only/record.jsonl --bodies sample/verdicts
```

If a verdict directory is supplied but a referenced file is missing, verification fails.
For a record from another source, see [input requirements](record.md#inputs-for-verification)
and [how to compare a chain head](record.md#lines-and-the-chain).
