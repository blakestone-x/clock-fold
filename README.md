# Clock Fold

Review a CSV of local timestamps before converting it to UTC. See both
candidates for the repeated hour, flag times skipped by a clock change, and
export only resolved rows. Runs locally with Python 3.10+ and IANA time-zone
data available to Python's standard `zoneinfo`. No network or browser
extensions; any browser can open the resulting plain HTML report.

## Try it

Use new output filenames. Exit 1 is expected here: the sample intentionally
includes an unresolved repeated time and a nonexistent time.

```sh
python3 clock_fold.py examples/chicago.csv --timezone America/Chicago \
  --trust-input-order --html example-report.html --resolved-csv example-resolved.csv
```

Open `example-report.html` in a browser. In the demo, the two rows in
`bench-a` that move **backwards on the wall clock** can only be 06:55Z followed
by 07:05Z. The isolated 01:20 in `bench-b` can still be 06:20Z or 07:20Z.
The March 02:15 is in a skipped interval and has no UTC candidate. Run with
different output filenames and omit `--trust-input-order` to see what is
known without any assumption about order.

## See why a candidate was ruled out

```sh
python3 clock_fold.py examples/chicago.csv --timezone America/Chicago \
  --trust-input-order --explain-order --html order-evidence.html
```

In the report, open **Why one candidate was ruled out** next to a crossed-out
candidate. For data row 1, the later candidate (07:55Z) is after the latest
possible time for the next row in the same stream (row 3 at 07:05Z). The
interleaved row 2 is a different stream and supplies no evidence.

The cited time is a bound for the adjacent same-stream row. It can depend
on constraints from farther away in the preceding or following sequence,
so don't read it as an observation of the neighbor's clock. Explanations
appear only where trusted input order leaves one UTC candidate. This does
not change the CSV, the statuses, or the exit code.

## Compare elapsed time across a clock change

Add `--elapsed START_ROW END_ROW` alongside `--trust-input-order`. The two
row numbers are 1-based data rows, not physical line numbers, in increasing
order and from the same stream. This adds a section to the HTML report;
it does not choose either fold or change the resolved CSV or exit status.

For example, two Chicago wall times of 01:10 and 01:20 on the fall-back
date can be 600 or 4,200 seconds apart in trusted order. The report checks
whether each pair of instants can occur together in a consistent sequence;
it does not subtract all endpoint candidates independently. A contradictory
or incomplete stream reports the duration as unavailable.

## Use your own file

- UTF-8 CSV (optional BOM) with exactly two column names: `stream` and `wall`.
  They may be in either order. Example: `sensor-a,2026-11-01 01:55:00`.
  Stream IDs are case-sensitive, trimmed, printable and up to 80 characters.
  Wall time uses `YYYY-MM-DD HH:MM:SS` (or `T` in place of the space), with no
  offset, and is limited to 80 printable characters. Max 2 MiB and 10,000 rows.
- Supply one IANA zone for the whole file, not an abbreviation like CST.
  Python uses its configured time-zone database, typically the OS database. Rules can vary across database versions.
  Install IANA tzdata for your Python installation if this is unavailable.
- Use `--trust-input-order` only if each stream's rows are already in real
  acquisition order. The program does not sort them; it allows equal UTC
  instants. It excludes candidates that occur on no complete nondecreasing
  path and labels a formerly ambiguous time **order-resolved** only when
  exactly one candidate remains. A contradictory stream cannot establish
  an ordered sequence. If a stream contains an invalid or nonexistent time,
  no order-based inference is attempted for that stream.
- The optional CSV is a sidecar keyed by 1-based **data row** (header excluded).
  It contains only a row number, UTC instant and basis. It excludes all rows
  from contradictory streams. Time-zone-unique rows in an incomplete stream
  can still be exported because they did not use order. Keep the unchanged
  original input alongside the report, which records its SHA-256.
- No file is updated in place. If an I/O error occurs after one output was
  written, it can remain; use new filenames to rerun. The HTML exposes the
  source wall times and stream names; keep it as private as the input.

| Exit | Meaning |
| --- | --- |
| 0 | Reports written and every row resolved with no order contradiction |
| 1 | Reports written; there are unresolved rows or contradictions |
| 2 | Input/usage/I/O error; inspect stderr |

Clock Fold does not detect wrong zone assumptions, misordered input, incorrect
source clocks, or timestamps that were already altered. It does not repair
source rows, authorize relying on time order, or establish provenance.

Run the tests with `python3 -m unittest -v`.

[MIT](LICENSE)
