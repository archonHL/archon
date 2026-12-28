# Check the prices of a closed trial

[Archon](../README.md) · [All pages](README.md) · [Replay a portfolio](book.md)

A trial records two fingerprints when it closes. One covers prices and funding. The other covers the extra
market data the strategy used, including trading charges. Keep the trial's timeline so you can check both
fingerprints again later.

## Try the first closed trial

For trial W3, the number in both addresses is 3. Use the number from the opening line of a trial.

```sh
curl -fsS 'https://app.archon.quest/api/desk/timeline?trial=3' -o timeline
curl -fsS 'https://app.archon.quest/api/desk/panels/3' -o prices.zip
uvx --from . archon-judge panel timeline prices.zip
```

Run the last command from a copy of this repository. It checks the opening, the close and the two
fingerprints, then prints the dates, bar width, market names and number of intervals. It reads the ZIP
directly. It never connects to the desk or to an account.

The archive is available for closed trials that used market data alone under the first two replay rules.
An open trial, a trial that ended without a score or a missing archive gives HTTP 404.

## Check the two record lines

For a trial scored from market data alone, the single-trial timeline can also include the original opening
and closing lines. Each `line` is the exact JSON text before the newline. Its UTF-8 bytes must have the
SHA-256 shown in that entry. The command checks both fingerprints and checks that the displayed dates
and score agree with the lines. It refuses an incomplete pair.

`record_lines` is 2 when both checks pass. It is 0 for an older timeline or a trial whose lines are
withheld, including comparisons with hosted accounts. The market checks still run in either case.

A match tells you the files agree with the timeline you saved. The two lines can be far apart.
[Checking the chain](record.md) takes a copy of the record.

## Check which strategy ran

A closed trial can include a `procedure` beside the two lines. It contains all the settings registered
before the trial. The opening line names the settings chosen for that trial, including each part of a
portfolio. Both original lines keep their fingerprints.

The command checks the definition against the hash in the opening. It checks that the chosen settings
belong to the definition, that the replay rules agree and that the 50 days start at the next close.
The market and bar interval must match the archive. A mismatch or a missing line stops the check.

`procedure_verified` is true when these checks pass. It is false when the definition is absent.
This checks the inputs. The command below calculates returns for weights you supply.

## Use your own weights

Save this as `weights` to put half the portfolio in Bitcoin from the first close. A time of 1 means
one millisecond after the start of 1970, before the trial began.

```json
{"markets":["BTC"],"posts":[{"ms":1,"target":[0.5]}]}
```

```sh
uvx --from . archon-judge panel timeline prices.zip --book weights
```

The `book` field holds the two [portfolio curves](book.md). Use only `markets` and `posts`. Every chosen market
needs a price at every close of the trial. The command takes the dates, prices, charges and funding from the
checked files. A trade can use a post only after its timestamp. The book command supports fixed charges.

## Read the bytes yourself

The ZIP contains two files. Compare the SHA-256 of each uncompressed file with the field of the same name
followed by `_sha256` in the close's `paper`.

- `panel` starts with a JSON array of venue, bar width and ordered market names. The bytes after
  that array hold signed 64-bit UTC milliseconds, then a matrix of closing prices and a matrix
  of funding rates. Both matrices use 64-bit floating point numbers in row order with one column per market.
  All three arrays use little-endian bytes and have the same number of rows. The funding at a row applies
  from that close to the next. A missing price outside a market's lifetime is NaN.
- `inputs` starts with `archon-panel-inputs-v1` and a zero byte. For each field, read a JSON header through
  the next zero byte, then exactly the number of bytes in the last header entry. The first entries give
  the name and format. A numeric field uses `f8le` and includes its shape before its size. A `json` field
  gives its size directly after the format.

The full market history can extend on either side of the trial. The book uses the recorded first and last
closes and every row between them. Those dates are inclusive, so a trial of 300 intervals uses 301 closes.
