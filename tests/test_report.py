"""Unit tests for scripts/build_report.py (standard library only)."""

from __future__ import annotations

import contextlib
import csv
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import build_report as br

HEADER = [
    "algorithm",
    "size",
    "rep",
    "seed",
    "dataset_type",
    "timestamp",
    "compiler",
    "flags",
    "status",
    "time",
    "comparisons",
    "swaps",
    "movements",
]


def write_run(
    directory: Path, rows: list[dict], label: str = "run", info: dict | None = None, header: list[str] = HEADER
) -> Path:
    (directory / "results").mkdir(parents=True, exist_ok=True)
    with (directory / "results" / "results.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=header)
        writer.writeheader()
        for row in rows:
            writer.writerow({"seed": 42, "timestamp": "t", "compiler": "gcc", "flags": "-O2", "status": "OK", **row})
    payload = {"label": label, "display_name": label, **(info or {})}
    (directory / "run_info.json").write_text(json.dumps(payload), encoding="utf-8")
    return directory


def make_rows(scale: float = 1.0, comparisons_shift: int = 0) -> list[dict]:
    rows = []
    for algorithm, base in (("quick", 1.0), ("bubble", 4.0)):
        for rep in range(1, 7):
            rows.append(
                {
                    "algorithm": algorithm,
                    "size": 100,
                    "rep": rep,
                    "dataset_type": "random",
                    "time": f"{base * scale * (1 + rep * 0.01):.9f}",
                    "comparisons": 1000 + rep + comparisons_shift,
                    "swaps": 10 * rep,
                    "movements": 30 * rep,
                }
            )
    return rows


def write_text_py38(self: Path, data: str, encoding: str | None = None, errors: str | None = None) -> int:
    """Path.write_text as it was before Python 3.10 added the newline parameter."""
    with self.open("w", encoding=encoding, errors=errors) as handle:
        return handle.write(data)


class StatisticsTests(unittest.TestCase):
    def test_t_critical_table_and_tail(self) -> None:
        self.assertAlmostEqual(br.t_critical(1), 12.706)
        self.assertAlmostEqual(br.t_critical(30), 2.042)
        self.assertAlmostEqual(br.t_critical(60), 2.000, delta=0.01)
        self.assertAlmostEqual(br.t_critical(120), 1.980, delta=0.01)

    def test_describe_uses_sample_standard_deviation(self) -> None:
        stats = br.describe([1.0, 2.0, 3.0, 4.0])
        self.assertEqual(stats["n"], 4)
        self.assertAlmostEqual(stats["mean"], 2.5)
        self.assertAlmostEqual(stats["median"], 2.5)
        self.assertAlmostEqual(stats["sd"], 1.2909944, places=6)  # N-1 denominator (population would be 1.118)
        self.assertAlmostEqual(stats["ci95"], 3.182 * 1.2909944 / 2, places=4)

    def test_describe_single_value_has_no_spread(self) -> None:
        stats = br.describe([5.0])
        self.assertIsNone(stats["sd"])
        self.assertIsNone(stats["ci95"])

    def test_percentile_interpolates(self) -> None:
        self.assertAlmostEqual(br.percentile([1, 2, 3, 4, 5], 0.25), 2.0)
        self.assertAlmostEqual(br.percentile([1, 2], 0.5), 1.5)


class ReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_main(self, *args: str) -> tuple[int, str]:
        """Run main() writing under self.tmp and return (exit code, stderr)."""
        argv = ["build_report.py", *args, "--output", str(self.tmp / "report.html")]
        errors = io.StringIO()
        quiet = contextlib.redirect_stdout(io.StringIO())
        with mock.patch.object(sys, "argv", argv), quiet, contextlib.redirect_stderr(errors):
            return br.main(), errors.getvalue()

    def payload(self, *runs: Path):
        return br.build_payload([br.load_run(r) for r in runs], "quick", "T")

    def test_identical_counters_pass_and_ratio_reflects_scale(self) -> None:
        a = write_run(self.tmp / "a", make_rows(1.0), "a")
        b = write_run(self.tmp / "b", make_rows(2.0), "b")
        payload = self.payload(a, b)
        check = payload["counter_checks"][0]
        self.assertEqual(check["mismatches"], 0)
        self.assertEqual(check["compared"], 12)
        ratio = payload["cross"]["0>1"]["quick|random|100"]
        self.assertAlmostEqual(ratio["ratio"], 2.0, places=6)
        self.assertTrue(ratio["significant"])  # CI of a pure 2x scaling excludes 1
        self.assertTrue(ratio["counters_equal"])

    def test_zero_times_give_no_ratio_but_counters_are_still_checked(self) -> None:
        # A coarse timer (1 us on macOS) records 0 for very fast cells.
        zero = [{**row, "time": "0.000000000"} for row in make_rows()]
        a = write_run(self.tmp / "a", zero, "a")
        b = write_run(self.tmp / "b", make_rows(), "b")
        payload = self.payload(a, b)
        self.assertEqual(payload["counter_checks"][0]["mismatches"], 0)
        ratio = payload["cross"]["0>1"]["quick|random|100"]
        self.assertIsNone(ratio["ratio"])
        self.assertIsNone(ratio["lo"])
        self.assertIsNone(ratio["hi"])
        self.assertFalse(ratio["significant"])

    def test_counter_divergence_is_reported(self) -> None:
        a = write_run(self.tmp / "a", make_rows(), "a")
        b = write_run(self.tmp / "b", make_rows(comparisons_shift=1), "b")
        check = self.payload(a, b)["counter_checks"][0]
        self.assertEqual(check["mismatches"], 12)
        self.assertTrue(check["examples"])

    def test_library_baseline_counter_divergence_is_ignored(self) -> None:
        def rows(shift: int) -> list[dict]:
            return [
                {
                    "algorithm": "qsort",
                    "size": 100,
                    "rep": rep,
                    "dataset_type": "random",
                    "time": "0.001",
                    "comparisons": 500 + shift,
                    "swaps": 0,
                    "movements": 0,
                }
                for rep in range(1, 7)
            ]

        a = write_run(self.tmp / "a", rows(0), "a")
        b = write_run(self.tmp / "b", rows(7), "b")
        self.assertEqual(self.payload(a, b)["counter_checks"][0]["mismatches"], 0)

    def test_library_baseline_column_marks_any_algorithm(self) -> None:
        def rows(shift: int) -> list[dict]:
            return [
                {
                    "algorithm": algorithm,
                    "size": 100,
                    "rep": rep,
                    "dataset_type": "random",
                    "time": "0.001",
                    "comparisons": 500 + shift,
                    "swaps": 0,
                    "movements": 0,
                    "library_baseline": flag,
                }
                for algorithm, flag in (("new_lib_sort", 1), ("quick", 0))
                for rep in range(1, 7)
            ]

        header = HEADER + ["library_baseline"]
        a = write_run(self.tmp / "a", rows(0), "a", header=header)
        b = write_run(self.tmp / "b", rows(7), "b", header=header)
        check = self.payload(a, b)["counter_checks"][0]
        self.assertEqual(check["compared"], 6)  # only quick's six repetitions
        self.assertEqual(check["mismatches"], 6)

    def test_invalid_rows_are_excluded_and_counted(self) -> None:
        rows = make_rows()
        rows[0]["status"] = "INVALID"
        run = write_run(self.tmp / "a", rows, "a")
        payload = self.payload(run)
        self.assertEqual(payload["runs"][0]["invalid_rows"], 1)
        self.assertEqual(payload["runs"][0]["cells"]["quick|random|100"]["n"], 5)

    def test_paired_baseline_ratio(self) -> None:
        run = write_run(self.tmp / "a", make_rows(), "a")
        cells = self.payload(run)["runs"][0]["cells"]
        self.assertAlmostEqual(cells["quick|random|100"]["vs_baseline"]["ratio"], 1.0)
        self.assertAlmostEqual(cells["bubble|random|100"]["vs_baseline"]["ratio"], 4.0, places=6)

    def test_html_embeds_data_without_breaking_out_of_script(self) -> None:
        run = write_run(self.tmp / "a", make_rows(), "</script><img src=x onerror=alert(1)>")
        html = br.render_html(br.build_payload([br.load_run(run)], "quick", "<b>title</b>"))
        self.assertNotIn("</script><img", html)
        self.assertNotIn("<b>title</b>", html)
        self.assertNotIn("__REPORT_TITLE__", html)
        self.assertNotIn("/*__REPORT_DATA__*/", html)
        self.assertEqual(html.count("</script>"), 1)  # only the template's own closing tag

    def test_bare_results_csv_is_accepted(self) -> None:
        run = write_run(self.tmp / "a", make_rows(), "a")
        payload = self.payload(run / "results" / "results.csv")
        self.assertEqual(len(payload["runs"]), 1)

    def test_main_writes_html_and_markdown_with_lf_on_python_38(self) -> None:
        run = write_run(self.tmp / "a", make_rows(), "my-run")
        html, markdown = self.tmp / "out" / "report.html", self.tmp / "out" / "summary.md"
        argv = ["build_report.py", str(run), "--output", str(html), "--markdown", str(markdown)]
        old_write_text = mock.patch.object(Path, "write_text", write_text_py38)
        with mock.patch.object(sys, "argv", argv), old_write_text, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(br.main(), 0)
        for output in (html, markdown):
            content = output.read_bytes()
            self.assertIn(b"my-run", content)
            self.assertNotIn(b"\r", content)

    def gate(self, rows_a: list[dict], rows_b: list[dict]) -> tuple[int, str, dict, str]:
        """--fail-on-mismatch on two runs: (exit code, stderr, counter check, Markdown)."""
        a, b = write_run(self.tmp / "a", rows_a, "a"), write_run(self.tmp / "b", rows_b, "b")
        markdown = self.tmp / "summary.md"
        code, errors = self.run_main(str(a), str(b), "--fail-on-mismatch", "--markdown", str(markdown))
        return code, errors, self.payload(a, b)["counter_checks"][0], markdown.read_text(encoding="utf-8")

    def test_gate_accepts_equal_runs_and_a_single_run(self) -> None:
        code, _, check, markdown = self.gate(make_rows(), make_rows(2.0))
        self.assertEqual((code, check["status"], check["missing"]), (0, "OK", []))
        self.assertIn("**OK**", markdown)
        self.assertEqual(self.run_main(str(self.tmp / "a"), "--fail-on-mismatch")[0], 0)

    def test_gate_rejects_different_counters(self) -> None:
        code, _, check, markdown = self.gate(make_rows(), make_rows(comparisons_shift=1))
        self.assertEqual((code, check["status"]), (3, "MISMATCH"))
        self.assertIn("**MISMATCH**", markdown)

    def test_gate_rejects_runs_with_nothing_in_common(self) -> None:
        code, errors, check, markdown = self.gate(make_rows(), [{**row, "size": 200} for row in make_rows()])
        self.assertEqual((code, check["status"], check["compared"]), (3, "INCOMPLETE", 0))
        self.assertEqual(
            check["missing"], ["bubble|random|100", "bubble|random|200", "quick|random|100", "quick|random|200"]
        )
        self.assertIn("**INCOMPLETE**", markdown)
        self.assertIn("quick|random|200", errors)

    def test_gate_rejects_a_cell_missing_from_one_run(self) -> None:
        code, errors, check, markdown = self.gate(
            make_rows(), [row for row in make_rows() if row["algorithm"] != "bubble"]
        )
        self.assertEqual((code, check["status"], check["missing"]), (3, "INCOMPLETE", ["bubble|random|100"]))
        self.assertIn("bubble|random|100", errors)
        self.assertIn("**INCOMPLETE**", markdown)

    def test_gate_rejects_a_repetition_missing_from_one_run(self) -> None:
        code, errors, check, _ = self.gate(make_rows(), make_rows()[:-1])
        self.assertEqual((code, check["status"], check["missing"]), (3, "INCOMPLETE", []))
        self.assertIn("bubble|random|100: repetitions 6 in only one run", errors)

    def test_gate_accepts_cells_skipped_in_both_runs_only(self) -> None:
        skipped = [
            {"algorithm": "bubble", "size": 9000, "rep": 1, "dataset_type": "random", "status": "SKIPPED"},
        ]
        measured = [{**row, "size": 9000} for row in make_rows() if row["algorithm"] == "bubble"]
        self.assertEqual(self.gate(make_rows() + skipped, make_rows() + skipped)[0], 0)
        code, _, check, _ = self.gate(make_rows() + skipped, make_rows() + measured)
        self.assertEqual((code, check["missing"]), (3, ["bubble|random|9000"]))

    def test_gate_ignores_missing_library_baselines(self) -> None:
        library = [{**row, "algorithm": "qsort"} for row in make_rows() if row["algorithm"] == "quick"]
        code, _, check, _ = self.gate(make_rows() + library, make_rows())
        self.assertEqual((code, check["missing"]), (0, []))


if __name__ == "__main__":
    unittest.main()
