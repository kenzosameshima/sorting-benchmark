"""End-to-end tests of the benchmark command line (binary path in SB_BENCHMARK)."""

import csv
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

BENCHMARK = os.environ.get("SB_BENCHMARK")


@unittest.skipUnless(BENCHMARK, "SB_BENCHMARK is not set")
class BenchmarkCliTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def run_benchmark(self, *args):
        return subprocess.run(
            [BENCHMARK, "--seed", "42", "--repetitions", "1", *args],
            cwd=self.tmp,
            capture_output=True,
            text=True,
            check=False,
        )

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

    def test_results_mark_library_baselines(self):
        self.run_benchmark("--sizes", "10")

        with open(self.tmp / "results" / "results.csv", newline="") as file:
            flags = {row["algorithm"]: row["library_baseline"] for row in csv.DictReader(file)}

        self.assertEqual(flags["qsort"], "1")
        self.assertEqual(flags["std_stable_sort"], "1")
        self.assertEqual(flags["quick"], "0")

    def test_unwritable_results_exit_nonzero(self):
        (self.tmp / "results" / "results.csv").mkdir(parents=True)

        self.assertNotEqual(self.run_benchmark("--sizes", "10").returncode, 0)

    def test_unwritable_dataset_dump_exits_nonzero(self):
        (self.tmp / "not_a_dir").write_text("")

        result = self.run_benchmark("--sizes", "10", "--dump-dataset", "not_a_dir")

        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
