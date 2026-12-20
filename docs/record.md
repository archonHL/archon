# The record

[Archon](../README.md) · [Architecture](architecture.md) · [Evaluation standard](standard.md) · [Python walkthrough](walkthrough.md)

Everything the desk registers, counts, judges and forward-tests is a line in one append-only
record. [`record.py`](../src/archon_contract/record.py) reads it and checks it.

## Inputs for verification

The verifier needs a complete `record.jsonl` file. The website’s timeline shows selected fields;
its rows do not contain all the bytes needed to recompute each hash. Production record and verdict
files are not included in this repository. The [walkthrough](walkthrough.md) uses the sample created by `demo --save sample`.

A complete record lets `verify` check the chain and the decisions recorded in it. To recompute S2
from daily figures, also supply the full verdict files, named by their hashes, in a `verdicts`
folder beside the record. The command accepts `--bodies` for a different folder.

![The record holds the decisions. Full verdicts add daily data to recompute the mix and S2.](../assets/readme/evidence.svg)

## Lines and the chain

The record is one file with one JSON object per line, written with sorted keys and no spaces.
Every line carries:

| Field | What it is |
|---|---|
| `seq` | The line's number, from 1 |
| `kind` | What the line records (below) |
| `prev_sha256` | The sha256 of the exact bytes of the line before it, without its line break; `null` on line 1 |
| `written_utc` | When it was written |

The first and only `genesis` is line 1. Each following line names the hash of the previous
line. Change a verdict and leave the next line alone, and the next link breaks.

![The demo edits line 4, breaking the link on line 5. Even with repaired links, the changed R1 field contradicts its embedded verdict.](../assets/readme/chain.svg)

The **head** is the SHA-256 of the last line. `verify` prints it alongside the number of
lines checked. Compare it with an independently retained head for the same length to detect
a rewritten history. For a longer copy, compare the hash at the saved line number after
checking the chain. A shorter copy lacks that checkpoint. On its own, a consistent copy
cannot establish who published it or whether later rows exist.

Here is a shortened example of a counted attempt.

```json
{"kind":"spend","prev_sha256":"…","procedure_hash":"…","seq":3,"store":"hyperliquid","written_utc":"…"}
```

## Kinds

| Kind | Written | Holds |
|---|---|---|
| `genesis` | First, once | How many strategies were tried on each store before the record opened (`prior_groups`) |
| `register` | Before the strategy’s first counted test | Its hash. A hash registers once |
| `spend` | Before a counted run | The store and the strategy's hash. Each raises that store's Neff by one |
| `verdict` | After the run | R1, the S2 p-value with the Neff and cut it was judged at, the figures at both costs, and the sha256 of the whole verdict, whose daily figures are kept beside the record |
| `window-open` | Before the window's first bar | The strategy, its setting, the replay version and the first and last bar |
| `demotion` | When a window withdraws a strategy | The window and why |
| `window-close` | Once the window has ended | The replay, the hosted run's return, and the verdict it was compared with |
| `window-unscored` | Once a required data source is still short 14 days after the end | The window, strategy and last observed timestamp of each stalled source |
| `flagship` | When a strategy becomes the one every hosted account trades | Its hash, the day it took over, why, and the strategy it replaced. The latest is current. Earlier verdicts and window records stay intact |

## What `verify` checks

- Every line follows the one before it, numbered in order, and the genesis is line 1.
  Each JSON object in the record and any supplied full verdict has unique keys.
- The genesis supplies `prior_groups` as an object of nonnegative integer counts. An empty object
  or a zero count is valid; booleans, fractional values and negative counts are refused.
- A strategy is counted only once registered, and judged only once counted on that store.
- Each procedure definition supplied in a registration or verdict hashes to the strategy it
  names, including the definition in a supplied whole verdict. Registrations and verdicts may
  omit the definition, except that checking an unscored window needs its registered definition.
  Hashing follows the writer's encoding of correctly typed empty optional fields, including
  omitted empty market and gate lists in nested sleeves. Other nested values,
  unknown fields and numeric types retain their identity. This checks the supplied definition;
  replaying its trades also requires the market data.
- A flagship transition names a previously registered strategy, different from the current one.
  Its `replaces` names the current flagship; the first has no predecessor (`null` or absent).
  A strategy can return after another has replaced it. These history checks do not judge the choice.
