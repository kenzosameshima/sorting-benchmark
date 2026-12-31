"""Unit tests for scripts/build_report.py (standard library only)."""

from __future__ import annotations

import contextlib
import csv
import io
import json
import math
import os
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


def write_processes(directory: Path, processes: list[list[dict]], **options) -> Path:
    """A run made of several processes, each with its own results.csv."""
    for number, rows in enumerate(processes, start=1):
        write_run(directory / f"process-{number}", rows, **options)
        (directory / f"process-{number}" / "run_info.json").replace(directory / "run_info.json")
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


def embedded_expression(html: str) -> tuple[str, str]:
    """The JSON.parse("...") expression of the page and the text that its string literal holds."""
    start = html.index("const DATA = JSON.parse(") + len("const DATA = ")
    text, end = json.JSONDecoder().raw_decode(html, start + len("JSON.parse("))
    if html[end : end + 2] != ");":
        raise ValueError("JSON.parse takes more than one string literal")
    return html[start : end + 1], text


def embedded_data(html: str) -> dict:
    return json.loads(embedded_expression(html)[1])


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

    # One time per process, chosen by its logarithm: unequal sizes and unequal variances.
    TIMES_A = tuple(math.exp(x) for x in (0.0, 0.2, 0.4))  # logs: mean 0.2, variance 0.04
    TIMES_B = tuple(math.exp(1.0 + 0.15 * k) for k in range(7))  # logs: mean 1.45, variance 0.105

    def assert_values(self, actual: tuple, expected: tuple) -> None:
        self.assertEqual(len(actual), len(expected))
        for value, wanted in zip(actual, expected):
            self.assertAlmostEqual(value, wanted, places=3)

    def test_ratio_interval_for_unequal_groups_and_variances(self) -> None:
        # Welch, worked by hand: squared error 0.04/3 + 0.105/7 = 0.028333, degrees of freedom 6.35, so 6.
        # t(0.975, 6) = 2.447 from a printed table: exp(1.25 -+ 2.447 * sqrt(0.028333)).
        self.assert_values(br.ratio_ci(self.TIMES_A, self.TIMES_B), (2.3120, 5.2693))
        self.assert_values(br.ratio_ci(self.TIMES_B, self.TIMES_A), (1 / 5.2693, 1 / 2.3120))

    def test_geometric_mean_interval_uses_student_t(self) -> None:
        # Worked by hand: exp(mean -+ t * sqrt(variance / n)) of the logarithms,
        # with t(0.975, 2) = 4.303 and t(0.975, 6) = 2.447 from a printed table.
        self.assert_values(br.geometric_mean_ci(self.TIMES_A), (1.2214, 0.7431, 2.0075))
        self.assert_values(br.geometric_mean_ci(self.TIMES_B), (4.2631, 3.1592, 5.7528))

    def test_bootstrap_interval_runs_from_the_2_5th_to_the_97_5th_percentile(self) -> None:
        class NumberedSamples:
            """The median of the n-th resample is n."""

            drawn = 0

            def choices(self, values: list, k: int) -> list:
                self.drawn += 1
                return [self.drawn] * k

        # 41 medians, 1 to 41: 2.5% of the 40 steps between them is one step in from each end.
        with mock.patch.object(br, "BOOTSTRAP_ROUNDS", 41):
            self.assert_values(br.bootstrap_paired_ci([1.0] * 5, NumberedSamples()), (2.0, 40.0))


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
        self.assertTrue(ratio["counters_equal"])

    def compare_scales(self, scales_a: list[float], scales_b: list[float]) -> dict:
        """Compare quick in two runs whose processes ran at the given speeds."""
        a = write_processes(self.tmp / "a", [make_rows(s) for s in scales_a], label="a")
        b = write_processes(self.tmp / "b", [make_rows(s) for s in scales_b], label="b")
        payload = self.payload(a, b)
        self.assertEqual(payload["counter_checks"][0]["status"], "OK")
        return payload["cross"]["0>1"]["quick|random|100"]

    def test_interval_comes_from_the_variation_between_processes(self) -> None:
        ratio = self.compare_scales([1.0, 1.1, 1.21], [2.0, 2.2, 2.42])
        # Worked by hand: 2 * exp(-+ 2.776 * ln(1.1) * sqrt(2/3)), with 4 degrees of freedom.
        self.assertAlmostEqual(ratio["ratio"], 2.0, places=6)
        self.assertAlmostEqual(ratio["lo"], 1.611, places=3)
        self.assertAlmostEqual(ratio["hi"], 2.482, places=3)
        self.assertTrue(ratio["different"])

    def test_difference_within_process_variation_is_not_reported(self) -> None:
        # Repetitions inside each process are tight, so resampling them alone would call this a difference.
        ratio = self.compare_scales([1.0, 1.2, 0.9], [1.15, 1.25, 1.1])
        self.assertGreater(ratio["ratio"], 1.1)
        self.assertFalse(ratio["different"])

    def test_consistent_but_tiny_difference_is_not_reported(self) -> None:
        ratio = self.compare_scales([1.0, 1.0, 1.0], [1.03, 1.03, 1.03])
        self.assertGreater(ratio["lo"], 1.0)
        self.assertFalse(ratio["different"])

    def test_clearly_faster_run_is_different_as_a_slower_one_is(self) -> None:
        for factor in (2.0, 0.5):
            with self.subTest(factor=factor):
                ratio = self.compare_scales([1.0, 1.1, 1.21], [factor, factor * 1.1, factor * 1.21])
                self.assertAlmostEqual(ratio["ratio"], factor, places=6)
                self.assertTrue(ratio["different"])

    def test_difference_has_to_reach_the_smallest_effect(self) -> None:
        narrow = (1.0, 1.0001, 0.9999)
        for factor, different in ((1.049, False), (1.051, True), (1 / 1.049, False), (1 / 1.051, True)):
            with self.subTest(factor=factor):
                ratio = self.compare_scales(list(narrow), [scale * factor for scale in narrow])
                self.assertAlmostEqual(ratio["ratio"], factor, places=4)
                self.assertTrue(ratio["lo"] > 1.0 or ratio["hi"] < 1.0)  # the interval alone would call it
                self.assertEqual(ratio["different"], different)

    def test_too_few_processes_give_a_ratio_without_an_interval(self) -> None:
        ratio = self.compare_scales([1.0, 1.0], [2.0, 2.0, 2.0])
        self.assertAlmostEqual(ratio["ratio"], 2.0, places=6)
        self.assertIsNone(ratio["lo"])
        self.assertFalse(ratio["different"])

    def test_counters_that_differ_between_processes_fail_the_gate(self) -> None:
        run = write_processes(self.tmp / "a", [make_rows(), make_rows(comparisons_shift=1)])
        code, errors = self.run_main(str(run), "--fail-on-mismatch")
        self.assertEqual(code, 3)
        self.assertIn("bubble|random|100 rep 1: (1001, 10, 30) vs (1002, 10, 30)", errors)

    def test_cell_missing_from_one_process_fails_the_gate_and_is_named(self) -> None:
        without_bubble = [row for row in make_rows() if row["algorithm"] != "bubble"]
        run = write_processes(self.tmp / "a", [make_rows(), make_rows(), without_bubble])
        code, errors = self.run_main(str(run), "--fail-on-mismatch")
        self.assertEqual(code, 3)
        self.assertIn("bubble|random|100: repetitions 1, 2, 3, 4, 5, 6 missing from process 3", errors)
        other = write_processes(self.tmp / "b", [make_rows()] * 3, label="b")
        check = self.payload(other, run)["counter_checks"][0]
        self.assertEqual((check["status"], check["missing"]), ("OK", []))  # both runs did measure the cell

    def test_gap_names_the_process_by_its_directory(self) -> None:
        run = write_processes(self.tmp / "a", [make_rows(), make_rows(), make_rows()[:-1]])
        (run / "process-1" / "results" / "results.csv").unlink()
        gaps = self.payload(run)["runs"][0]["process_gaps"]
        self.assertEqual(gaps, ["bubble|random|100: repetitions 6 missing from process 3"])

    def test_counter_difference_is_found_in_cells_that_a_process_lacks(self) -> None:
        def shifted(shift: int) -> list[dict]:
            return [r for r in make_rows(comparisons_shift=shift) if r["algorithm"] == "bubble"]

        def quick() -> list[dict]:
            return [r for r in make_rows() if r["algorithm"] == "quick"]

        a = write_processes(self.tmp / "a", [make_rows(), make_rows(), quick()], label="a")
        b = write_processes(self.tmp / "b", [quick() + shifted(7), quick() + shifted(7), quick()], label="b")
        self.assertEqual(self.payload(a, b)["counter_checks"][0]["status"], "MISMATCH")
        alone = write_processes(self.tmp / "c", [make_rows(), quick() + shifted(1), quick()], label="c")
        self.assertEqual(len(self.payload(alone)["runs"][0]["counter_divergence"]), 6)

    def test_run_that_disagrees_with_itself_does_not_match_another(self) -> None:
        good = write_processes(self.tmp / "a", [make_rows()] * 3, label="a")
        for order in ((0, 0, 1), (1, 0, 0)):
            with self.subTest(order=order):
                rows = [make_rows(comparisons_shift=shift) for shift in order]
                bad = write_processes(self.tmp / "b", rows, label="b")
                self.assertEqual(self.payload(good, bad)["counter_checks"][0]["status"], "MISMATCH")

    def test_zero_time_in_one_process_leaves_no_interval(self) -> None:
        zero = [{**row, "time": "0.000000000"} if row["algorithm"] == "bubble" else row for row in make_rows()]
        run = write_processes(self.tmp / "a", [make_rows(), make_rows(), make_rows(), zero])
        relative = self.payload(run)["runs"][0]["cells"]["bubble|random|100"]["vs_baseline"]
        self.assertAlmostEqual(relative["ratio"], 4.0, places=6)
        self.assertIsNone(relative["lo"])

    def test_directory_that_only_resembles_a_process_is_ignored(self) -> None:
        run = write_run(self.tmp / "a", make_rows())
        write_run(run / "process-\u00b2", make_rows())
        self.assertEqual(self.payload(run)["runs"][0]["processes"], 1)

    def test_process_count_other_than_recorded_is_a_warning(self) -> None:
        run = write_processes(self.tmp / "a", [make_rows(), make_rows()], info={"processes": 5})
        self.assertIn(
            "2 process(es) have results, but run_info.json records 5",
            " ".join(self.payload(run)["runs"][0]["warnings"]),
        )

    def test_results_of_one_and_of_several_processes_together_are_rejected(self) -> None:
        run = write_processes(self.tmp / "a", [make_rows()])
        write_run(run, make_rows())
        self.assert_rejected(run, "process-")

    def test_speed_change_between_processes_is_a_warning(self) -> None:
        steady = write_processes(self.tmp / "a", [make_rows(s) for s in (1.0, 1.02, 1.01)], label="a")
        drifting = write_processes(self.tmp / "b", [make_rows(s) for s in (1.0, 1.25, 1.0)], label="b")
        warnings = [" ".join(run["warnings"]) for run in self.payload(steady, drifting)["runs"]]
        self.assertNotIn("speed", warnings[0])
        self.assertIn("speed changed by 25%", warnings[1])

    def test_times_that_include_counters_are_not_mixed_silently(self) -> None:
        header = HEADER + ["time_includes_counters"]
        old = write_run(self.tmp / "a", make_rows(), "a")
        new = write_run(self.tmp / "b", [{**r, "time_includes_counters": "0"} for r in make_rows()], "b", header=header)
        payload = self.payload(old, new)
        self.assertIn("include the operation counters", " ".join(payload["runs"][0]["warnings"]))
        self.assertNotIn("include the operation counters", " ".join(payload["runs"][1]["warnings"]))
        self.assertIn("time ratios", " ".join(payload["warnings"]))

    def timed_run(self, name: str, time: str, batch_size: str, clock_step: str = "0.000000100") -> Path:
        header = HEADER + ["batch_size", "clock_step"]
        rows = [{**row, "time": time, "batch_size": batch_size, "clock_step": clock_step} for row in make_rows()]
        return write_run(self.tmp / name, rows, name, header=header)

    def test_cell_reports_how_many_clock_steps_a_measurement_covers(self) -> None:
        # 40 sorts of 200 ns take 8 us: 80 steps of a 100 ns clock.
        run = self.payload(self.timed_run("a", "0.000000200", "40"))["runs"][0]
        self.assertAlmostEqual(run["cells"]["quick|random|100"]["clock_steps"], 80)

    def test_clock_steps_are_unknown_in_earlier_results(self) -> None:
        run = self.payload(write_run(self.tmp / "a", make_rows()))["runs"][0]
        self.assertIsNone(run["cells"]["quick|random|100"]["clock_steps"])

    def test_time_below_a_nanosecond_is_accepted(self) -> None:
        run = self.payload(self.timed_run("a", "0.000000000500", "4096"))["runs"][0]
        self.assertAlmostEqual(run["cells"]["quick|random|100"]["median"], 5e-10)

    def test_different_batch_sizes_are_a_warning(self) -> None:
        old = write_run(self.tmp / "old", make_rows(), "old")
        new = self.timed_run("new", "0.000000200", "40")
        same = self.timed_run("same", "0.000000200", "40")
        self.assertIn("batches", " ".join(self.payload(old, new)["warnings"]))
        self.assertNotIn("batches", " ".join(self.payload(new, same)["warnings"]))

    def test_processes_with_different_batch_sizes_are_a_warning(self) -> None:
        old = self.timed_run("old", "0.000000200", "1") / "results"
        new = self.timed_run("new", "0.000000200", "40") / "results"
        run = self.tmp / "mixed"
        for number, results in enumerate((old, new), start=1):
            (run / f"process-{number}").mkdir(parents=True)
            results.replace(run / f"process-{number}" / "results")
        self.assertIn("batches", " ".join(self.payload(run)["runs"][0]["warnings"]))

    def test_row_cut_inside_the_batch_columns_is_rejected(self) -> None:
        run = self.timed_run("a", "0.000000200", "40")
        path = run / "results" / "results.csv"
        path.write_text(path.read_text(encoding="utf-8").rstrip().rsplit(",", 1)[0], encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "incomplete row"):
            br.load_run(run)

    def test_clock_steps_need_the_batch_size(self) -> None:
        rows = [{**row, "clock_step": "0.000000100"} for row in make_rows()]
        run = self.payload(write_run(self.tmp / "a", rows, header=HEADER + ["clock_step"]))["runs"][0]
        self.assertIsNone(run["cells"]["quick|random|100"]["clock_steps"])

    def test_bad_batch_columns_are_rejected(self) -> None:
        for batch_size, clock_step in (
            ("0", "0.0000001"),
            ("x", "0.0000001"),
            ("40", "nan"),
            ("40", "0"),
            ("40", "1e-320"),
        ):
            with self.subTest(batch_size=batch_size, clock_step=clock_step):
                run = self.timed_run("a", "0.000000200", batch_size, clock_step)
                with self.assertRaisesRegex(SystemExit, r"results\.csv:2: invalid (batch_size|clock_step)"):
                    br.load_run(run)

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
        self.assertFalse(ratio["different"])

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

    def names(self, *inputs: Path) -> list[str]:
        return [run["name"] for run in self.payload(*inputs)["runs"]]

    def bare_run(self, name: str) -> Path:
        """A run directory without run_info.json that also has a results.csv at its top."""
        run = write_run(self.tmp / name, make_rows())
        (run / "run_info.json").unlink()
        (run / "results.csv").write_bytes((run / "results" / "results.csv").read_bytes())
        return run

    def test_runs_without_run_info_are_named_after_their_directory(self) -> None:
        laptop, server = self.bare_run("laptop"), self.bare_run("server")
        for parts in (("results",), ("results.csv",), ("results", "results.csv")):
            with self.subTest(parts=parts):
                self.assertEqual(self.names(laptop.joinpath(*parts), server.joinpath(*parts)), ["laptop", "server"])

    def test_relative_input_without_run_info_is_named_after_its_directory(self) -> None:
        run = self.bare_run("laptop")
        previous = os.getcwd()
        for directory, text in (
            (run, "."),
            (run, "results"),
            (run, "results.csv"),
            (run, "results/results.csv"),
            (run / "results", "."),
            (run / "results", "results.csv"),
        ):
            with self.subTest(directory=directory.name, text=text):
                os.chdir(directory)
                try:
                    names = self.names(Path(text))
                finally:
                    os.chdir(previous)  # before tearDown: Windows cannot delete the current directory
                self.assertEqual(names, ["laptop"])

    def test_results_in_the_home_directory_do_not_show_the_user_name(self) -> None:
        home = self.bare_run("alice")
        with mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}):
            for text in ("results", "results.csv", "results/results.csv"):
                with self.subTest(text=text):
                    self.assertEqual(self.names(home / text), ["results"])

    def test_equal_names_are_numbered(self) -> None:
        first, second = self.bare_run("x/laptop"), self.bare_run("y/laptop")
        self.assertEqual(self.names(first / "results", second / "results"), ["laptop", "laptop #2"])
        info = {"display_name": "pc"}
        a, b = write_run(self.tmp / "a", make_rows(), "a", info), write_run(self.tmp / "b", make_rows(), "b", info)
        self.assertEqual(self.names(a, b), ["pc (a)", "pc (b)"])
        self.assertEqual(self.names(a, a), ["pc (a)", "pc (a) #2"])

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

    def assert_rejected(self, run: Path, *fragments: str) -> None:
        """main() must stop with a one-line error that contains every fragment."""
        with self.assertRaises(SystemExit) as caught:
            self.run_main(str(run))
        message = str(caught.exception.code)
        self.assertTrue(message.startswith("error: "), message)
        self.assertNotIn("\n", message)
        for fragment in fragments:
            self.assertIn(fragment, message)

    def assert_harmless(self, text: str) -> None:
        """No control characters, and no line that GitHub would read as a workflow command."""
        for line in text.split("\n"):
            self.assertEqual([c for c in line if c < " " or "\x7f" <= c <= "\x9f" or c in "\u2028\u2029"], [], line)
            self.assertFalse(line.lstrip().startswith("::"), line)
            self.assertNotIn("##[", line)

    def test_names_from_input_files_cannot_forge_lines_on_stderr(self) -> None:
        name = "pc\n::error::forged\r\x1b[31m\x9b\u2028##[error]end"

        def rows(shift: int) -> list[dict]:
            # An indented detail line starts with the algorithm name.
            renamed = make_rows(comparisons_shift=shift)
            renamed = [{**r, "algorithm": "::error::algo"} if r["algorithm"] == "bubble" else r for r in renamed]
            return renamed + [{**make_rows()[0], "algorithm": "a\n::warning::b\x07", "status": "INVALID"}]

        a = write_run(self.tmp / "a", rows(0), info={"display_name": name})
        b = write_run(self.tmp / "b", rows(1), "b")
        code, errors = self.run_main(str(a), str(b), "--fail-on-mismatch")
        self.assertEqual(code, 3)
        self.assert_harmless(errors)
        self.assertIn("INVALID: pc?::error::forged??[31m??# #[error]end: 1 repetition(s)", errors)
        self.assertIn("rep 1: (1001, 10, 30) vs (1002, 10, 30)", errors)

    def test_error_message_that_quotes_a_name_from_a_file_stays_on_one_line(self) -> None:
        rows = [{**make_rows()[0], "algorithm": "q\n::error::x\x1b[2J"}] * 2
        with self.assertRaises(SystemExit) as caught:
            self.run_main(str(write_run(self.tmp / "a", rows)))
        message = str(caught.exception.code)
        self.assert_harmless(message)
        self.assertIn("duplicate row for q?::error::x?[2J|random|100 rep 1", message)

    def test_html_comment_and_script_in_run_info_stay_inside_the_data(self) -> None:
        name = "<!--<script> __REPORT_TITLE__"
        run = write_run(self.tmp / "a", make_rows(), name)
        html = br.render_html(br.build_payload([br.load_run(run)], "quick", 'say "hi"'))
        self.assertNotIn("<!--<script>", html)
        self.assertEqual(embedded_data(html)["runs"][0]["name"], name)

    def test_data_is_parsed_from_a_string_that_keeps_every_key_and_character(self) -> None:
        # In an object literal a "__proto__" key would set the prototype instead.
        name = "\u00e9 \u6f22 \U0001f600 \u2028 \u2029 \" ' \\ \\u003c </script> ${x} `"
        info = {"__proto__": {"cpu": 1}, "display_name": name}
        run = write_run(self.tmp / "a", make_rows(), info=info)
        html = br.render_html(br.build_payload([br.load_run(run)], "quick", "T"))
        loaded = embedded_data(html)["runs"][0]
        self.assertEqual((loaded["name"], loaded["info"]["__proto__"]), (name, {"cpu": 1}))
        expression = embedded_expression(html)[0]
        self.assertNotIn("<", expression)
        self.assertEqual([c for c in expression if not " " <= c <= "~"], [])  # no raw U+2028 or line break

    def test_bad_csv_values_name_the_file_and_line(self) -> None:
        for column, value in (
            ("time", "nan"),
            ("time", "inf"),
            ("time", "-1"),
            ("time", "1e-320"),  # would overflow a ratio to infinity
            ("time", "fast"),
            ("rep", "x"),
            ("size", ""),
            ("comparisons", "NA"),
            ("status", "BROKEN"),
            ("algorithm", "a|b"),
        ):
            with self.subTest(column=column, value=value):
                rows = make_rows()
                rows[1][column] = value
                self.assert_rejected(write_run(self.tmp / "a", rows), "results.csv:3:", column)

    def test_truncated_csv_row_is_rejected(self) -> None:
        run = write_run(self.tmp / "a", make_rows())
        with (run / "results" / "results.csv").open("a", encoding="utf-8") as handle:
            handle.write("quick,100,7,42")
        self.assert_rejected(run, "results.csv:14:")

    def test_missing_csv_column_is_named(self) -> None:
        rows = [{k: v for k, v in row.items() if k != "swaps"} for row in make_rows()]
        run = write_run(self.tmp / "a", rows, header=[name for name in HEADER if name != "swaps"])
        self.assert_rejected(run, "results.csv", "swaps")

    def test_duplicate_repetition_is_rejected(self) -> None:
        self.assert_rejected(
            write_run(self.tmp / "a", make_rows() + make_rows()[:1]), "results.csv:14:", "quick|random|100", "rep 1"
        )

    def test_undecodable_csv_is_rejected(self) -> None:
        run = write_run(self.tmp / "a", make_rows())
        (run / "results" / "results.csv").write_bytes(b"\xff\xfe")
        self.assert_rejected(run, "results.csv")

    def test_unusable_run_info_is_rejected(self) -> None:
        run = write_run(self.tmp / "a", make_rows())
        for content in (
            "{",
            "[1]",
            "null",
            '{"x": NaN}',
            '{"x": 1e999}',
            '{"git": "main"}',
            '{"label": 3}',
            '{"git": {"commit": 12}}',
            '{"system": {"cpu_model": ["x"]}}',
            '{"system": {"logical_cpus": "8"}}',
            '{"system": {"memory_bytes": true}}',
            '{"system": {"is_wsl": "no"}}',
            '{"system": {"power": "fast"}}',
            '{"system": {"power": {"plan": {}}}}',
            '{"compiler": {"target": 1}}',
            '{"cmake": {"generator": []}}',
            '{"pinning": {"cpu": "1"}}',
            '{"duration_seconds": "1"}',
            '{"exit_code": {}}',
            '{"skip_build": "yes"}',
            '{"benchmark_args": 5}',
            '{"benchmark_args": "--seed 42"}',
            '{"benchmark_args": ["--seed", 42]}',
        ):
            with self.subTest(content=content):
                (run / "run_info.json").write_text(content, encoding="utf-8")
                self.assert_rejected(run, "run_info.json")

    def test_utf8_byte_order_mark_is_accepted(self) -> None:
        run = write_run(self.tmp / "a", make_rows(), "with-bom")
        for file in (run / "results" / "results.csv", run / "run_info.json"):
            file.write_bytes(b"\xef\xbb\xbf" + file.read_bytes())
        loaded = br.load_run(run)
        self.assertEqual((loaded["label"], len(loaded["rows"])), ("with-bom", 2))

    def test_null_sections_are_treated_as_absent(self) -> None:
        sections = dict.fromkeys(("git", "system", "compiler", "cxx_compiler", "cmake", "pinning"))
        run = write_run(self.tmp / "a", make_rows(), info=sections)
        self.assertEqual(self.run_main(str(run), "--markdown", str(self.tmp / "s.md"))[0], 0)
        self.assertEqual(br.load_run(run)["info"].keys() & sections.keys(), set())

    def test_compiler_path_of_an_older_run_info_stays_out_of_the_report(self) -> None:
        sections = {
            "compiler": {"path": "/home/alice/bin/gcc", "id": "gcc"},
            "cxx_compiler": {"path": r"C:\Users\alice\bin\g++.exe", "id": "gcc"},
        }
        run = write_run(self.tmp / "a", make_rows(), info=sections)
        self.assertEqual(self.run_main(str(run))[0], 0)
        html = (self.tmp / "report.html").read_text(encoding="utf-8")
        self.assertNotIn("alice", html)

    def test_paths_in_the_flags_of_older_csv_files_stay_out_of_the_report(self) -> None:
        for flags, expected in (
            ("-std=c17_-I/home/alice/my_include_-O2", "-std=c17_-IPATH_-O2"),
            ("-ffile-prefix-map=/home/alice/src=._-O2", "-ffile-prefix-map=PATH=._-O2"),
            ("-I_C:_Users_alice_include__-O2", "-I_PATH_-O2"),  # quotes and backslashes became "_"
            ("-Wl,-z,now_-O2", "-Wl,-z,now_-O2"),
        ):
            with self.subTest(flags=flags):
                run = write_run(self.tmp / "a", [{**row, "flags": flags} for row in make_rows()])
                self.assertEqual(br.load_run(run)["meta"]["flags"], expected)

    def test_differences_between_runs_are_warnings(self) -> None:
        base = {"system": {"cpu_model": "cpu A"}, "git": {"dirty": False}, "exit_code": 0}

        def warnings(columns: dict, info: dict) -> str:
            a = write_run(self.tmp / "a", make_rows(), "a", base)
            b = write_run(self.tmp / "b", [{**row, **columns} for row in make_rows()], "b", {**base, **info})
            payload = self.payload(a, b)
            return " ".join(payload["warnings"] + [w for run in payload["runs"] for w in run["warnings"]])

        equal = warnings({}, {})
        for expected, columns, info in (
            ("different seeds", {"seed": 43}, {}),
            ("different compilers", {"compiler": "clang"}, {}),
            ("different compilers", {}, {"compiler": {"banner": "gcc 15"}}),
            ("different compilation flags", {"flags": "-O3"}, {}),
            ("different CPUs", {}, {"system": {"cpu_model": "cpu B"}}),
            ("uncommitted changes", {}, {"git": {"dirty": True}}),
            ("exited with code 3", {}, {"exit_code": 3}),
            ("built from other code than the recorded commit", {}, {"skip_build": True}),
        ):
            with self.subTest(expected=expected, columns=columns, info=info):
                self.assertNotIn(expected, equal)
                self.assertIn(expected, warnings(columns, info))

    def test_markdown_table_shows_second_over_first_run_for_sizes_from_1000(self) -> None:
        def sized(small: float, large: float) -> list[dict]:
            rows = [{**row, "size": 999} for row in make_rows(small)]
            return rows + [{**row, "size": 1000} for row in make_rows(large)]

        a = write_run(self.tmp / "a", sized(1.0, 1.0), "a")
        b = write_run(self.tmp / "b", sized(8.0, 2.0), "b")
        markdown = br.render_markdown(self.payload(a, b))
        self.assertIn("### Median time ratio: b / a", markdown)
        table = [line for line in markdown.splitlines() if line.startswith(("| bubble |", "| quick |"))]
        self.assertEqual(table, ["| bubble | 2.00 | 1 | 0 |", "| quick | 2.00 | 1 | 0 |"])

    def test_skipped_build_does_not_claim_the_recorded_commit(self) -> None:
        info = {"git": {"commit": "0123456789", "dirty": True}}
        built = write_run(self.tmp / "a", make_rows(), "a", {**info, "skip_build": False})
        skipped = write_run(self.tmp / "b", make_rows(), "b", {**info, "skip_build": True})
        payload = self.payload(built, skipped)
        claims = [any("Built from a working tree" in note for note in run["warnings"]) for run in payload["runs"]]
        self.assertEqual(claims, [True, False])
        rows = br.render_markdown(payload).splitlines()[4:6]
        self.assertTrue(rows[0].endswith("| 01234567 (dirty) |"), rows[0])
        self.assertTrue(rows[1].endswith("| 01234567 (dirty, build skipped) |"), rows[1])

    def test_markdown_escapes_untrusted_text(self) -> None:
        info = {
            "display_name": "evil`|\nrow",
            "system": {"cpu_model": "a|b\n<img src=x>", "os": "![i](http://x.test) www.x.test"},
            "git": {"commit": "[a](b)"},
        }
        runs = [write_run(self.tmp / name, make_rows(), info=info) for name in ("a", "b")]
        markdown = br.render_markdown(self.payload(*runs))
        table = markdown.split("### Integrity")[0].splitlines()
        self.assertEqual(len(table), 7)  # title, blank, header, separator, two runs, blank
        self.assertIn(r"a\|b &lt;img src=x&gt;", table[4])
        self.assertIn(r"!\[i\](http\://x.test) www\.x.test", table[4])
        self.assertIn(r"\[a\](b)", table[4])
        self.assertNotIn("evil`", markdown.replace(r"evil\`", ""))

    def test_payload_describes_skipped_cells_and_library_baselines(self) -> None:
        def row(algorithm: str, dataset: str, size: int, rep: int, status: str) -> dict:
            cell = {"algorithm": algorithm, "dataset_type": dataset, "size": size, "rep": rep}
            return {**make_rows()[0], **cell, "status": status}

        rows = make_rows()
        rows += [row("insertion", "zipf", 9000, rep, "SKIPPED") for rep in (1, 2, 3)]
        rows += [row("quick", "random", 100, 7, "SKIPPED")]  # the cell also has OK rows
        rows += [row(name, "random", 100, 1, "OK") for name in ("std_sort", "qsort")]
        payload = self.payload(write_run(self.tmp / "a", rows, "a"))
        run = payload["runs"][0]
        self.assertEqual(run["skipped_cells"], {"insertion|zipf|9000": 3})
        self.assertEqual(run["library_baselines"], ["qsort", "std_sort"])
        self.assertEqual(run["measured_rows"], 14)
        self.assertEqual(payload["algorithms"], ["bubble", "insertion", "quick", "qsort", "std_sort"])
        self.assertEqual(payload["datasets"], ["random", "zipf"])
        self.assertEqual(payload["sizes"], [100, 9000])

    @staticmethod
    def with_status(rows: list[dict], algorithm: str, statuses: dict[int, str]) -> list[dict]:
        """Copy of rows where the given repetitions of an algorithm have another status."""
        return [
            {**row, "status": statuses.get(row["rep"], "OK")} if row["algorithm"] == algorithm else row for row in rows
        ]

    def test_payload_separates_invalid_from_skipped_cells(self) -> None:
        # After an INVALID repetition the benchmark marks the rest of the cell SKIPPED.
        rows = self.with_status(make_rows(), "bubble", {**dict.fromkeys(range(2, 7), "SKIPPED"), 1: "INVALID"})
        rows += [{**row, "algorithm": "heap", "dataset_type": "zipf", "size": 7} for row in rows if row["rep"] == 1][:1]
        rows[-1]["status"] = "INVALID"
        rows = self.with_status(rows, "quick", {6: "INVALID"})
        payload = self.payload(write_run(self.tmp / "a", rows, "a"))
        run = payload["runs"][0]
        self.assertEqual(run["skipped_cells"], {})
        self.assertEqual(run["invalid_cells"], {"bubble|random|100": 1, "heap|zipf|7": 1, "quick|random|100": 1})
        self.assertEqual(payload["algorithms"], ["bubble", "quick", "heap"])
        self.assertEqual((payload["datasets"], payload["sizes"]), (["random", "zipf"], [7, 100]))

    def test_gate_names_the_run_and_cells_with_invalid_rows(self) -> None:
        broken = self.with_status(make_rows(), "quick", {3: "INVALID", 4: "SKIPPED", 5: "SKIPPED", 6: "SKIPPED"})
        code, errors, check, _ = self.gate(make_rows(), broken)
        self.assertEqual(code, 3)
        invalid = [line for line in errors.splitlines() if line.startswith("INVALID")]
        self.assertEqual(invalid, ["INVALID: b: 1 repetition(s) failed validation: quick|random|100"])
        note = "quick|random|100: repetitions 3, 4, 5, 6 in only one run (INVALID in b)"
        self.assertEqual(check["examples"], [note])

        code, errors = self.run_main(str(self.tmp / "b"), "--fail-on-mismatch")
        self.assertEqual((code, errors.splitlines()), (3, invalid))

    def test_gate_rejects_a_run_without_measured_rows(self) -> None:
        skipped = [{**row, "status": "SKIPPED"} for row in make_rows()]
        for name, rows in (("empty", []), ("skipped", skipped)):
            with self.subTest(rows=name):
                run = write_run(self.tmp / name, rows, name)
                code, errors = self.run_main(str(run), "--fail-on-mismatch")
                self.assertEqual((code, errors), (3, f"EMPTY: {name}: no measured repetitions\n"))


if __name__ == "__main__":
    unittest.main()
