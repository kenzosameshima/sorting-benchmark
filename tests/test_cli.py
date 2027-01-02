"""End-to-end tests of the benchmark command line (binary path in SB_BENCHMARK)."""

import csv
import errno
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

BENCHMARK = os.environ.get("SB_BENCHMARK")


@unittest.skipUnless(BENCHMARK, "SB_BENCHMARK is not set")
class BenchmarkCliTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def run_benchmark(self, *args, **options):
        return subprocess.run(
            [BENCHMARK, "--seed", "42", "--repetitions", "1", *args],
            cwd=self.tmp,
            capture_output=True,
            text=True,
            check=False,
            **options,
        )

    def read_csv(self, name):
        with open(self.tmp / "results" / name, newline="") as file:
            return list(csv.DictReader(file))

    def test_seed_reproduces_dataset_whatever_else_runs(self):
        self.run_benchmark("--dataset", "zipf", "--sizes", "100", "--dump-dataset", "alone")
        self.run_benchmark("--dataset", "all", "--sizes", "50,100", "--dump-dataset", "mixed")

        self.assertEqual(
            (self.tmp / "alone" / "zipf_100.csv").read_text(),
            (self.tmp / "mixed" / "zipf_100.csv").read_text(),
        )

    def test_warm_up_pass_is_not_recorded(self):
        self.run_benchmark("--sizes", "10", "--repetitions", "2")

        with open(self.tmp / "results" / "results.csv", newline="") as file:
            runs = list(csv.DictReader(file))
        with open(self.tmp / "results" / "summary.csv", newline="") as file:
            summary = list(csv.DictReader(file))

        self.assertEqual([row["rep"] for row in runs], ["1"] * len(summary) + ["2"] * len(summary))
        self.assertEqual({row["repetitions"] for row in summary}, {"2"})

    def algorithm_orders(self, *args):
        """The algorithms of each (dataset, size, repetition) in the order of their rows."""
        self.assertEqual(self.run_benchmark(*args).returncode, 0)
        orders = {}
        for row in self.read_csv("results.csv"):
            orders.setdefault((row["dataset_type"], row["size"], row["rep"]), []).append(row["algorithm"])
        return orders

    def test_algorithm_order_changes_between_repetitions_and_follows_the_seed(self):
        args = ("--sizes", "10,20", "--dataset", "all", "--repetitions", "10")
        orders = self.algorithm_orders(*args)
        registered = [row["algorithm"] for row in self.read_csv("summary.csv")][:12]

        for cell, order in orders.items():
            self.assertEqual(sorted(order), sorted(registered), cell)
        # 180 shuffles of 12 algorithms: a repeated one is as good as impossible.
        self.assertEqual(len(set(map(tuple, orders.values()))), len(orders))
        # No algorithm keeps a place, and none always runs after the same one.
        for algorithm in registered:
            places = [order.index(algorithm) for order in orders.values()]
            self.assertEqual(set(places), set(range(len(registered))), algorithm)
            before = {order[place - 1] for order, place in zip(orders.values(), places) if place > 0}
            self.assertEqual(before, set(registered) - {algorithm})

        self.assertEqual(self.algorithm_orders(*args), orders)
        self.assertNotEqual(self.algorithm_orders(*args, "--seed", "43"), orders)

    def test_algorithm_order_does_not_depend_on_what_else_runs(self):
        alone = self.algorithm_orders("--sizes", "20", "--dataset", "zipf", "--repetitions", "3")
        mixed = self.algorithm_orders("--sizes", "10,20", "--dataset", "all", "--repetitions", "3")

        self.assertEqual({cell: mixed[cell] for cell in alone}, alone)

    def test_only_the_chosen_algorithms_run(self):
        args = ("--sizes", "100,1000", "--dataset", "zipf", "--repetitions", "2")
        columns = ("algorithm", "size", "rep", "comparisons", "swaps", "movements")
        self.run_benchmark(*args)
        everything = {tuple(row[name] for name in columns) for row in self.read_csv("results.csv")}

        for option, chosen in (("radix,quick", {"quick", "radix"}), ("std_sort", {"std_sort"})):
            with self.subTest(option=option):
                result = self.run_benchmark(*args, "--algorithms", option)

                self.assertEqual(result.returncode, 0, result.stderr)
                rows = {tuple(row[name] for name in columns) for row in self.read_csv("results.csv")}
                # Their inputs and counters are those of a run of all algorithms.
                self.assertEqual(rows, {row for row in everything if row[0] in chosen})
                # In the order of the full list, whatever the order of the option.
                summary = [row["algorithm"] for row in self.read_csv("summary.csv")]
                self.assertEqual(summary, sorted(chosen) * 2)

    def test_mode_keeps_the_chosen_algorithms(self):
        for args in (["--mode", "quick", "--algorithms", "heap"], ["--algorithms", "heap", "--mode", "quick"]):
            with self.subTest(args=args):
                self.run_benchmark(*args, "--sizes", "10")
                self.assertEqual({row["algorithm"] for row in self.read_csv("summary.csv")}, {"heap"})

    def test_algorithms_that_are_all_skipped_fail_and_keep_previous_results(self):
        self.run_benchmark("--sizes", "10")
        before = self.result_files()
        args = ("--algorithms", "bubble,quick_naive", "--skip-quadratic-after", "50")

        result = self.run_benchmark(*args, "--sizes", "100,1000")

        self.assertEqual(result.returncode, 1)
        self.assertIn("--skip-quadratic-after 50", result.stderr)
        self.assertNotIn("Running", result.stdout)
        self.assertEqual(self.result_files(), before)

        # One size that runs is enough; the other is recorded as skipped.
        self.assertEqual(self.run_benchmark(*args, "--sizes", "50,100").returncode, 0)
        statuses = {(row["size"], row["status"]) for row in self.read_csv("summary.csv")}
        self.assertEqual(statuses, {("50", "OK"), ("100", "SKIPPED")})

    def test_help_lists_every_algorithm(self):
        self.run_benchmark("--sizes", "10")
        names = [row["algorithm"] for row in self.read_csv("summary.csv")]

        self.assertIn("Algorithms: " + " ".join(names) + "\n", self.run_benchmark("--help").stdout)

    def test_mode_robust_sets_its_own_repetitions_and_quadratic_limit(self):
        args = ["--mode", "quick", "--mode", "robust", "--dataset", "random"]

        self.run_benchmark(*args, "--sizes", "10")
        self.assertEqual({row["repetitions"] for row in self.read_csv("summary.csv")}, {"30"})

        # Above the limit of quick (5000), below that of robust (10000).
        self.run_benchmark(*args, "--repetitions", "1", "--sizes", "5001")
        self.assertEqual({row["status"] for row in self.read_csv("summary.csv")}, {"OK"})

    def test_summary_agrees_with_the_runs(self):
        self.run_benchmark(
            "--sizes", "10,100,1000", "--dataset", "all", "--repetitions", "4", "--skip-quadratic-after", "100"
        )

        runs = {}
        for row in self.read_csv("results.csv"):
            runs.setdefault((row["algorithm"], row["size"], row["dataset_type"]), []).append(row)
        summary = self.read_csv("summary.csv")
        cells = [(row["algorithm"], row["size"], row["dataset_type"]) for row in summary]
        self.assertEqual(sorted(cells), sorted(runs))

        for cell, row in zip(cells, summary):
            group = runs[cell]
            if group[0]["status"] == "SKIPPED":
                self.assertEqual((row["repetitions"], row["status"], row["time_mean"]), ("0", "SKIPPED", "NA"))
                continue
            self.assertEqual((row["repetitions"], row["status"]), ("4", "OK"))
            times = [float(run["time"]) for run in group]
            for column, expected in (
                ("time_mean", statistics.fmean(times)),
                ("time_median", statistics.median(times)),
                ("time_stddev", statistics.pstdev(times)),
                ("time_min", min(times)),
                ("time_max", max(times)),
            ):
                # Both files round to twelve decimals.
                self.assertAlmostEqual(float(row[column]), expected, delta=2e-12, msg=(column, row))
            for counter in ("comparisons", "swaps", "movements"):
                total = sum(int(run[counter]) for run in group)
                self.assertEqual(int(row[f"average_{counter}"]), total // len(group), (counter, row))

    def test_results_mark_library_baselines(self):
        self.run_benchmark("--sizes", "10")

        with open(self.tmp / "results" / "results.csv", newline="") as file:
            flags = {row["algorithm"]: row["library_baseline"] for row in csv.DictReader(file)}

        self.assertEqual(flags["qsort"], "1")
        self.assertEqual(flags["std_stable_sort"], "1")
        self.assertEqual(flags["quick"], "0")

    def test_times_are_marked_as_free_of_counters_and_counters_are_still_reported(self):
        self.run_benchmark("--sizes", "100")

        with open(self.tmp / "results" / "results.csv", newline="") as file:
            rows = list(csv.DictReader(file))

        self.assertEqual({row["time_includes_counters"] for row in rows}, {"0"})
        radix = next(row for row in rows if row["algorithm"] == "radix")
        self.assertEqual((radix["comparisons"], radix["movements"]), ("0", "800"))  # 4 passes, 2 copies each

    def test_short_sorts_are_timed_in_batches(self):
        self.run_benchmark("--sizes", "100,999,1000", "--skip-quadratic-after", "999")

        with open(self.tmp / "results" / "results.csv", newline="") as file:
            rows = list(csv.DictReader(file))

        batches = {(row["size"], row["status"]): row["batch_size"] for row in rows}
        self.assertEqual(
            batches, {("100", "OK"): "40", ("999", "OK"): "4", ("1000", "OK"): "1", ("1000", "SKIPPED"): "NA"}
        )

    def test_times_of_batches_cover_many_clock_steps(self):
        self.run_benchmark("--sizes", "1,10,100", "--dataset", "all")

        with open(self.tmp / "results" / "results.csv", newline="") as file:
            for row in csv.DictReader(file):
                measured = float(row["time"]) * int(row["batch_size"])
                self.assertGreater(float(row["clock_step"]), 0)
                # The aim is 20 steps; one sort alone covers about 1 on Windows. The margin is for faster machines.
                self.assertGreaterEqual(measured, 5 * float(row["clock_step"]), row)

    def test_batches_do_not_change_the_counted_inputs(self):
        self.run_benchmark("--sizes", "100", "--repetitions", "3")

        with open(self.tmp / "results" / "results.csv", newline="") as file:
            insertion = [row for row in csv.DictReader(file) if row["algorithm"] == "insertion"]

        # Recorded before batches existed: later repetitions must still sort the same inputs.
        counters = [(row["comparisons"], row["swaps"], row["movements"]) for row in insertion[1:]]
        self.assertEqual(counters, [("2738", "0", "2842"), ("2817", "0", "2920")])

    def test_unwritable_results_exit_nonzero(self):
        (self.tmp / "results" / "results.csv").mkdir(parents=True)

        self.assertNotEqual(self.run_benchmark("--sizes", "10").returncode, 0)

    def test_result_file_that_cannot_be_opened_keeps_the_other_one(self):
        results = self.tmp / "results"
        # Opening a directory fails for another reason on Windows.
        cause = os.strerror(errno.EACCES if os.name == "nt" else errno.EISDIR)

        for blocked, other in (("summary.csv", "results.csv"), ("results.csv", "summary.csv")):
            for previous in ("previous results", None):
                with self.subTest(blocked=blocked, previous=previous):
                    shutil.rmtree(results, ignore_errors=True)
                    (results / blocked).mkdir(parents=True)
                    if previous:
                        (results / other).write_text(previous)

                    result = self.run_benchmark("--sizes", "10")

                    self.assertEqual(result.returncode, 1)
                    self.assertIn(f"results/{blocked}: {cause}", result.stderr)
                    if previous:
                        self.assertEqual((results / other).read_text(), previous)
                    else:
                        self.assertFalse((results / other).exists())

    @unittest.skipUnless(sys.platform == "linux", "needs an enforced address space limit")
    def test_allocation_failure_keeps_previous_results(self):
        def limit_memory():
            import resource

            resource.setrlimit(resource.RLIMIT_AS, (2**30, 2**30))

        if subprocess.run([BENCHMARK, "--help"], capture_output=True, preexec_fn=limit_memory, check=False).returncode:
            self.skipTest("the program cannot start with this limit (sanitizer build)")

        self.run_benchmark("--sizes", "10")
        before = (self.tmp / "results" / "results.csv").read_text()

        for args in (["--sizes", "10,2147483647"], ["--sizes", "10", "--repetitions", "2147483647"]):
            with self.subTest(args=args):
                result = self.run_benchmark(*args, preexec_fn=limit_memory, timeout=30)

                self.assertEqual(result.returncode, 1)
                self.assertIn("Failed to allocate", result.stderr)
                self.assertEqual((self.tmp / "results" / "results.csv").read_text(), before)

    def test_dataset_dump_holds_the_first_repetition(self):
        for directory, repetitions in (("one", "1"), ("two", "2")):
            self.run_benchmark("--sizes", "100", "--repetitions", repetitions, "--dump-dataset", directory)

        self.assertEqual(
            (self.tmp / "one" / "random_100.csv").read_text(),
            (self.tmp / "two" / "random_100.csv").read_text(),
        )

    def test_dataset_directory_that_cannot_be_created_keeps_previous_results(self):
        (self.tmp / "not_a_dir").write_text("")
        self.run_benchmark("--sizes", "10")
        before = (self.tmp / "results" / "results.csv").read_text()

        for directory, cause in (("not_a_dir", errno.ENOTDIR), ("missing/dump", errno.ENOENT)):
            with self.subTest(directory=directory):
                result = self.run_benchmark("--sizes", "10,20", "--dataset", "all", "--dump-dataset", directory)

                self.assertEqual(result.returncode, 1)
                # Once, not for every dataset and size.
                message = f"Failed to create output directory: {directory}: {os.strerror(cause)}\n"
                self.assertEqual(result.stderr, message)
                self.assertNotIn("Running", result.stdout)
                self.assertEqual((self.tmp / "results" / "results.csv").read_text(), before)

    def test_dataset_directory_may_exist_or_be_inside_the_results_directory(self):
        (self.tmp / "dumps").mkdir()

        for directory in ("dumps/", "results/dumps"):
            with self.subTest(directory=directory):
                result = self.run_benchmark("--sizes", "10", "--dump-dataset", directory)

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue((self.tmp / directory / "random_10.csv").is_file())

    def test_dataset_file_that_cannot_be_opened_names_the_cause(self):
        (self.tmp / "dump" / "random_10.csv").mkdir(parents=True)

        result = self.run_benchmark("--sizes", "10", "--dump-dataset", "dump")

        self.assertEqual(result.returncode, 1)
        cause = os.strerror(errno.EACCES if os.name == "nt" else errno.EISDIR)
        self.assertIn(f"dump/random_10.csv: {cause}", result.stderr)

    def result_files(self):
        return {path.name: path.read_text() for path in (self.tmp / "results").iterdir()}

    @unittest.skipUnless(os.path.exists("/dev/full"), "/dev/full is not available")
    def test_result_write_error_exits_nonzero_stops_and_keeps_previous_results(self):
        self.run_benchmark("--sizes", "10")
        before = self.result_files()

        for name in ("results.csv.part", "summary.csv.part"):
            with self.subTest(name=name):
                part = self.tmp / "results" / name
                part.unlink(missing_ok=True)  # left by the run before
                part.symlink_to("/dev/full")

                result = self.run_benchmark("--sizes", "10,20", "--dataset", "all")

                self.assertEqual(result.returncode, 1)
                self.assertIn("Failed to write results (n=10)", result.stderr)
                self.assertIn("previous results", result.stderr)
                self.assertEqual(result.stdout.count("Running"), 1, result.stdout)
                part.unlink()
                files = self.result_files()
                self.assertEqual({name: files.get(name) for name in before}, before)

    def test_run_that_is_stopped_keeps_previous_results(self):
        self.run_benchmark("--sizes", "10")
        before = self.result_files()

        process = subprocess.Popen(
            [BENCHMARK, "--dataset", "all", "--sizes", "10,10000", "--repetitions", "1000"],
            cwd=self.tmp,
            stdout=subprocess.DEVNULL,
        )
        try:
            # Until it has written the rows of the first size.
            deadline = time.monotonic() + 30
            while process.poll() is None and time.monotonic() < deadline:
                files = self.result_files()
                if any(text.count("\n") > 1 for name, text in files.items() if before.get(name) != text):
                    break
                time.sleep(0.01)
            self.assertIsNone(process.poll(), "the run ended before it could be stopped")
        finally:
            process.kill()
            process.wait()

        files = self.result_files()
        self.assertEqual({name: files.get(name) for name in before}, before)

        # What it left behind does not get into the next run.
        self.assertEqual(self.run_benchmark("--sizes", "20").returncode, 0)
        self.assertEqual({row["size"] for row in self.read_csv("results.csv")}, {"20"})
        self.assertEqual(sorted(self.result_files()), ["results.csv", "summary.csv"])

    def test_no_runnable_size_fails_and_keeps_previous_results(self):
        self.run_benchmark("--sizes", "10")
        before = (self.tmp / "results" / "results.csv").read_text()

        for args in (["--sizes", "1000", "--max-size", "100"], ["--mode", "quick", "--max-size", "50"]):
            with self.subTest(args=args):
                result = self.run_benchmark(*args)

                self.assertEqual(result.returncode, 1)
                self.assertIn("--max-size", result.stderr)
                self.assertNotIn("Experiments finished", result.stdout)
                self.assertEqual((self.tmp / "results" / "results.csv").read_text(), before)

    def test_help_prints_usage_to_stdout(self):
        for flag in ("--help", "-h"):
            with self.subTest(flag=flag):
                result = self.run_benchmark(flag)

                self.assertEqual(result.returncode, 0)
                self.assertTrue(result.stdout.startswith("Usage: "), result.stdout)
                self.assertEqual(result.stderr, "")
                self.assertEqual(list(self.tmp.iterdir()), [])

    def assert_rejected(self, args, *expected):
        """The first line of stderr has every expected text, the usage follows and nothing runs."""
        result = self.run_benchmark(*args)
        first_line, _, rest = result.stderr.partition("\n")

        self.assertEqual(result.returncode, 1)
        for text in expected:
            self.assertIn(text, first_line)
        self.assertTrue(rest.startswith("Usage: "), result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_unknown_argument_is_named(self):
        self.assert_rejected(["--bogus"], "--bogus")

    def test_missing_value_names_the_argument(self):
        for argument in (
            "--mode",
            "--seed",
            "--repetitions",
            "--max-size",
            "--skip-quadratic-after",
            "--dataset",
            "--dump-dataset",
            "--sizes",
            "--algorithms",
        ):
            with self.subTest(argument=argument):
                self.assert_rejected([argument], "Missing value", argument)

    def test_invalid_value_is_named(self):
        for argument, value in (
            ("--mode", "slow"),
            ("--dataset", "unknown"),
            ("--seed", "abc"),
            ("--seed", ""),
            ("--seed", "1x"),
            ("--repetitions", "0"),
            ("--max-size", "0"),
            ("--skip-quadratic-after", "1.5"),
            ("--sizes", "0"),
            ("--sizes", "10;20"),
            ("--dump-dataset", ""),
            ("--dump-dataset", "--help"),
            ("--dump-dataset", "-dir"),
        ):
            with self.subTest(argument=argument, value=value):
                self.assert_rejected([argument, value], f"{argument}: '{value}'")

    def test_numbers_out_of_range_or_not_plain_digits_are_rejected(self):
        uint32_overflow = "4294967296"
        int_overflow = "2147483648"
        overflows = {
            "--seed": uint32_overflow,
            "--repetitions": int_overflow,
            "--max-size": int_overflow,
            "--skip-quadratic-after": int_overflow,
            "--sizes": int_overflow,
        }

        for argument, overflow in overflows.items():
            # 99999999999 saturates a 32-bit long; the longer ones overflow or wrap a 64-bit one.
            for value in (
                overflow,
                "99999999999",
                "99999999999999999999",
                "-18446744073709551615",
                "-1",
                "+1",
                " 1",
                "\t1",
            ):
                with self.subTest(argument=argument, value=value):
                    self.assert_rejected([argument, value], argument, value)

    def test_largest_seed_is_accepted(self):
        result = self.run_benchmark("--sizes", "10", "--seed", "4294967295")

        self.assertEqual(result.returncode, 0)
        self.assertIn("Seed: 4294967295", result.stdout)

    def test_malformed_size_lists_are_rejected(self):
        for value in ("100,", ",100", "100,,200", "100, 200", "100,-1", "100,99999999999"):
            with self.subTest(value=value):
                self.assert_rejected(["--sizes", value], f"--sizes: '{value}'")

    def test_repeated_size_is_rejected(self):
        self.assert_rejected(["--sizes", "50,50"], "--sizes: '50,50'", "50 is repeated")
        self.assert_rejected(["--sizes", "10,20,010"], "--sizes: '10,20,010'", "10 is repeated")

    def test_unusable_algorithm_lists_are_rejected(self):
        for value, unknown in (
            ("bogosort", "bogosort"),
            ("quick,bogosort,heap", "bogosort"),
            ("Quick", "Quick"),
            ("quic", "quic"),
            ("quick_", "quick_"),
            ("quick, heap", " heap"),
            ("all", "all"),
            ("", ""),
            ("quick,", ""),
            (",quick", ""),
            ("quick,,heap", ""),
        ):
            with self.subTest(value=value):
                self.assert_rejected(
                    ["--algorithms", value], f"--algorithms: '{value}'", f"unknown algorithm '{unknown}'"
                )
        self.assert_rejected(["--algorithms", "heap,quick,heap"], "--algorithms: 'heap,quick,heap'", "heap is repeated")

    # 241 characters of path text for a directory named "dumps": with "/random_10.csv" it
    # fills the 256-byte buffer, with "/reversed_10.csv" it does not fit.
    LONG_DUMP_DIRECTORY = "./" * 118 + "dumps"

    def test_dataset_dump_path_that_does_not_fit_exits_nonzero(self):
        result = self.run_benchmark(
            "--sizes", "10", "--dataset", "reversed", "--dump-dataset", self.LONG_DUMP_DIRECTORY
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn(f"too long: {self.LONG_DUMP_DIRECTORY}", result.stderr)
        self.assertFalse((self.tmp / "dumps").exists())
        self.assertFalse((self.tmp / "results" / "results.csv").exists())

    @unittest.skipIf(os.name == "nt", "Windows applies MAX_PATH before it collapses './'")
    def test_longest_dataset_dump_path_is_written(self):
        result = self.run_benchmark("--sizes", "10", "--dataset", "random", "--dump-dataset", self.LONG_DUMP_DIRECTORY)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([path.name for path in (self.tmp / "dumps").iterdir()], ["random_10.csv"])

    @unittest.skipUnless(os.path.exists("/dev/full"), "/dev/full is not available")
    def test_dataset_dump_write_error_exits_nonzero(self):
        # The small file only fails when it is closed, the large one while it is written.
        for size in ("10", "5000"):
            with self.subTest(size=size):
                dump = self.tmp / "dump" / f"random_{size}.csv"
                dump.parent.mkdir(exist_ok=True)
                dump.symlink_to("/dev/full")

                result = self.run_benchmark("--sizes", size, "--dump-dataset", "dump")

                self.assertEqual(result.returncode, 1)
                self.assertIn(f"dump/random_{size}.csv", result.stderr)

    def test_dataset_dump_directory_may_start_with_a_dash_after_dot_slash(self):
        result = self.run_benchmark("--sizes", "10", "--dump-dataset", "./-dir")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.tmp / "-dir" / "random_10.csv").is_file())

    def test_directory_error_does_not_blame_the_results_directory(self):
        result = self.run_benchmark("--sizes", "10", "--dump-dataset", "missing/dump")

        self.assertEqual(result.returncode, 1)
        self.assertIn("directory: missing/dump", result.stderr)
        self.assertNotIn("results directory", result.stderr)


if __name__ == "__main__":
    unittest.main()
