"""Audit naive wall timestamps and create an offline HTML review."""

import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
import io
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 10000
WALL = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}")


@dataclass
class Row:
    index: int
    stream: str
    wall: str
    choices: tuple[datetime, ...]
    status: str
    viable: tuple[datetime, ...] = ()
    resolved: datetime | None = None


@dataclass(frozen=True)
class OrderExclusion:
    rejected: datetime
    neighbor: int
    bound: datetime
    previous: bool


def read_input(path, zone):
    if not path.is_file():
        raise ValueError("input must be a regular file")
    with path.open("rb") as source:
        raw = source.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("input exceeds 2 MiB")
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    header = next(reader, [])
    if len(header) != 2 or set(header) != {"stream", "wall"}:
        raise ValueError("expected exactly two column headers: stream,wall")
    rows = []
    for index, fields in enumerate(reader, start=1):
        if index > MAX_ROWS:
            raise ValueError("input exceeds 10,000 data rows")
        if len(fields) != 2:
            raise ValueError(f"row {index}: expected exactly two fields")
        stream, wall = (fields[header.index(key)] for key in ("stream", "wall"))
        if not (0 < len(stream) <= 80 and stream == stream.strip() and stream.isprintable()):
            raise ValueError(f"row {index}: stream must be 1–80 printable trimmed characters")
        if len(wall) > 80 or (wall and not wall.isprintable()):
            raise ValueError(f"row {index}: wall must contain at most 80 printable characters")
        try:
            if WALL.fullmatch(wall) is None:
                raise ValueError()
            naive = datetime.fromisoformat(wall)
            choices = set()
            for fold in (0, 1):
                utc = naive.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
                if utc.astimezone(zone).replace(tzinfo=None) == naive:
                    choices.add(utc)
        except (ValueError, OverflowError):
            rows.append(Row(index, stream, wall, (), "invalid"))
            continue
        found = tuple(sorted(choices))
        status = ("nonexistent", "unique", "ambiguous")[len(found)]
        rows.append(Row(index, stream, wall, found, status, found,
                        found[0] if len(found) == 1 else None))
    if not rows:
        raise ValueError("input has no data rows")
    return rows, sha256(raw).hexdigest()


def forward(rows):
    """Candidates that can end a valid prefix (or reversed suffix)."""
    possible = []
    for row in rows:
        previous = possible[-1] if possible else None
        possible.append({t for t in row.choices
                         if previous is None or any(p <= t for p in previous)})
    return possible


def reverse_reachability(rows):
    possible = []
    for row in reversed(rows):
        following = possible[-1] if possible else None
        possible.append({t for t in row.choices
                         if following is None or any(t <= p for p in following)})
    return reversed(possible)


def solve(rows, trust_order, *, exclusions=None):
    groups = defaultdict(list)
    for row in rows:
        groups[row.stream].append(row)
    states = {}
    for stream, group in groups.items():
        if not trust_order:
            states[stream] = "order not used"
        elif any(not row.choices for row in group):
            states[stream] = "incomplete: invalid or nonexistent time; order not used"
        else:
            prefixes = forward(group)
            if not prefixes[-1]:
                states[stream] = "contradiction: no nondecreasing UTC sequence"
                for row in group:
                    row.viable = ()
                continue
            states[stream] = "input order used"
            suffixes = tuple(reverse_reachability(group))
            for i, (row, prefix, suffix) in enumerate(zip(group, prefixes, suffixes)):
                row.viable = tuple(sorted(prefix & suffix))
                if row.status == "ambiguous" and len(row.viable) == 1:
                    row.resolved = row.viable[0]
                    row.status = "order-resolved"
                    if exclusions is not None:
                        rejected, = set(row.choices) - {row.resolved}
                        # In a complete stream with a valid path, an excluded
                        # fold violates either the prefix minimum or the suffix
                        # maximum; together they are sufficient for viability.
                        if rejected not in prefix:
                            exclusions[row.index] = OrderExclusion(
                                rejected, group[i - 1].index, min(prefixes[i - 1]), True)
                        else:
                            exclusions[row.index] = OrderExclusion(
                                rejected, group[i + 1].index, max(suffixes[i + 1]), False)
    return states


def utc_text(value):
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def exportable(row, states):
    return row.resolved is not None and not states[row.stream].startswith("contradiction:")


def elapsed_options(section):
    """Keep endpoint pairs that can occur together on one full ordered path."""
    seconds = set()
    for start in section[0].viable:
        reachable = (start,)
        for row in section[1:]:
            reachable = tuple(t for t in row.viable if any(p <= t for p in reachable))
        for end in reachable:
            delta = end - start
            seconds.add(delta.days * 86400 + delta.seconds)
    return tuple(sorted(seconds))


