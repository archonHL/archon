# The record that can't be quietly rewritten

[Archon](../README.md) · [All pages](README.md) · Next: [Recompute a verdict by hand](walkthrough.md)

Archon's desk writes down every strategy it puts through a full test in one long file: the try, the result and what
happened next, failures included. Each line carries a fingerprint of the line before it, so an old line
can't be changed without it showing. This page explains how that works, what `verify` checks and what a
copy of the file can prove.

## <a id="lines-and-the-chain"></a>One line

The file holds one JSON object per line. This is the third line of the sample that `archon-judge demo`
writes. It counts a try. In the file it's a single line and the fingerprints are longer.

```json
{
  "kind": "spend",
  "prev_sha256": "73611776da3f…",
  "procedure_hash": "e0d49dcc595a…",
  "seq": 3,
  "store": "hyperliquid",
  "written_utc": "2026-10-26T08:00:00+00:00"
}
```

Four fields are on every line:

| Field | What it says |
| --- | --- |
| `seq` | The line's number, counting from 1 |
| `kind` | What happened, from [the list below](#kinds) |
| `prev_sha256` | The fingerprint of the line before. On line 1 it's `null` |
| `written_utc` | When the line was written |

The rest depends on the kind. Here, `procedure_hash` is the strategy's own fingerprint and `store` is
the market data it was tested on.

## The chain

A fingerprint is a SHA-256 hash of a line's exact bytes. Change one character and the fingerprint comes
out completely different. So every line locks the one before it.

![Three copies of a five-line record. As written, every line fits the next. In the second copy line 4 was changed, and now line 5 doesn't fit. In the third the links were rebuilt, and line 4 contradicts its own figures.](../assets/readme/chain.svg)

Say someone wants to swap a result afterwards, a pass for a fail or a fail for a pass. There are two ways to
try:

- **Change the line.** The next line still holds the old fingerprint, so the chain breaks there.
- **Change the line and rebuild every link after it.** The links match again, but now the verdict
  disagrees with the figures beside it. Every fingerprint from there to the end is different too.

`archon-judge demo` tries both on a small record and shows you why each one is refused.

The fingerprint of the last line is called the **head**. It stands for the whole file, so keep the head
and the number of lines whenever you check a copy. In any later copy, the line with that number has to
have the fingerprint you kept. If it doesn't, the file was rewritten. If the line isn't there, the file was
cut short.

## Kinds

| Kind | When it's written, and what it holds |
| --- | --- |
| `genesis` | Once, as line 1. How many strategies were tried on each store before the record began (`prior_groups`) |
| `register` | Before a strategy's first full test. Its fingerprint, which can register only once |
| `spend` | Before each counted test. The strategy and the store, whose count goes up by one |
| `submission` | A sealed outside attempt. Its track, public alias and commitment count as one try |
| `verdict` | After the test. R1 and S2, the count and the bar, the figures at both costs, and the full verdict's fingerprint |
| `window-open` | Before a live trial's first price. The strategy, its setting, and the first and last moment of the trial |
| `demotion` | When a trial throws a strategy out. Which trial, and why |
| `window-close` | After a trial has ended. Its result, and the verdict it was compared with |
| `window-unscored` | 14 days or more after a trial ends, if data is still missing. When each missing input was last seen |
| `flagship` | When accounts get a new portfolio to follow. The strategy, the one it replaced, the day and the reason |

[The rules](standard.md) explain R1, S2, counts and trials.

## <a id="inputs-for-verification"></a>Check a copy

```sh
archon-judge verify sample/record.jsonl
```

([How to run the commands](README.md#run-the-commands).) There are two things to check, and the second is
optional.

![One line of the record holds a verdict's fingerprint. The fingerprint matches one file of daily figures. Work the verdict out again from that file and you get the same result.](../assets/readme/evidence.svg)

- **The record**, a `record.jsonl` file, is enough to check the chain and every decision in it.
- **The full verdicts** hold the daily returns behind each result. With them, `verify` works out the mix
  and the luck test again from scratch. It looks in a `verdicts` folder beside the record, or wherever
  `--bodies` points.

You can make a sample of both with `archon-judge demo --save sample`. The desk's own record isn't in this
repository. [The desk's page](https://archon.quest/desk) shows its newest lines, but only some of each
line's fields, so those can't be used to recompute a fingerprint.

## What `verify` checks

It stops at the first thing that doesn't fit and names the line.

### The chain

- Lines are numbered in order, and each names the fingerprint of the one before.
- Line 1 is the `genesis`, and there's only one.
- No field appears twice on a line, and the last line is complete.

### The counting

- A strategy is counted only after it's registered, once per store.
- It's judged only after it's counted.
- Each verdict was held to the count at that moment: the tries from before the record, plus every
  `spend` so far. Hyperliquid's three stores
  [share one count](standard.md#what-counts-as-a-try).
- When a line includes the strategy's definition, that definition gives the fingerprint it claims.

### The verdicts

- The bar is the right one for the count, and S2 passes only if the p-value is below it.
- R1 follows from the returns and worst falls in the verdict.
- The summary on the line and the verdict inside it agree.
- When a line gives fingerprints for the index and all four series, the full verdict must match both.
  This checks the dates and every return, even if a change leaves the rounded score unchanged.
- With the full verdicts, each file has the fingerprint the record gives it, and its daily returns lead
  to the same mix and the same p-value.

A verdict from before [the change of 21 November 2026](standard.md#what-changed-on-21-november-2026) is
checked by the rules it was judged under.

### The live trials

- A trial was written down before its first price, starts at the strategy's next close and runs for
  exactly 50 days.
- It trades one of the settings the strategy was registered with.
- When the opening identifies the test that chose its settings, that test came first and
  used the same strategy and market. The reader checks the line, the settings and each
  [fingerprint in the opening](panels.md#check-the-earlier-choice).
- A strategy has one trial at a time. The next can start only after the last one's result is written.
- A trial closes only after its end, and it's compared with the strategy's latest verdict.
- The strategy was thrown out exactly when the rules say so: when it fell past the line drawn from its
  whole test at 8.5 bps.
- A trial without a score waited 14 days for its missing data. Its line names what was
  missing and gives no result.

### The portfolio's changes

- A new portfolio is a registered strategy, and not the one already in use.
- It names the one it replaces correctly. The first one replaces nothing.
- An earlier portfolio can come back later.

These lines are checked as history. Whether the choice was a good one is a question for the verdicts.

## What a copy proves

| What you can be sure of | From the record alone | With the full verdicts |
| --- | :---: | :---: |
| No line was changed, dropped or slipped in without rebuilding the chain | Yes | Yes |
| Every verdict was held to the right bar | Yes | Yes |
| Every mix and p-value follows from the daily returns | No | Yes |
| The chain wasn't rebuilt or cut short since you last looked | If you kept the head | If you kept the head |

A copy can't tell you who published it, that every try was written down, or that the daily returns came from
real prices. A [single-trial timeline](panels.md) can supply both original lines after scoring. The
opening shows which settings were fixed before the first close. The closing line records the score.
For a closed trial, you can [check its prices and funding](panels.md) against the fingerprints
in the closing line. Repeating the strategy's trades takes its definition and settings too.

## Sealed attempts

The reader can count outside attempts in a supplied record. There is no submission service yet.

A `submission` line combines registration and counting. It records one try before testing starts,
even if the test never returns. Beside the four chain fields, each line has these fields.

| Field | Meaning |
| --- | --- |
| `store` | `public` for a procedure or `public-book` for a portfolio |
| `submitter` | A public alias of 32 lowercase hexadecimal characters |
| `commitment` | The fingerprint of the salt and body, 64 lowercase hexadecimal characters |
| `archived` | Always `true` on new receipts. Earlier lines omit this field |
| `bound` | `true` when the writer checked the wallet signature. Requires `archived`. Earlier lines omit it |

Use whole UTC seconds for `written_utc`, ending in `Z` or `+00:00`. Keep the wallet, salt, strategy
and settings off this line. A second copy of the same commitment fails even on the other track.
The two counts stay separate from each other and from the desk's trials. The archive marker
means the writer must keep a private copy for later verification. A reader of the line alone
cannot check that copy. A wallet check covers the account, track and commitment. The same
wallet keeps its alias on both tracks. The line reports that check without disclosing the
wallet or the signature.

`record.check` returns totals in `neff`. When a record contains sealed attempts, it also returns
`submissions` with counts by track and alias. The lines cannot prove who owns an alias or when
an entry arrived. A sealed entry can hide a duplicate. Once both entries appear in the supplied
record, the reader refuses two commitments that reveal the same JSON body, even across aliases
and tracks. A later trial can use the same receipt again.

An outside trial needs a receipt with `bound` set to `true`. Every line repeats the
receipt's `store` and `commitment`. Each alias can have five open trials across both
tracks. Trial records for that alias must follow time order.

| Line | What the reader checks |
| --- | --- |
| `submission-open` | `start_utc` and `end_utc` are whole hours like `2026-11-05T00:00Z`, 50 days apart. The start follows the line and cannot overlap an earlier trial of the same entry. |
| `submission-close` | `opening` names the opening line by number. The trial has ended. The `salt` in lowercase hex and the JSON object `body` match the commitment. The line includes `report_sha256` and, for portfolios only, `posts_sha256`. |
| `submission-unscored` | `opening` names a trial that ended at least 14 days earlier. The entry stays sealed. |

The reveal also lets the reader check that the trial started at the next bar close
for the interval in the entry. The report and post fingerprints are 64 lowercase
hexadecimal characters. Checking
these fields alone tells you nothing about the contents of a report or the timing
of individual posts. The trial lines leave the original count of attempts unchanged.

### Check one completed outside trial

Outside entries are not yet open. Once a trial has a score, save its timeline using
the number on the `submission-open` line. Replace 42 with that number.

```sh
curl -fsS 'https://app.archon.quest/api/desk/timeline?trial=42' -o timeline
archon-judge receipt timeline
```

The second command runs offline. It needs all three original lines and their summaries on
one page. It checks each fingerprint, the dates and the revealed entry against the receipt.
It refuses a closing time later than your computer’s current UTC time. An open trial or one
without a score has no reveal to check.

The JSON result gives the opening number, track, alias, dates, commitment and fingerprints
of the report and any post log. `adjacent_links` counts consecutive pairs checked directly.
Other lines can fall between these three. If you have a separate copy of the record, run

```sh
archon-judge receipt timeline --record record.jsonl
```

The reader checks every link, the three original lines and the head in the timeline.
Each line number must be an integer. A newer copy works if it still contains that head
at or after the close. `through_line` gives its position. `track_attempts` counts
the receipts on this track through that line. `alias_attempts` counts the ones with
this alias on the same track. Later entries leave both numbers unchanged.

Use an independently kept copy. Two files rewritten together could still agree. Run
`verify` separately to check the decisions.

#### Replay a completed book

For a completed `public-book` trial with named markets, download the post log and
the report using the same opening line number as the timeline. Replace `42` in both
URLs. The files appear together after the close is published. Keep the bytes as
supplied. Even changing a space changes the fingerprint.

```sh
curl -fsS https://app.archon.quest/api/desk/books/42/posts -o posts
curl -fsS https://app.archon.quest/api/desk/books/42/report -o report
```

You can omit `--record` to check just the three lines and the replay.

```sh
archon-judge receipt timeline --record record.jsonl --posts posts --report report
```

Both files are UTF-8 JSON objects. Use the [book format](book.md#bring-your-own-closes)
for weights, prices, funding and settlements.

| File | Required fields |
| --- | --- |
| Post log | `opening` is the opening line number. `commitment` identifies the receipt. `markets` gives the column order for `posts` and prices. Each entry in `posts` gives `ms` and `target`. |
| Report | `posts_sha256` is the fingerprint of the complete post log. `bars` contains every close from start through end. `curves` is the pair of cost curves returned by `book`. |

A post can arrive from the time the opening line was written up to, but excluding,
the end. It can first trade at a later close. Missing posts leave the last target
in place. The reader takes the interval from the reveal. When the entry names
its markets, the reader checks their order and requires a `tradable` flag for
each market at every close, including the first and last. Earlier entries
without market names can omit the flags. A market with a venue prefix such as `xyz:` pays
the [extra fee](standard.md#costs). The last close must value all open positions.

`verified_closes` and `verified_posts` count the inputs that reproduced both curves.
The files alone cannot establish who signed, when a post arrived or where the market
data came from. These remain under `unverified`. A matching replay awards no score.

### Compare a saved reply

If you kept a reply when you posted a target, you can check the log through
that post after the trial has closed. Supply one reply as a JSON object with
`ms` and `posts_sha256`.

```sh
archon-judge receipt timeline --posts posts --report report --post-reply reply
```

The reader finds the post at that exact millisecond and checks the fingerprint
of the log through it, including the opening number, commitment and market
order. It uses [the record's JSON format](#exact-rules) without a final newline.
`matched_posts` counts the posts covered by the reply. Later posts still enter
the replay. A match cannot tell you who sent the reply, when you received it
or whether the writer's clock was accurate.

### Check the market data

For a completed book that names its markets, supply a separate closed trial's
timeline and Rule 5 ZIP. Use an archive with both original record lines,
confirmed funding coverage and fixed charges. It must cover every market
and every close of the book at the same interval. The archive can include
more dates and markets, in a different column order.

```sh
archon-judge receipt timeline --posts posts --report report --panel market-timeline panel.zip
```

The reader compares closing prices, trading flags, funding over each move,
payouts and fees, even for a market the book never held. A match adds
`market_window`, the opening line number of the archive's trial. You can
combine this check with `--record` and `--hold`. The reader checks adjacent
market lines and all visible links between the two timelines when they name the
same record head. If the market head appears in the supplied record, the reader
also checks both market lines against that copy. Agreement between the files
doesn't establish where the readings came from, so `market_data` stays
under `unverified`.

### Check individual funding payments

Install the replay extra and supply the Hyperliquid funding rates you collected
for every market the book names, even a market the book never held.

```sh
python -m pip install '.[replay]'
archon-judge receipt timeline --posts posts --report report --funding payments
```

Use a JSON object with one key per market. Each value is an ordered list of
pairs like `[1735693200017, 0.00001]`, with the UTC time in milliseconds and
the rate as a fraction. Include zero rates. The reader rounds each time to
the nearest hour. Each payment counts after the previous close through the
next close, including that next close.

For a forced payout, add [`--panel`](#check-the-market-data) to supply the
exact time, including a payout that left the market in cash at the opening.
Funding runs through the payout and resumes after the first tradable close.
A missing trade alone never suspends funding.

`funding_intervals` counts the moves checked across all named markets.
The reader checks the payment schedule and each move's total. Two sets of
rates can give the same total within a move. The files cannot prove which
rates the venue published or when someone received them.

### Compare a book with holding

For a completed book that names its markets, install the replay extra from
this repository and add `--hold` to the same command.

```sh
python -m pip install '.[replay]'
archon-judge receipt timeline --record record.jsonl --posts posts --report report --hold
```

The comparison splits one unit equally among the markets that could trade
at the opening close. It buys once, pays fees and funding, and keeps any
settlement proceeds in cash. If none could trade, it holds cash throughout.
An unsettled holding needs a tradable price at the final close.

`levels` gives each portfolio's return and maximum drawdown in percent at
both costs. At the usual cost, `daily_book` gives the book's log return
between consecutive UTC midnights. `daily_excess` subtracts the hold's
log return for the same day. Each key gives the ending midnight in Unix
milliseconds. A trial that starts at 04:00 UTC has one fewer complete day
than a trial of the same length starting at midnight.

## Checking a revealed commitment

A commitment lets someone fix an idea today and show it later. They publish a fingerprint of the idea
mixed with a secret, the *salt*. When they reveal both, anyone can check that nothing changed in
between:

```sh
archon-judge verify-reveal DIGEST --salt-file SALT BODY
```

`DIGEST` is the published fingerprint, 64 hexadecimal characters. `SALT` is a file with the secret's raw
bytes. `BODY` is a file with the idea as a JSON object. The same check in Python:

```python
from archon_judge import record

salt = b"example salt"
body = b'{"a":1,"b":2}'
digest = record.sha256(salt + body)

shown = b'{ "b": 2, "a": 1 }'
record.verify_reveal(digest, salt, shown)
```

It returns quietly when everything matches and raises `RecordError` when it doesn't. The spaces and the
order of the fields don't matter, as the example shows. A match proves the content. Who committed it,
and when, has to come from wherever the fingerprint was published.

## Exact rules

Everything a second implementation needs. The code is
[`record.py`](../src/archon_judge/record.py), and [its tests](../tests/test_record.py) show each
rule being broken.

<details>
<summary>How a line is written and hashed</summary>

- The file is UTF-8, one JSON object per line, and every line ends with `\n`.
- Keys are sorted, separators are `,` and `:` with no spaces, and other alphabets are written as ASCII
  escapes.
- `prev_sha256` is the SHA-256 of the previous line's exact bytes, without its line break. Reformatting a
  line changes its hash.
- Two equal keys in one object are refused, in the record and in a full verdict.

</details>

<details>
<summary>Counts</summary>

- `prior_groups` is an object of whole numbers, zero or more. An empty object is fine. Booleans,
  fractions and negative numbers are refused.
- `hyperliquid`, `hyperliquid-all` and `hyperliquid-spot` share the sum of their prior counts and every
  `spend` on any of them. Any other store has its own count.
- One strategy counted on two Hyperliquid stores adds two, even if only one of them reaches a verdict.

</details>

<details>
<summary>A strategy's fingerprint</summary>

- It's the SHA-256 of the strategy's definition, written the same way as a line.
- Optional fields that are empty are left out before hashing: `markets`, `gates` and the ones in
  `windows.EXTRAS`. A field counts as empty only with the right type, such as `[]` for a list.
- Inside a combined strategy, `markets` and `gates` are always written for each part, even when empty.
- Every other value, unknown fields included, is hashed as it stands. `1` and `1.0` give different
  fingerprints.
- A `register` or `verdict` line may leave the definition out. Then the checks that need it are skipped,
  except for a `window-unscored` line, which can't be checked without it.

</details>

<details>
<summary>Verdicts</summary>

- `standard_version` 2 is checked against the mix and the luck test
  [on the rules page](standard.md#more-than-luck). Version 1, the default when the field is missing, is
  checked against holding the markets and the probabilistic Sharpe ratio.
- The bar has to match to one part in 10<sup>12</sup>.
- A p-value worked out again from daily returns has to match to one part in 10<sup>9</sup>, or to within
  10<sup>-12</sup>. The mix has to match to one part in 10<sup>9</sup>, or to within 10<sup>-9</sup>.
- Apart from the daily returns, a full verdict has to equal the verdict inside its line.
- When a verdict names its strategy, its store or its R1 result, they have to equal the line's.

</details>

<details>
<summary>Live trials</summary>

**Opening**

- `start_ms` and `end_ms` are whole milliseconds, exactly 50 days apart, and `written_utc` is
  before the start.
- `replay_version` is the whole number 1, 2 or 5. When the strategy definition is present,
  replay 5 must match its `replay` field. The earlier two versions apply to definitions
  that leave it out or set it to zero. A missing `replay_version` requires `standard_version` 1 and means 1.
- If the registration includes the definition, the setting has to be one of its listed settings, with one
  for each part of a combined strategy. The start has to be the next close of the strategy's price bars.
- A setting matches by value, so `1` and `1.0` are the same here and `true` is neither.

**Closing**

- The close and any withdrawal name the same strategy as the opening. The withdrawal is written first.
- The return and worst fall are finite numbers. So are the holding figures, the fee and the hosted return,
  when they're given. A hosted return of `null` means there wasn't one.
- Counts of price bars and markets, when given, are whole numbers from 1.
- The verdict it's compared with has to supply a worst fall at 8.5 bps.
- `line_pct` is the fall that withdraws the strategy, worked out from that worst fall, or `null` without a verdict.
  Closes from before 25 December 2026 don't have it, and there the worst fall itself was the line. Once one close has it,
  every later one does.

**Closing without a score**

- The line is written 14 days or more after the end, and the trial has no withdrawal.
- It holds the four common fields, `procedure_hash`, `window` and `stalled_inputs`, and nothing else.
- `stalled_inputs` names at least one input. Each comes with the last time it was seen, in whole
  milliseconds, before the trial's end.

These checks cover the setting, the dates and the decision. They don't trade the strategy again.

</details>

<details>
<summary>Dates and times</summary>

- A time carries its offset: `Z`, or a number such as `+00:00`.
- Only the seconds can have a fraction, and it's compared without rounding.
- When a trial gives a date as well as milliseconds, both have to be the same instant. The same instant in
  another time zone is fine.

</details>

<details>
<summary>Revealed commitments</summary>

- The digest is the SHA-256 of the salt's bytes followed directly by the body's bytes.
- The salt can't be empty, and every byte counts, a trailing line break included.
- The body is UTF-8 JSON and has to be an object. Before hashing it's rewritten the way a line is: sorted
  keys, no spaces, ASCII escapes, no line break at the end.
- The order of a list matters. So do empty fields, and the difference between `1` and `1.0`.
- Two equal keys, infinities and `NaN` are refused.
- Decimal numbers are read as 64-bit floats and written the way Python writes them, so `1e-400` becomes
  `0.0`. Another implementation has to do the same.

</details>

Next: [recompute a verdict by hand](walkthrough.md), using the sample record.
