import csv
from datetime import datetime, timedelta, timezone
import hashlib
import io
from itertools import product
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from clock_fold import Row, elapsed_options, solve


ROOT = Path(__file__).resolve().parent


class CliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.input = self.dir / "input.csv"
        self.html = self.dir / "report.html"
        self.output = self.dir / "resolved.csv"

    def write(self, *rows):
        with self.input.open("w", encoding="utf-8", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(("stream", "wall"))
            writer.writerows(rows)

    def run_cli(self, code, *, ordered=False, zone="America/Chicago", elapsed=(), explain=False):
        args = [sys.executable, ROOT / "clock_fold.py", self.input,
                "--timezone", zone, "--html", self.html, "--resolved-csv", self.output]
        if ordered:
            args.append("--trust-input-order")
        if explain:
            args.append("--explain-order")
        if elapsed:
            args += ["--elapsed", *map(str, elapsed)]
        run = subprocess.run(args, text=True, capture_output=True, timeout=10)
        self.assertEqual(code, run.returncode, run.stdout + run.stderr)
        return run.stdout + run.stderr

    def output_rows(self):
        return list(csv.DictReader(io.StringIO(self.output.read_text())))

    def test_chicago_fixture_in_original_per_stream_order(self):
        self.input.write_bytes((ROOT / "examples" / "chicago.csv").read_bytes())
        digest = hashlib.sha256(self.input.read_bytes()).hexdigest()
        self.assertIn("unresolved=2", self.run_cli(1, ordered=True))
        report = self.html.read_text()
        self.assertIn("<s>2026-11-01T07:55:00Z</s>", report)
        self.assertIn("<s>2026-11-01T06:05:00Z</s>", report)
        self.assertIn("2026-11-01T06:20:00Z<br>2026-11-01T07:20:00Z", report)
        self.assertIn('<tr data-status="nonexistent">', report)
        self.assertIn(digest, report)
        self.assertEqual(digest, hashlib.sha256(self.input.read_bytes()).hexdigest())
        self.assertEqual([(r["row"], r["resolved_utc"], r["basis"]) for r in self.output_rows()], [
            ("1", "2026-11-01T06:55:00Z", "order-resolved"),
            ("3", "2026-11-01T07:05:00Z", "order-resolved"),
            ("4", "2026-11-01T08:10:00Z", "unique"),
        ])

    def test_order_explanation_cites_adjacent_rows_from_same_stream(self):
        self.input.write_bytes((ROOT / "examples" / "chicago.csv").read_bytes())
        usual = self.run_cli(1, ordered=True, elapsed=(1, 3))
        original_csv = self.output.read_bytes()
        self.assertNotIn('class="order-evidence"', self.html.read_text())
        self.html.unlink()
        self.output.unlink()
        self.assertEqual(usual, self.run_cli(1, ordered=True, elapsed=(1, 3), explain=True))
        report = self.html.read_text()
        self.assertEqual(original_csv, self.output.read_bytes())
        self.assertEqual(report.count('class="order-evidence"'), 2)
        self.assertIn("<code>2026-11-01T07:55:00Z</code> is later than "
                      "the latest possible time for next row 3 (<code>2026-11-01T07:05:00Z</code>)", report)
        self.assertIn("<code>2026-11-01T06:05:00Z</code> is earlier than "
                      "the earliest possible time for previous row 1 (<code>2026-11-01T06:55:00Z</code>)", report)
        self.assertIn("<strong>600 s</strong>", report)

    def test_previous_bound_can_depend_on_farther_rows(self):
        self.write(*[("a", "2026-11-01 01:" + m + ":00") for m in ("55", "05", "10", "20")])
        self.run_cli(0, ordered=True, explain=True)
        self.assertIn("<code>2026-11-01T06:20:00Z</code> is earlier than "
                      "the earliest possible time for previous row 3 (<code>2026-11-01T07:10:00Z</code>)",
                      self.html.read_text())

    def test_order_explanation_never_certifies_an_unsolved_stream(self):
        self.write(("incomplete", "2026-11-01 01:55:00"), ("incomplete", "2026-11-01 01:05:00"),
                   ("incomplete", "2026-03-08 02:15:00"),
                   ("contradiction", "2026-11-01 02:10:00"), ("contradiction", "2026-11-01 01:05:00"),
                   ("ambiguous", "2026-11-01 01:20:00"))
        self.assertIn("--explain-order requires --trust-input-order", self.run_cli(2, explain=True))
        self.assertFalse(self.html.exists())
        self.assertFalse(self.output.exists())
        self.run_cli(1, ordered=True, explain=True)
        report = self.html.read_text()
        self.assertNotIn('class="order-evidence"', report)
        self.assertNotIn('<tr data-status="order-resolved">', report)
        self.assertEqual([], self.output_rows())

    def test_elapsed_reports_joint_options_without_exporting_ambiguous_rows(self):
        self.write(("a<&", "2026-11-01 01:10:00"), ("different", "2026-11-01 00:00:00"),
                   ("a<&", "2026-11-01 01:20:00"))
        original = self.input.read_bytes()
        self.run_cli(1, ordered=True, elapsed=(1, 3))
        report = self.html.read_text()
        self.assertIn("a&lt;&amp;</strong>: <strong>600 s, 4,200 s</strong>", report)
        self.assertNotIn("-3,000 s", report)
        self.assertEqual(["2"], [r["row"] for r in self.output_rows()])
        self.assertEqual(original, self.input.read_bytes())

    def test_elapsed_can_be_unique_across_a_backward_wall_clock_jump(self):
        self.write(("a", "2026-11-01 01:55:00"), ("a", "2026-11-01 01:05:00"))
        self.run_cli(0, ordered=True, elapsed=(1, 2))
        self.assertIn("<strong>600 s</strong>", self.html.read_text())

    def test_elapsed_never_invents_a_duration_for_an_unsolved_stream(self):
        for wall, reason in (("2026-11-01 00:10:00", "contradiction:"),
                             ("2026-11-01 25:30:00", "incomplete:")):
            with self.subTest(wall=wall):
                self.write(("a", "2026-11-01 01:55:00"), ("a", wall),
                           ("a", "2026-11-01 02:10:00"))
                self.run_cli(1, ordered=True, elapsed=(1, 3))
                self.assertIn("Unavailable: " + reason, self.html.read_text())
                self.html.unlink()
                self.output.unlink()

    def test_elapsed_rejects_bad_scope_before_writing(self):
        self.write(("a", "2026-11-01 01:10:00"), ("b", "2026-11-01 01:20:00"))
        self.assertIn("requires --trust-input-order", self.run_cli(2, elapsed=(1, 2)))
        self.assertIn("same stream", self.run_cli(2, ordered=True, elapsed=(1, 2)))
        for bad in ((2, 1), (1, 1), (0, 1), (1, 3)):
            self.assertIn("in-range data row numbers", self.run_cli(2, ordered=True, elapsed=bad))
        self.assertFalse(self.html.exists())
        self.assertFalse(self.output.exists())

    def test_order_is_optional(self):
        self.write(("a", "2026-11-01 01:55:00"), ("a", "2026-11-01 01:05:00"))
        self.assertIn("unresolved=2", self.run_cli(1))
        self.assertEqual([], self.output_rows())
        self.assertNotIn("<s>", self.html.read_text())

    def test_invalid_does_not_lead_to_order_inference(self):
        self.write(("a", "2026-11-01 01:55:00"), ("a", "2026-11-01 01:05:00"),
                   ("a", "2026-02-31 11:15:00"), ("a", "2026-11-01 02:10:00"))
        self.assertIn("unresolved=3", self.run_cli(1, ordered=True))
        report = self.html.read_text()
        self.assertIn('<tr data-status="invalid">', report)
        self.assertNotIn('<tr data-status="nonexistent">', report)
        self.assertIn("incomplete: ", report)
        self.assertEqual([("4", "unique")], [(r["row"], r["basis"]) for r in self.output_rows()])

    def test_contradictory_stream_is_not_exported(self):
        self.write(("a", "2026-11-01 02:15:00"), ("a", "2026-11-01 01:55:00"),
                   ("a", "2026-11-01 01:05:00"), ("b", "2026-11-01 03:15:00"))
        self.assertIn("contradictory_streams=1", self.run_cli(1, ordered=True))
        self.assertIn("contradiction:", self.html.read_text())
        self.assertNotIn('<tr data-status="order-resolved">', self.html.read_text())
        self.assertEqual(["4"], [r["row"] for r in self.output_rows()])

    def test_normal_and_equal_wall_times(self):
        self.write(("a", "2026-11-01 03:15:00"), ("a", "2026-11-01T03:15:00"))
        self.run_cli(0, ordered=True)
        self.assertEqual(["2026-11-01T09:15:00Z"] * 2,
                         [r["resolved_utc"] for r in self.output_rows()])

    def test_half_hour_fold_and_gap(self):
        self.write(("lh", "2026-04-05 01:55:00"), ("lh", "2026-04-05 01:35:00"),
                   ("gap", "2026-10-04 02:15:00"))
        self.run_cli(1, ordered=True, zone="Australia/Lord_Howe")
        self.assertEqual(["2026-04-04T14:55:00Z", "2026-04-04T15:05:00Z"],
                         [r["resolved_utc"] for r in self.output_rows()])
        self.assertIn('<tr data-status="nonexistent">', self.html.read_text())

    def test_escapes_text_and_does_not_export_untrusted_cells(self):
        self.write(('<q a="x">&', "2026-11-01 03:15:00"),
                   ("=2+2", "<script>text</script>"))
        self.run_cli(1)
        report = self.html.read_text()
        self.assertIn("&lt;q a=&quot;x&quot;&gt;&amp;", report)
        self.assertIn("&lt;script&gt;text&lt;/script&gt;", report)
        self.assertNotIn("<script>", report)
        self.assertNotIn("=2+2", self.output.read_text())

    def test_does_not_overwrite(self):
        self.write(("a", "2026-11-01 03:15:00"))
        self.output.write_text("existing")
        self.run_cli(2)
        self.assertFalse(self.html.exists())
        self.assertEqual("existing", self.output.read_text())

    def test_structural_failures(self):
        for content in (b"stream,wall\n", b"stream,wall,wall\n",
                        b"stream,wall\nfoo,bar,baz\n", b"stream,wall\nfoo,\"never closed",
                        b"stream,wall\nabc,\xff", b"x" * (2 * 1024 * 1024 + 1)):
            with self.subTest(content=content[:30]):
                self.input.write_bytes(content)
                self.run_cli(2)
                self.assertFalse(self.html.exists())
                self.assertFalse(self.output.exists())

    def test_unavailable_zone_is_clear(self):
        self.write(("a", "2026-11-01 03:15:00"))
        self.assertIn("install system IANA tzdata", self.run_cli(2, zone="No/Such_Zone"))


class SolverTests(unittest.TestCase):
    def test_reachability_matches_exhaustive_sequences(self):
        epoch = datetime(2026, 1, 1, tzinfo=timezone.utc)
        t = [epoch + timedelta(minutes=i) for i in range(3)]
        available = [(t[0],), (t[1],), (t[2],), (t[0], t[1]), (t[0], t[2]), (t[1], t[2])]
        for choices in product(available, repeat=4):
            rows = [Row(i, "a", "", ts, "ambiguous" if len(ts) == 2 else "unique")
                    for i, ts in enumerate(choices)]
            exclusions = {}
            state = solve(rows, True, exclusions=exclusions)["a"]
            paths = [p for p in product(*choices) if all(a <= b for a, b in zip(p, p[1:]))]
            expected = [set(p[i] for p in paths) for i in range(len(rows))]
            self.assertEqual([set(row.viable) for row in rows], expected)
            self.assertEqual(state.startswith("contradiction:"), not paths)
            forced = {i for i, ts in enumerate(choices) if len(ts) == 2 and len(expected[i]) == 1}
            self.assertEqual(set(exclusions), forced)
            for i, witness in exclusions.items():
                self.assertEqual({witness.rejected}, set(choices[i]) - expected[i])
                if witness.previous:
                    self.assertGreater(i, 0)
                    self.assertEqual(witness.neighbor, i - 1)
                    self.assertLess(witness.rejected, witness.bound)
                    prefixes = [p for p in product(*choices[:i])
                                if all(a <= b for a, b in zip(p, p[1:]))]
                    self.assertEqual(witness.bound, min(p[-1] for p in prefixes))
                else:
                    self.assertLess(i, len(choices) - 1)
                    self.assertEqual(witness.neighbor, i + 1)
                    self.assertGreater(witness.rejected, witness.bound)
                    suffixes = [p for p in product(*choices[i + 1:])
                                if all(a <= b for a, b in zip(p, p[1:]))]
                    self.assertEqual(witness.bound, max(p[0] for p in suffixes))
            if paths:
                for start in range(len(rows)):
                    for end in range(start + 1, len(rows)):
                        differences = {int((p[end] - p[start]).total_seconds()) for p in paths}
                        self.assertEqual(elapsed_options(rows[start:end + 1]),
                                         tuple(sorted(differences)))



if __name__ == "__main__":
    unittest.main()