def elapsed_html(rows, states, pair):
    if pair is None:
        return ""
    first, last = pair
    if not 1 <= first < last <= len(rows):
        raise ValueError("--elapsed requires two increasing in-range data row numbers")
    stream = rows[first - 1].stream
    if rows[last - 1].stream != stream:
        raise ValueError("--elapsed requires rows from the same stream")
    if states[stream] == "input order used":
        section = [row for row in rows[first - 1:last] if row.stream == stream]
        values = elapsed_options(section)
        detail = ", ".join(f"{value:,} s" for value in values)
    else:
        detail = "Unavailable: " + states[stream]
    return (f'<section aria-labelledby="elapsed-title"><h2 id="elapsed-title">Elapsed time</h2>'
            f"<p>Data rows {first} to {last} in <strong>{escape(stream)}</strong>: "
            f"<strong>{detail}</strong></p>"
            "<p>Listed values are the possible durations under the trusted per-stream input "
            "order, not an inferred clock setting or a choice of fold.</p></section>")


def order_explanation(exclusion):
    direction, bound, neighbor = (("earlier", "earliest", "previous") if exclusion.previous
                                  else ("later", "latest", "next"))
    return ('<details class="order-evidence" style="white-space:normal;min-width:13rem;max-width:24rem">'
            '<summary>Why one candidate was ruled out</summary>'
            f"<p><code>{utc_text(exclusion.rejected)}</code> is {direction} than "
            f"the {bound} possible time for {neighbor} row {exclusion.neighbor} "
            f"(<code>{utc_text(exclusion.bound)}</code>) in this stream.</p></details>")


def report_html(rows, states, zone, digest, trust_order, *, elapsed="", exclusions=None):
    counts = Counter(row.status for row in rows)
    badges = "".join(f"<li><b>{n}</b> {label}</li>" for label, n in sorted(counts.items()))
    state_items = "".join(f"<li><b>{escape(stream)}</b>: {message}</li>" for stream, message in states.items())
    order_note = ""
    if exclusions:
        order_note = ("<p><strong>Order evidence:</strong> See the explanation under each ruled-out fold. "
                      "Each bound uses the preceding or following rows in the same stream, "
                      "not just the neighboring wall time.</p>")
    elif exclusions is not None:
        order_note = "<p><strong>Order evidence:</strong> No fold was uniquely resolved by order.</p>"
    evidence_by_row = exclusions or {}
    lines = []
    for row in rows:
        choices = "<br>".join(
            f"<s>{utc_text(option)}</s>" if states[row.stream] == "input order used" and option not in row.viable
            else utc_text(option) for option in row.choices) or "—"
        resolved = utc_text(row.resolved) if exportable(row, states) else "—"
        evidence = order_explanation(evidence_by_row[row.index]) if row.index in evidence_by_row else ""
        lines.append(f'<tr data-status="{row.status}"><td>{row.index}</td>'
                     f'<td>{escape(row.stream)}</td><td><code>{escape(row.wall) or "—"}</code></td>'
                     f'<td><span class="status">{row.status}</span></td><td><code>{choices}</code>{evidence}</td>'
                     f'<td><code>{resolved}</code></td></tr>')
    ordering = ("Used exactly as supplied within each stream. Equal UTC instants are allowed."
                if trust_order else "Not assumed. Repeated wall times stay ambiguous.")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Clock Fold · Wall-clock review</title><style>