- Each verdict's Neff is every strategy tried on its store before it, its cut is the Sidak cut
  for that Neff, and its R1 and S2 follow from its own figures. The `hyperliquid`,
  `hyperliquid-all` and `hyperliquid-spot` stores share the sum of their genesis counts and every
  evaluation on any of them. Other stores keep separate counts; counting the same strategy on
  two Hyperliquid stores adds two evaluations, even if only one reaches a verdict.
- The verdict's p-value agrees with its S2 claim. Its procedure hash, venue and R1 result, when stated
  in the verdict, agree with the record line that contains it.
- Each supplied full verdict matches its SHA-256 and its record line. For version 2,
  the verifier uses daily log returns for the strategy, Bitcoin and the S&P 500 to recompute
  the S2 p-value. It also recomputes the recorded mix from the two market series and cash
  when a benchmark is present. Version 1 uses daily excess over holding for S2.
- Each window opened before its first bar, runs 50 days, closed only after it
  ended, was compared with its strategy's latest verdict, and withdrew its strategy exactly when
  the standard says it must. A strategy has only one open window at a time, across all stores,
  and a later window starts after its previous scored or unscored outcome was recorded.
  Its withdrawal and close rows must name the procedure in its opening.
  `windows.bound(opening)` reads the opening's `replay_version` as the integer 1 or 2.
  When that field is absent, only the original `standard_version` of 1 can select replay 1.
  The verifier refuses other missing or unsupported replay numbers.
  When the registration supplies its definition, the opening selects a setting from its grid,
  including exactly one registered setting for each nested sleeve, and starts at its interval's
  next close. Registrations containing only a hash cannot supply those two checks.
  This checks membership by value: integer and real numbers can match, but booleans are distinct.
  The private evaluator's parameter types are a separate check; matching a registered value
  does not certify that the evaluator can read that setting.
  Any supplied opening dates and replay first or last dates must name the same instants as the
  opening's integer millisecond boundaries. Dates carry an explicit UTC or numeric offset;
  only the seconds field can carry a fraction, compared without rounding in both clock and offset. Equivalent time zones
  and precision are accepted; a changed instant is refused. These checks bind the supplied setting and period;
  they do not replay the trades or assume that every intermediate bar was observed.
  If a scored close supplies replay bar or market counts, each must be a positive integer.
  Older compact closes can omit either count; the counts do not establish complete market or bar coverage.
  Replay return and drawdown must be finite numbers. Supplied hold figures, fees and non-null hosted
  returns must also be finite numbers, never booleans. An absent or null hosted return remains unavailable.
  A referenced verdict must supply a finite numeric stress drawdown, including in its whole body when supplied.
  These checks make the withdrawal comparison readable; they do not recompute replay performance.
- A window that ends without a score has waited 14 days past its end. Its row
  names the sources that stopped and their last observations. It contains no performance figures or withdrawal.

## Checking a revealed commitment

A commitment fixes the content of a submission before the body is revealed. Here is a
small example using the [Python API](../src/archon_contract/record.py). The JSON field
order and whitespace differ, but both encodings give the same canonical bytes.

```python
from archon_contract import record

salt = b"example salt"
digest = record.sha256(salt + b'{"a":1,"b":2}')
record.verify_reveal(digest, salt, b'{ "b": 2, "a": 1 }')
```

`python -m archon_contract verify-reveal DIGEST --salt-file SALT BODY` checks a supplied reveal.
`DIGEST` is exactly 64 hexadecimal characters. `SALT` is a file of nonempty raw salt bytes;
every byte counts, including a leading zero or trailing newline. `BODY` holds a UTF-8 JSON object.

The digest is SHA256 of the salt bytes followed immediately by the canonical body bytes.
The body uses the record's existing Python JSON convention: sorted keys in every object,
compact separators, ASCII-escaped Unicode and UTF-8 output, with no final newline. Object key
order and surrounding whitespace do not matter. Array order, explicitly present empty fields,
and the distinction between an integer and a floating-point value do. Duplicate object keys
and non-finite numbers are refused. Decimal and exponent tokens use Python's binary64 `float`
before serialization; for example, `1e-400` rounds to `0.0`. An independent implementation must
use the same number encoding.

The Python API is `record.verify_reveal(digest, salt_bytes, body_bytes)`. It returns without
error when the supplied preimage matches, and raises `RecordError` otherwise. The command
prints the result without printing the salt or body. It checks preimage equality; authenticated
registration, wallet identity and reveal timing require the associated public receipts.
