# Recompute a verdict by hand

[Archon](../README.md) · [All pages](README.md) · Next: [From an idea to an order](architecture.md)

Take a small record apart in Python. You'll check a link in the chain, count the tries, and work out the
mix and the luck test from daily returns, one function at a time. After each step you compare your answer
with what the record says. The data is made up and everything runs offline.

## 1. Get a record

You need Python 3.10 or later and a copy of this repository. From its top folder:

```sh
PYTHONPATH=src python3 -m archon_judge demo --save sample
```

This writes a small record to `sample/record.jsonl` and the full verdict behind it to `sample/verdicts/`.
It also shows two attempts to tamper with a copy, and why each is refused.

![One line of the record holds a verdict's fingerprint. The fingerprint matches one file of daily figures. Work the verdict out again from that file and you get the same result.](../assets/readme/evidence.svg)

## 2. Read its five lines

Start Python with `PYTHONPATH=src python3` and paste each block below, in order.

```python
from pathlib import Path
from archon_judge import record, standard, windows

root = Path("sample")
data = (root / "record.jsonl").read_bytes()
rows = record.rows(data)
genesis, registration, spend, result, opening = rows
print([(r["seq"], r["kind"]) for r in rows])
```

| Line | Kind | What it says |
| --- | --- | --- |
| 1 | `genesis` | Two strategies were tried before this record began |
| 2 | `register` | A strategy was written down, with its fingerprint |
| 3 | `spend` | One more try was counted |
| 4 | `verdict` | The strategy was judged, against a bar for three tries |
| 5 | `window-open` | Its live trial got a start and an end |

Now check a link yourself. Hash line 4 exactly as it is in the file, without its line break. Line 5 has to
name that hash.

```python
lines = data.split(b"\n")
assert record.sha256(lines[3]) == opening["prev_sha256"]
assert registration["procedure_hash"] == spend["procedure_hash"] == result["procedure_hash"]
assert opening["end_ms"] - opening["start_ms"] == windows.FORWARD_DAYS * windows.DAY_MS
```

Nothing printed means everything held. The last two lines check that lines 2, 3 and 4 are about the same
strategy, and that the trial has the right length.

## 3. Work out the bar

Two earlier tries and one new one make three. [The bar](standard.md#more-than-luck) for three tries is a
p-value just under 0.017.

```python
summary = record.check(rows)
count = summary["neff"][spend["store"]]
cut = standard.sidak(count)
assert count == 3 and result["s2"]["neff"] == count
assert cut == result["s2"]["cut"]
print(count, round(cut, 6))
```

You should see `3 0.016952`. In a longer record, `summary` holds today's counts, and each verdict keeps the
count it was judged at.

## 4. Work out the mix and the luck test

The full verdict holds three lists of daily log returns: the strategy's, Bitcoin's and the S&P 500's. The
days are numbers written as text, so sort them as numbers.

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

The mix, the p-value and both decisions match this version 3 verdict. For older verdicts, use `record.s2_p(body)`
to apply the luck test in force when they were written. The last line runs the full check, which finds one
verdict and one open trial.

One thing is taken on trust: that the daily returns are what the strategy really made at each cost. To check that
you'd trade it again, which takes the market data and the strategy itself.

## 5. Take the evidence away

Copy the record without its full verdict and check it again, back in your shell.

```sh
mkdir sample/chain-only
cp sample/record.jsonl sample/chain-only/
PYTHONPATH=src python3 -m archon_judge verify sample/chain-only/record.jsonl
PYTHONPATH=src python3 -m archon_judge verify sample/chain-only/record.jsonl \
  --bodies sample/verdicts
```

Both pass. Only the second one works out the luck test again, and it says so. If you point `--bodies` at a
folder with a verdict missing, the check fails.

[What a copy proves](record.md#what-a-copy-proves) lists what each kind of check can tell you.

Next: [from an idea to an order](architecture.md), the rest of what Archon does.