:root{{color-scheme:dark;--bg:#111820;--card:#1a2530;--ink:#f2f7fb;--muted:#b6cad7;--teal:#85e0cf;--edge:#3a4b5a}}
*{{box-sizing:border-box}}body{{margin:0;color:var(--ink);background:var(--bg);font:16px/1.5 system-ui,sans-serif}}
main{{width:min(1100px,100% - 2rem);margin:clamp(1.5rem,6vw,4rem) auto}}
.eyebrow{{color:var(--teal);text-transform:uppercase;letter-spacing:.12em;font-size:.78rem}}h1{{font-size:clamp(2.5rem,8vw,4.3rem);letter-spacing:-.065em;line-height:1;margin:.4rem 0}}
p{{color:var(--muted);margin:.65rem 0;overflow-wrap:anywhere}}strong{{color:var(--ink)}}
.badges{{padding:0;display:flex;gap:.45rem;flex-wrap:wrap;list-style:none;margin:1.4rem 0}}
.badges li,.status{{border:1px solid var(--edge);border-radius:999px;padding:.28rem .6rem;white-space:nowrap}}
.badges b{{color:var(--teal)}}details{{margin:1.15rem 0;overflow-wrap:anywhere}}summary{{cursor:pointer}}
.wrap{{border:1px solid var(--edge);border-radius:9px;overflow:auto;background:var(--card)}}
table{{width:100%;border-collapse:collapse;text-align:left}}caption{{padding:.7rem;text-align:left;color:var(--muted)}}th,td{{padding:.7rem;vertical-align:top;border-top:1px solid var(--edge)}}
td:nth-child(2){{max-width:12rem;overflow-wrap:anywhere}}td:nth-child(3),td:nth-child(5),td:nth-child(6){{white-space:nowrap}}th{{font-size:.8rem;letter-spacing:.04em;color:var(--muted)}}
.status{{font-size:.72rem}}tr[data-status="ambiguous"] .status,tr[data-status="invalid"] .status,tr[data-status="nonexistent"] .status{{color:#ffc29f}}
tr[data-status="order-resolved"] .status{{color:var(--teal)}}s{{color:var(--muted)}}
footer{{margin-top:1.7rem;font-size:.87rem}}
</style></head><body><main>
<header><div class="eyebrow">Offline timestamp review</div><h1>Clock Fold</h1>
<p>A wall-clock time near a clock change can describe two instants or none. Review the candidates before using converted values.</p></header>
<p><strong>Time zone:</strong> <code>{escape(zone)}</code> · <strong>Rows:</strong> {len(rows)}<br><strong>Input order:</strong> {ordering}</p>
<ul class="badges" aria-label="Row status counts">{badges}</ul>
<details open><summary>Stream checks</summary><ul>{state_items}</ul></details>
{elapsed}{order_note}
<div class="wrap" tabindex="0" role="region" aria-label="Timestamp review data"><table>
<caption>Candidate UTC instants. A struck-through candidate cannot occur in any valid ordered sequence.</caption>
<thead><tr><th scope="col">Row</th><th scope="col">Stream</th><th scope="col">Wall time</th><th scope="col">Basis</th><th scope="col">UTC candidates</th><th scope="col">Resolved UTC</th></tr></thead>
<tbody>{''.join(lines)}</tbody></table></div>
<footer><p><strong>Unique</strong> follows from zone rules; <strong>order-resolved</strong> relies on the supplied acquisition order. A contradictory or incomplete stream has no order-derived resolutions. Contradictory streams show their original candidates but no resolved UTC values. Invalid dates are distinct from valid wall times skipped by a clock change. Row counts are not proof of source clock accuracy.</p>
<p>Input SHA-256: <code>{digest}</code></p></footer>
</main></body></html>
"""


def report_csv(rows, states):
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(("row", "resolved_utc", "basis"))
    for row in rows:
        if exportable(row, states):
            writer.writerow((row.index, utc_text(row.resolved), row.status))
    return out.getvalue()


def write_new(path, content):
    with path.open("x", encoding="utf-8", newline="") as output:
        output.write(content)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("input", type=Path)
    parser.add_argument("--timezone", required=True, help="IANA zone, e.g. America/Chicago")
    parser.add_argument("--html", type=Path, required=True, help="new report file")
    parser.add_argument("--resolved-csv", type=Path, help="optional new file of resolved rows")
    parser.add_argument("--trust-input-order", action="store_true",
                        help="assume per-stream acquisition order is nondecreasing in UTC")
    parser.add_argument("--elapsed", nargs=2, type=int, metavar=("START_ROW", "END_ROW"),
                        help="report possible elapsed seconds between two ordered data rows")
    parser.add_argument("--explain-order", action="store_true",
                        help="show why an order-resolved row's other fold was ruled out")
    args = parser.parse_args()
    if args.elapsed is not None and not args.trust_input_order:
        parser.error("--elapsed requires --trust-input-order")
    if args.explain_order and not args.trust_input_order:
        parser.error("--explain-order requires --trust-input-order")
    try:
        try:
            zone = ZoneInfo(args.timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(
                "unavailable IANA time zone; check the name and install system IANA tzdata"
            ) from exc
        rows, digest = read_input(args.input, zone)
        exclusions = {} if args.explain_order else None
        states = solve(rows, args.trust_input_order, exclusions=exclusions)
        elapsed = elapsed_html(rows, states, args.elapsed)
        outputs = [args.html] + ([args.resolved_csv] if args.resolved_csv is not None else [])
        if len({p.resolve() for p in outputs}) != len(outputs):
            raise ValueError("choose distinct outputs")
        if any(p.exists() or p.is_symlink() for p in outputs):
            raise ValueError("an output already exists; choose a new filename")
        write_new(args.html, report_html(rows, states, zone.key, digest, args.trust_input_order,
                                         elapsed=elapsed, exclusions=exclusions))
        if args.resolved_csv is not None:
            write_new(args.resolved_csv, report_csv(rows, states))
    except (OSError, UnicodeError, ValueError, csv.Error, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    unresolved = sum(not exportable(row, states) for row in rows)
    contradictions = sum(state.startswith("contradiction:") for state in states.values())
    print(f"report written | rows={len(rows)} unresolved={unresolved} contradictory_streams={contradictions}")
    return int(bool(unresolved or contradictions))


if __name__ == "__main__":
    sys.exit(main())
