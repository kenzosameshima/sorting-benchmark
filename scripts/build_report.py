"""Build a self-contained, interactive HTML report from one or more benchmark runs.

    python scripts/build_report.py runs/windows-... runs/wsl-...  -o report.html
    python scripts/build_report.py results/results.csv                # bare CSV also works

Each input is a run directory produced by scripts/run_suite.py (run_info.json and
results/results.csv, or process-N/results/results.csv for each of several processes),
a results/ directory, or a results.csv file.

Statistics are recomputed from the per-repetition results.csv, not taken from
summary.csv, whose stddev is a population estimate. Intervals of a run with at least
three processes come from the variation between processes.

Only the Python standard library is required. The HTML has no external assets.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import random
import re
import statistics
import sys
from pathlib import Path
from typing import Any, Callable, Iterator

SCRIPT_DIR = Path(__file__).resolve().parent
TEMPLATE = SCRIPT_DIR / "report_template.html"

ALGORITHM_ORDER = [
    "bubble",
    "selection",
    "insertion",
    "quick",
    "quick_naive",
    "merge",
    "heap",
    "radix",
    "shell",
    "qsort",
    "std_sort",
    "std_stable_sort",
]
# Library baselines: their counters depend on the platform libc/libstdc++, so they are
# excluded from the cross-platform counter-equality check (timings are still compared).
# results.csv marks them in its library_baseline column; this set is only for CSVs
# written before that column existed.
LEGACY_LIBRARY_BASELINES = {"qsort", "std_sort", "std_stable_sort"}
DATASET_ORDER = [
    "random",
    "sorted",
    "reversed",
    "nearly_sorted",
    "few_unique",
    "organ_pipe",
    "sawtooth",
    "zipf",
    "wide_range",
]
REQUIRED_COLUMNS = (
    "algorithm",
    "size",
    "rep",
    "seed",
    "dataset_type",
    "compiler",
    "flags",
    "status",
    "time",
    "comparisons",
    "swaps",
    "movements",
)
# run_info.json: sections that must be objects, and the type of every field the report shows.
# A null field counts as unknown.
INFO_SECTIONS = ("system", "compiler", "cxx_compiler", "cmake", "git", "pinning")
INFO_FIELDS: dict[str, tuple[Any, tuple[str, ...]]] = {
    "a string": (
        str,
        (
            "label",
            "display_name",
            "priority",
            "started_at",
            "system.cpu_model",
            "system.os",
            "compiler.banner",
            "compiler.target",
            "cmake.build_type",
            "cmake.generator",
            "pinning.reason",
            "git.commit",
        ),
    ),
    "a number": (
        (int, float),
        ("duration_seconds", "exit_code", "system.logical_cpus", "system.memory_bytes", "pinning.cpu", "processes"),
    ),
    "true or false": (bool, ("system.is_wsl", "git.dirty", "skip_build")),
}
BOOTSTRAP_ROUNDS = 1000
CV_WARN = 0.10  # coefficient of variation above which a cell is flagged noisy
FIRST_REP_WARN = 1.30  # rep1 / median(rest) above which a cold start is flagged
MIN_REPS_WARN = 10
MIN_PROCESSES = 3  # per run, to estimate how much processes differ
MIN_EFFECT = 0.05  # smaller time differences between runs are never called a difference
SPEED_WARN = 0.10  # speed range between the processes of a run above which a machine change is flagged
MIN_CLOCK_STEPS = 20  # a time that covers fewer steps of the clock is flagged: one step is then over 5% of it
# The benchmark writes times with twelve decimals. Values outside this range are corrupt and could overflow a ratio.
MIN_SECONDS, MAX_SECONDS = 1e-12, 1e9
COUNTERS = ("comparisons", "swaps", "movements")
MAX_EXAMPLES = 5  # differences spelled out per counter check


# ---------------------------------------------------------------------------
# statistics
# ---------------------------------------------------------------------------
# fmt: off
_T975 = [  # ten degrees of freedom per row, kept as a table
    12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228,
    2.201, 2.179, 2.160, 2.145, 2.131, 2.120, 2.110, 2.101, 2.093, 2.086,
    2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042,
]
# fmt: on


def t_critical(df: int) -> float:
    """Two-sided 95% Student t critical value (table up to 30, then a tight approximation)."""
    if df < 1:
        return float("nan")
    if df <= len(_T975):
        return _T975[df - 1]
    return 1.96 + 2.4 / df


def percentile(sorted_values: list[float], q: float) -> float:
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = q * (len(sorted_values) - 1)
    low = math.floor(position)
    high = min(low + 1, len(sorted_values) - 1)
    return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * (position - low)


def describe(values: list[float]) -> dict[str, float | int | None]:
    n = len(values)
    ordered = sorted(values)
    mean = statistics.fmean(values)
    sd = statistics.stdev(values) if n > 1 else None
    ci95 = t_critical(n - 1) * sd / math.sqrt(n) if sd is not None else None
    return {
        "n": n,
        "mean": mean,
        "median": statistics.median(ordered),
        "sd": sd,
        "cv": (sd / mean) if sd is not None and mean > 0 else None,
        "ci95": ci95,
        "min": ordered[0],
        "max": ordered[-1],
        "q1": percentile(ordered, 0.25),
        "q3": percentile(ordered, 0.75),
    }


def geometric_mean_ci(values: list[float]) -> tuple[float, float, float] | None:
    """(geometric mean, low, high) of one positive value per process: a 95% t interval on the logarithms."""
    if len(values) < MIN_PROCESSES:
        return None
    logs = [math.log(value) for value in values]
    center = statistics.fmean(logs)
    half = t_critical(len(logs) - 1) * statistics.stdev(logs) / math.sqrt(len(logs))
    return math.exp(center), math.exp(center - half), math.exp(center + half)


def ratio_ci(a: list[float], b: list[float]) -> tuple[float, float] | None:
    """95% interval of b/a from one median per process: Welch's t on the logarithms.

    Repetitions of one process share its memory layout and machine state, so they say nothing about
    how much another process would differ. Only the variation between processes measures that.
    """
    if min(len(a), len(b)) < MIN_PROCESSES:
        return None
    logs_a, logs_b = [math.log(v) for v in a], [math.log(v) for v in b]
    center = statistics.fmean(logs_b) - statistics.fmean(logs_a)
    error_a, error_b = statistics.variance(logs_a) / len(a), statistics.variance(logs_b) / len(b)
    error = error_a + error_b
    if error == 0:
        return math.exp(center), math.exp(center)
    freedom = error**2 / (error_a**2 / (len(a) - 1) + error_b**2 / (len(b) - 1))
    half = t_critical(math.floor(freedom + 1e-9)) * math.sqrt(error)
    return math.exp(center - half), math.exp(center + half)


def bootstrap_paired_ci(ratios: list[float], rng: random.Random) -> tuple[float, float] | None:
    """95% CI of the median of paired per-repetition ratios."""
    if len(ratios) < 5:
        return None
    medians = sorted(statistics.median(rng.choices(ratios, k=len(ratios))) for _ in range(BOOTSTRAP_ROUNDS))
    return percentile(medians, 0.025), percentile(medians, 0.975)


# ---------------------------------------------------------------------------
# loading
# ---------------------------------------------------------------------------
def find_run_files(path: Path) -> tuple[list[Path], Path | None]:
    """Return (one results.csv per process, run_info.json or None) for a run directory or CSV path."""
    processes = [p for p in path.glob("process-*/results/results.csv") if re.fullmatch("[0-9]+", p.parts[-3][8:])]
    if processes:
        if (path / "results" / "results.csv").exists():
            raise SystemExit(f"error: {path} holds both results/ and process-N/ results: remove the outdated ones")
        info = path / "run_info.json"
        return sorted(processes, key=lambda p: int(p.parts[-3][8:])), info if info.exists() else None
    if path.is_file():
        results = path
        base = path.parent.parent if path.parent.name == "results" else path.parent
    else:
        results = path / "results" / "results.csv"
        base = path
        if not results.exists():
            results = path / "results.csv"
            base = path.parent if path.name == "results" else path
    if not results.exists():
        raise SystemExit(f"error: no results.csv found for {path}")
    info = next((c for c in (base / "run_info.json", results.parent / "run_info.json") if c.exists()), None)
    return [results], info


def load_info(path: Path) -> dict[str, Any]:
    """Read run_info.json. Sections that are null are dropped, so callers see them as absent."""

    def finite(text: str) -> float:
        value = float(text)
        if not math.isfinite(value):
            raise ValueError(f"{text} is not a finite number")
        return value

    try:
        info = json.loads(path.read_text(encoding="utf-8-sig"), parse_constant=finite, parse_float=finite)
    except (OSError, ValueError, RecursionError) as exc:
        raise SystemExit(f"error: {path}: not valid JSON: {exc}") from None
    if not isinstance(info, dict):
        raise SystemExit(f"error: {path}: expected a JSON object")
    for section in INFO_SECTIONS:
        if info.get(section, {}) is None:
            del info[section]
        elif not isinstance(info.get(section, {}), dict):
            raise SystemExit(f"error: {path}: {section} must be an object")
    for section in ("compiler", "cxx_compiler"):
        info.get(section, {}).pop("path", None)  # older files have it, and it can hold the user name
    for expected, (types, fields) in INFO_FIELDS.items():
        for field in fields:
            section, _, name = field.rpartition(".")
            value = (info.get(section, {}) if section else info).get(name)
            # bool is a subclass of int, but true is not a number here.
            if value is not None and (not isinstance(value, types) or (isinstance(value, bool) and types is not bool)):
                raise SystemExit(f"error: {path}: {field} must be {expected}")
    arguments = info.get("benchmark_args")
    if arguments is not None and not (isinstance(arguments, list) and all(isinstance(a, str) for a in arguments)):
        raise SystemExit(f"error: {path}: benchmark_args must be a list of strings")
    power = info.get("system", {}).get("power")
    if power is not None and not (isinstance(power, dict) and all(isinstance(v, str) for v in power.values())):
        raise SystemExit(f"error: {path}: system.power must be an object of strings")
    return info


def parse_field(record: dict[str, Any], column: str, parse: Callable[[str], Any], limit: float) -> Any:
    """Convert a CSV field to a number in [0, limit); raises ValueError naming the column."""
    try:
        value = parse(record[column])
    except ValueError:
        value = -1
    if not 0 <= value < limit:  # also false for NaN
        raise ValueError(f"invalid {column} {record[column]!r}")
    return value


def read_rows(path: Path) -> Iterator[tuple[int, dict[str, Any]]]:
    """Yield (line number, record) with checked, converted fields; any defect ends in a one-line error."""
    line = 1
    try:
        with path.open(newline="", encoding="utf-8-sig") as handle:  # spreadsheets add a byte order mark
            reader = csv.DictReader(handle)
            missing = [column for column in REQUIRED_COLUMNS if column not in (reader.fieldnames or ())]
            if missing:
                raise ValueError(f"missing column(s): {', '.join(missing)}")
            for record in reader:
                line = reader.line_num
                if any(record[column] is None for column in reader.fieldnames or ()):
                    raise ValueError("incomplete row")
                for column in ("algorithm", "dataset_type"):
                    if not record[column] or "|" in record[column]:  # "|" separates the parts of a cell id
                        raise ValueError(f"invalid {column} {record[column]!r}")
                if record["status"] not in ("OK", "SKIPPED", "INVALID"):
                    raise ValueError(f"invalid status {record['status']!r}")
                for column in ("size", "rep"):
                    record[column] = parse_field(record, column, int, 2**31)
                if record["status"] == "OK":
                    record["time"] = parse_field(record, "time", float, MAX_SECONDS)
                    if 0 < record["time"] < MIN_SECONDS:
                        raise ValueError(f"invalid time {record['time']!r}")
                    # Earlier versions timed one sort at a time and did not record the clock step.
                    for column, parse, limit in (("batch_size", int, 2**31), ("clock_step", float, MAX_SECONDS)):
                        text = record.get(column)
                        record[column] = parse_field(record, column, parse, limit) if text is not None else None
                        if text is not None and record[column] < MIN_SECONDS:  # 0, or a step that overflows a ratio
                            raise ValueError(f"invalid {column} {text!r}")
                    for column in ("comparisons", "swaps", "movements"):
                        record[column] = parse_field(record, column, int, 2**64)
                yield line, record
    except (OSError, ValueError, csv.Error) as exc:
        raise SystemExit(f"error: {path}:{line}: {exc}") from None


def without_paths(flags: str) -> str:
    """The flags column with PATH for each path, as CMakeLists.txt writes it now; older files hold the user's paths."""
    return re.sub(r"(?:[A-Za-z]:(?=[/_])|/).*?(?=_-|[=,]|$)", "PATH", flags)


def directory_name(directory: Path) -> str:
    """The name of a run's directory, not counting a results/ directory inside it."""
    for candidate in (directory, directory.resolve()):  # "." and "results" do not name it
        if candidate.name == "results":
            candidate = candidate.parent
        if os.path.realpath(candidate) == os.path.realpath(os.path.expanduser("~")):
            return "results"  # the name of the home directory is the user's
        if candidate.name not in ("", ".."):
            return candidate.name
    return ""


def load_run(path: Path) -> dict[str, Any]:
    results_paths, info_path = find_run_files(path)
    info = load_info(info_path) if info_path else {}

    # cell -> process -> repetition -> measurements
    rows: dict[tuple[str, str, int], dict[int, dict[int, dict[str, Any]]]] = {}
    skipped: dict[tuple[str, str, int], int] = {}
    invalid: dict[tuple[str, str, int], int] = {}
    meta = {"seed": None, "compiler": None, "flags": None}
    library_baselines: set[str] = set()
    timed_counters = False
    seen: set[tuple[str, str, int, int, int]] = set()
    records = ((i, p, line, record) for i, p in enumerate(results_paths) for line, record in read_rows(p))
    for process, results_path, line, record in records:
        key = (record["algorithm"], record["dataset_type"], record["size"])
        if (*key, process, record["rep"]) in seen:
            raise SystemExit(f"error: {results_path}:{line}: duplicate row for {cell_id(*key)} rep {record['rep']}")
        seen.add((*key, process, record["rep"]))
        meta = {name: value or record[name] for name, value in meta.items()}
        meta["flags"] = without_paths(meta["flags"])
        flag = record.get("library_baseline")
        if flag == "1" or (flag is None and record["algorithm"] in LEGACY_LIBRARY_BASELINES):
            library_baselines.add(record["algorithm"])
        if record["status"] == "OK":
            timed_counters |= record.get("time_includes_counters") != "0"  # earlier versions lack the column
            rows.setdefault(key, {}).setdefault(process, {})[record["rep"]] = {
                name: record[name] for name in ("time", "comparisons", "swaps", "movements", "batch_size", "clock_step")
            }
        elif record["status"] == "INVALID":
            invalid[key] = invalid.get(key, 0) + 1
        else:
            skipped[key] = skipped.get(key, 0) + 1

    if info_path:
        label = info.get("label") or (
            path.parent.name if path.is_file() and path.parent.name != "results" else path.name
        )
    else:
        label = directory_name(path.parent if path.is_file() else path)
    label = label or str(path)  # a relative path or a root may have no directory name
    name = info.get("display_name") or label
    return {
        "path": str(path),
        "label": label,
        "name": name,
        "info": info,
        "meta": meta,
        "rows": rows,
        "processes": len(results_paths),
        "process_numbers": [int(p.parts[-3][8:]) if len(results_paths) > 1 else 1 for p in results_paths],
        "timed_counters": timed_counters,
        "skipped": skipped,
        "invalid": invalid,
        "library_baselines": library_baselines,
    }


# ---------------------------------------------------------------------------
# aggregation
# ---------------------------------------------------------------------------
def cell_id(algorithm: str, dataset: str, size: int) -> str:
    return f"{algorithm}|{dataset}|{size}"


def sort_key(item: str, order: list[str]) -> tuple[int, str]:
    return (order.index(item) if item in order else len(order), item)


def measured_reps(run: dict[str, Any], key: tuple[str, str, int]) -> set[int]:
    """Repetitions of a cell that any process of the run measured."""
    return set().union(*run["rows"].get(key, {}).values())


def counter_values(processes: dict[int, dict[int, dict[str, Any]]], rep: int) -> set[tuple[int, ...]]:
    """Every distinct set of counters that the processes of a run recorded for one repetition."""
    return {tuple(reps[rep][name] for name in COUNTERS) for reps in processes.values() if rep in reps}


def counter_divergence(run: dict[str, Any]) -> list[str]:
    """Repetitions whose counters differ between processes of one run, which sorted the same input."""
    found = []
    for key, processes in sorted(run["rows"].items()):
        if key[0] in run["library_baselines"]:
            continue
        for rep in sorted(measured_reps(run, key)):
            counters = counter_values(processes, rep)
            if len(counters) > 1:
                found.append(f"{cell_id(*key)} rep {rep}: " + " vs ".join(map(str, sorted(counters))))
    return found


def process_gaps(run: dict[str, Any]) -> list[str]:
    """Repetitions that some process of the run lacks although another measured them."""
    found = []
    for key, processes in sorted(run["rows"].items()):
        if key in run["invalid"]:
            continue  # reported as INVALID
        for process in range(run["processes"]):
            lacking = sorted(measured_reps(run, key) - set(processes.get(process, ())))
            if lacking:
                reps = ", ".join(map(str, lacking))
                found.append(
                    f"{cell_id(*key)}: repetitions {reps} missing from process {run['process_numbers'][process]}"
                )
    return found


def speed_range(cells: dict[str, dict[str, Any]], process_count: int) -> float:
    """How much slower the slowest process of a run was than its fastest, over all cells."""
    speeds: list[list[float]] = [[] for _ in range(process_count)]
    for cell in cells.values():
        medians = list(cell["_medians"].values())
        if len(medians) == process_count and min(medians) > 0:
            typical = statistics.median(medians)
            for process, median in cell["_medians"].items():
                speeds[process].append(median / typical)
    if process_count < 2 or not speeds[0]:
        return 0.0
    overall = [statistics.median(speed) for speed in speeds]
    return max(overall) / min(overall) - 1


def clock_steps(measured: list[dict[str, Any]]) -> float | None:
    """How many steps of the clock a typical measurement covers, or None if the run did not record it."""
    if any(m["clock_step"] is None or m["batch_size"] is None for m in measured):
        return None
    return statistics.median(m["time"] * m["batch_size"] / m["clock_step"] for m in measured)


def aggregate_run(run: dict[str, Any], baseline: str, rng: random.Random) -> dict[str, dict[str, Any]]:
    cells: dict[str, dict[str, Any]] = {}
    for (algorithm, dataset, size), processes in run["rows"].items():
        key = (algorithm, dataset, size)
        measured = [reps[r] for reps in processes.values() for r in sorted(reps)]
        stats = describe([m["time"] for m in measured])
        if len(processes) >= MIN_PROCESSES:
            means = describe([statistics.fmean(m["time"] for m in reps.values()) for reps in processes.values()])
            stats["ci95"] = means["ci95"]
        first_ratios = []
        for reps in processes.values():
            first, *others = (reps[r]["time"] for r in sorted(reps))
            if len(others) >= 2 and statistics.median(others) > 0:
                first_ratios.append(first / statistics.median(others))
        cell: dict[str, Any] = {
            "algorithm": algorithm,
            "dataset": dataset,
            "size": size,
            **stats,
            "processes": len(processes),
            "first_ratio": statistics.median(first_ratios) if first_ratios else None,
            "clock_steps": clock_steps(measured),
            "batch_sizes": sorted({m["batch_size"] or 1 for m in measured}),
            "skipped": run["skipped"].get(key, 0),
            "invalid": run["invalid"].get(key, 0),
        }
        for name in COUNTERS:
            series = [m[name] for m in measured]
            cell[name] = statistics.fmean(series)
            cell[name + "_constant"] = min(series) == max(series)
        cell["_times"] = {(p, r): m["time"] for p, reps_of in processes.items() for r, m in reps_of.items()}
        cell["_medians"] = {
            p: statistics.median(m["time"] for m in reps_of.values()) for p, reps_of in processes.items()
        }
        cell["_counters"] = {r: counter_values(processes, r) for r in measured_reps(run, key)}
        cells[cell_id(algorithm, dataset, size)] = cell

    # paired ratio versus the baseline algorithm (same dataset copy in every repetition)
    for cell in cells.values():
        base = cells.get(cell_id(baseline, cell["dataset"], cell["size"]))
        cell["vs_baseline"] = None
        if base is None:
            continue
        by_process: dict[int, list[float]] = {}
        for (process, rep), time in cell["_times"].items():
            base_time = base["_times"].get((process, rep), 0)
            if base_time > 0:
                by_process.setdefault(process, []).append(time / base_time)
        if not by_process:
            continue
        ratios = [ratio for group in by_process.values() for ratio in group]
        medians = [statistics.median(group) for group in by_process.values()]
        estimate = geometric_mean_ci(medians) if min(medians) > 0 else None
        if estimate is None and run["processes"] >= MIN_PROCESSES:
            estimate = (statistics.median(ratios), None, None)
        elif estimate is None:
            # Too few processes: this interval only covers the variation between repetitions.
            ci = bootstrap_paired_ci(ratios, rng) if cell is not base else (1.0, 1.0)
            estimate = (statistics.median(ratios), *(ci or (None, None)))
        cell["vs_baseline"] = dict(zip(("ratio", "lo", "hi"), estimate))
    return cells


def compare_runs(
    cells_a: dict[str, dict[str, Any]],
    cells_b: dict[str, dict[str, Any]],
    library_baselines: set[str],
) -> dict[str, Any]:
    """Ratio of B over A (typical process median) per shared cell, plus exact counter agreement."""
    ratios: dict[str, Any] = {}
    compared = mismatches = 0
    examples: list[str] = []
    for key in sorted(set(cells_a) & set(cells_b)):
        a, b = cells_a[key], cells_b[key]
        medians_a, medians_b = list(a["_medians"].values()), list(b["_medians"].values())
        ratio = ci = None
        if min(medians_a + medians_b) > 0:  # a timer too coarse for the cell records zeros
            ratio = statistics.geometric_mean(medians_b) / statistics.geometric_mean(medians_a)
            ci = ratio_ci(medians_a, medians_b)
        excludes_one = ci is not None and (ci[0] > 1.0 or ci[1] < 1.0)
        shared = sorted(set(a["_counters"]) & set(b["_counters"]))
        if key.split("|", 1)[0] in library_baselines:
            shared = []
        # A run whose own processes disagree cannot match another one.
        bad = [r for r in shared if len(a["_counters"][r] | b["_counters"][r]) > 1]
        equal = not bad if shared else None
        compared += len(shared)
        mismatches += len(bad)
        if bad and len(examples) < MAX_EXAMPLES:
            sides = (" or ".join(map(str, sorted(cell["_counters"][bad[0]]))) for cell in (a, b))
            examples.append(f"{key} rep {bad[0]}: " + " vs ".join(sides))
        ratios[key] = {
            "ratio": ratio,
            "lo": ci[0] if ci else None,
            "hi": ci[1] if ci else None,
            "different": bool(excludes_one and abs(math.log(ratio)) >= math.log(1 + MIN_EFFECT)),
            "counters_equal": equal,
        }
    return {"cells": ratios, "counter_rows_compared": compared, "counter_mismatches": mismatches, "examples": examples}


def compare_coverage(a: dict[str, Any], b: dict[str, Any], library_baselines: set[str]) -> tuple[list[str], list[str]]:
    """Return (ids of cells in only one run, one note per shared cell whose repetitions differ).

    A cell measured in one run and skipped in the other is in only one run; a cell skipped in both is not
    missing. Library baselines are left out, as in the counter check.
    """
    missing, notes = [], []
    known_a, known_b = (set(run["rows"]) | set(run["skipped"]) | set(run["invalid"]) for run in (a, b))
    for key in sorted(known_a | known_b):
        if key[0] in library_baselines:
            continue
        reps_a, reps_b = measured_reps(a, key), measured_reps(b, key)
        if key not in known_a or key not in known_b or bool(reps_a) != bool(reps_b):
            missing.append(cell_id(*key))
        elif reps_a != reps_b:
            reps = ", ".join(str(rep) for rep in sorted(reps_a ^ reps_b))
            invalid = " and ".join(run["name"] for run in (a, b) if key in run["invalid"])
            notes.append(
                f"{cell_id(*key)}: repetitions {reps} in only one run" + (f" (INVALID in {invalid})" if invalid else "")
            )
    return missing, notes


def run_warnings(run: dict[str, Any], cells: dict[str, dict[str, Any]]) -> list[str]:
    info, notes = run["info"], []
    if not info:
        notes.append("No run_info.json: environment metadata unavailable (CPU, OS, compiler, pinning).")
    if info.get("skip_build"):
        notes.append("Run with --skip-build: the program may be built from other code than the recorded commit.")
    elif info.get("git", {}).get("dirty"):
        notes.append("Built from a working tree with uncommitted changes.")
    if info and info.get("pinning", {}).get("cpu") is None:
        notes.append("Process was not pinned to a CPU: scheduler migrations add noise.")
    if info.get("system", {}).get("is_wsl"):
        notes.append("WSL2 guest: runs inside a VM; clocks and CPU frequency are controlled by the Windows host.")
    if info.get("processes") not in (None, run["processes"]):
        notes.append(f"{run['processes']} process(es) have results, but run_info.json records {info['processes']}.")
    if run["processes"] < MIN_PROCESSES:
        notes.append(
            f"Measured in {run['processes']} process(es): at least {MIN_PROCESSES} are needed to tell a time "
            "difference from noise."
        )
    change = speed_range(cells, run["processes"])
    if change > SPEED_WARN:
        notes.append(
            f"Machine speed changed by {change:.0%} between processes of this run (load, heat or power management)."
        )
    if run["timed_counters"]:
        notes.append("Times include the operation counters: this run was made by an earlier version.")
    if any(len(cell["batch_sizes"]) > 1 for cell in cells.values()):
        notes.append(
            "Processes of this run timed small inputs in batches of different sizes: do not mix their results."
        )
    if info.get("exit_code") not in (None, 0):
        notes.append(f"Benchmark exited with code {info['exit_code']}.")
    if not cells:
        notes.append("No measured repetitions.")
    low = sorted({c["n"] for c in cells.values() if c["n"] < MIN_REPS_WARN})
    if low:
        notes.append(f"Some cells have fewer than {MIN_REPS_WARN} repetitions (min {low[0]}): CIs are wide.")
    invalid = sum(run["invalid"].values())
    if invalid:
        notes.append(f"{invalid} repetition(s) failed validation (INVALID) and were excluded.")
    return notes


# ---------------------------------------------------------------------------
# output
# ---------------------------------------------------------------------------
def public_cell(cell: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in cell.items() if not k.startswith("_")}


def unique_names(runs: list[dict[str, Any]]) -> None:
    seen: dict[str, int] = {}
    for run in runs:
        seen[run["name"]] = seen.get(run["name"], 0) + 1
    for run in runs:
        if seen[run["name"]] > 1 and run["info"]:  # without run_info.json the name is the label
            run["name"] = f"{run['name']} ({run['label']})"
    taken: set[str] = set()
    for run in runs:
        name, number = run["name"], 1
        while name in taken:
            number += 1
            name = f"{run['name']} #{number}"
        run["name"] = name
        taken.add(name)


def build_payload(runs: list[dict[str, Any]], baseline: str, title: str) -> dict[str, Any]:
    rng = random.Random(20260921)  # deterministic bootstrap => reproducible report
    unique_names(runs)
    aggregated = [aggregate_run(run, baseline, rng) for run in runs]

    # After an INVALID repetition the benchmark marks the rest of the cell SKIPPED: that is not a skipped cell.
    skipped_cells = [
        {key: n for key, n in run["skipped"].items() if key not in run["rows"] and key not in run["invalid"]}
        for run in runs
    ]
    listed = {key for run in runs for key in (*run["rows"], *run["invalid"])}.union(*skipped_cells)
    algorithms = sorted({key[0] for key in listed}, key=lambda a: sort_key(a, ALGORITHM_ORDER))
    datasets = sorted({key[1] for key in listed}, key=lambda d: sort_key(d, DATASET_ORDER))
    sizes = sorted({key[2] for key in listed})

    cross: dict[str, Any] = {}
    counter_checks = []
    for i in range(len(runs)):
        for j in range(len(runs)):
            if i == j:
                continue
            library_baselines = runs[i]["library_baselines"] | runs[j]["library_baselines"]
            result = compare_runs(aggregated[i], aggregated[j], library_baselines)
            cross[f"{i}>{j}"] = result["cells"]
            if i < j:
                missing, rep_notes = compare_coverage(runs[i], runs[j], library_baselines)
                if result["counter_mismatches"]:
                    status = "MISMATCH"
                elif missing or rep_notes or not result["counter_rows_compared"]:
                    status = "INCOMPLETE"
                else:
                    status = "OK"
                counter_checks.append(
                    {
                        "a": i,
                        "b": j,
                        "status": status,
                        "compared": result["counter_rows_compared"],
                        "mismatches": result["counter_mismatches"],
                        "missing": missing,
                        "examples": result["examples"] + rep_notes[:MAX_EXAMPLES],
                    }
                )

    global_warnings: list[str] = []
    if len(runs) > 1:
        seeds = {r["meta"]["seed"] for r in runs}
        if len(seeds) > 1:
            global_warnings.append(
                f"Runs used different seeds ({', '.join(sorted(str(s) for s in seeds))}): counters and datasets are not comparable."
            )
        compilers = {(r["info"].get("compiler", {}) or {}).get("banner") or r["meta"]["compiler"] for r in runs}
        if len(compilers) > 1:
            global_warnings.append(
                "Runs used different compilers: time ratios mix OS effects with compiler/codegen effects."
            )
        flags = {r["meta"]["flags"] for r in runs}
        if len(flags) > 1:
            global_warnings.append("Runs were built with different compilation flags.")
        if len({r["timed_counters"] for r in runs if r["rows"]}) > 1:
            global_warnings.append(
                "Only some runs have times that include the operation counters: time ratios against them are not valid."
            )
        batch_sizes: dict[str, set[tuple[int, ...]]] = {}
        for cells in aggregated:
            for key, cell in cells.items():
                batch_sizes.setdefault(key, set()).add(tuple(cell["batch_sizes"]))
        if any(len(sizes_of_cell) > 1 for sizes_of_cell in batch_sizes.values()):
            global_warnings.append(
                "Runs timed small inputs in batches of different sizes: their time ratios for small n are not valid."
            )
        systems = {(r["info"].get("system", {}) or {}).get("cpu_model") for r in runs}
        if len(systems) > 1:
            global_warnings.append(
                "Runs come from different CPUs: absolute times are not comparable, only relative shapes are."
            )

    return {
        "title": title,
        "baseline": baseline
        if any(baseline in {c["algorithm"] for c in cells.values()} for cells in aggregated)
        else None,
        "algorithms": algorithms,
        "datasets": datasets,
        "sizes": sizes,
        "runs": [
            {
                "index": i,
                "name": run["name"],
                "label": run["label"],
                "info": run["info"],
                "csv": run["meta"],
                "warnings": run_warnings(run, aggregated[i]),
                "cells": {k: public_cell(v) for k, v in aggregated[i].items()},
                "invalid_rows": sum(run["invalid"].values()),
                "measured_rows": sum(len(reps) for cell in run["rows"].values() for reps in cell.values()),
                "processes": run["processes"],
                "counter_divergence": counter_divergence(run),
                "process_gaps": process_gaps(run),
                "skipped_cells": {cell_id(*key): n for key, n in skipped_cells[i].items()},
                "invalid_cells": {cell_id(*key): n for key, n in run["invalid"].items()},
                "library_baselines": sorted(run["library_baselines"]),
            }
            for i, run in enumerate(runs)
        ],
        "cross": cross,
        "counter_checks": counter_checks,
        "warnings": global_warnings,
        "thresholds": {
            "cv": CV_WARN,
            "first_rep": FIRST_REP_WARN,
            "min_reps": MIN_REPS_WARN,
            "min_processes": MIN_PROCESSES,
            "min_effect": MIN_EFFECT,
            "min_clock_steps": MIN_CLOCK_STEPS,
        },
    }


def render_html(payload: dict[str, Any]) -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    data = json.dumps(payload, separators=(",", ":"), allow_nan=False, default=str)
    # Parsed from a string: in an object literal a "__proto__" key would set the prototype.
    # json.dumps leaves only ASCII, so the string holds no line break such as U+2028.
    # "<" only occurs inside strings. Escaping all of them keeps "</script>" and "<!--<script>" out of the page.
    literal = json.dumps(data).replace("<", "\\u003c")
    values = {"__REPORT_TITLE__": _escape(payload["title"]), "/*__REPORT_DATA__*/null": f"JSON.parse({literal})"}
    # One pass, so that a placeholder inside a value is not replaced in turn.
    return re.sub("|".join(map(re.escape, values)), lambda match: values[match.group()], template)


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def md(value: Any) -> str:
    """Escape untrusted text for Markdown, table cells included: no markup, links, images or line breaks."""
    text = re.sub(r"([\\\\`*_~|\[\]])", r"\\\1", _escape(" ".join(str(value).split())))
    return text.replace("://", r"\://").replace("www.", r"www\.")  # GitHub also links bare URLs


def md_code(value: Any) -> str:
    """Untrusted text as a Markdown code span, where only a backtick could end it."""
    return "`" + " ".join(str(value).split()).replace("`", "'") + "`"


def check_details(check: dict[str, Any]) -> list[str]:
    """Explain a counter check that is not OK, one line per difference."""
    details = list(check["examples"])
    if check["missing"]:
        shown = ", ".join(check["missing"][:20])
        more = len(check["missing"]) - 20
        details.append(
            f"{len(check['missing'])} cell(s) in only one run: {shown}" + (f" and {more} more" if more > 0 else "")
        )
    return details


def render_markdown(payload: dict[str, Any]) -> str:
    lines = [
        f"## {md(payload['title'])}",
        "",
        "| Run | CPU | OS | Compiler | Pinned CPU | Commit |",
        "|---|---|---|---|---|---|",
    ]
    for run in payload["runs"]:
        info = run["info"]
        system, compiler = info.get("system", {}), info.get("compiler", {})
        git = info.get("git", {})
        commit = (git.get("commit") or "")[:8]
        doubts = ["dirty"] * bool(git.get("dirty")) + ["build skipped"] * bool(info.get("skip_build"))
        if commit and doubts:
            commit += f" ({', '.join(doubts)})"
        fields = (
            run["name"],
            system.get("cpu_model", "?"),
            system.get("os", "?"),
            compiler.get("banner") or run["csv"].get("compiler") or "?",
            info.get("pinning", {}).get("cpu", "-"),
            commit or "-",
        )
        lines.append("| " + " | ".join(md(field) for field in fields) + " |")
    lines += ["", "### Integrity", ""]
    if not payload["counter_checks"]:
        lines.append("- Single run: no cross-platform counter check.")
    for check in payload["counter_checks"]:
        a, b = payload["runs"][check["a"]]["name"], payload["runs"][check["b"]]["name"]
        lines.append(
            f"- **{check['status']}** counters {md_code(a)} vs {md_code(b)}: {check['compared']} repetitions compared, {check['mismatches']} mismatches"
        )
        lines += [f"  - {md(detail)}" for detail in check_details(check)]
    for run in payload["runs"]:
        if run["invalid_rows"]:
            lines.append(f"- **INVALID** rows in {md_code(run['name'])}: {run['invalid_rows']}")
        if run["counter_divergence"]:
            lines.append(f"- **MISMATCH** between processes of {md_code(run['name'])}:")
            lines += [f"  - {md(example)}" for example in run["counter_divergence"][:MAX_EXAMPLES]]
        if run["process_gaps"]:
            lines.append(f"- **INCOMPLETE** processes in {md_code(run['name'])}:")
            lines += [f"  - {md(example)}" for example in run["process_gaps"][:MAX_EXAMPLES]]
    lines += [f"- Warning: {md(w)}" for w in payload["warnings"]]
    for run in payload["runs"]:
        lines += [f"- {md_code(run['name'])}: {md(w)}" for w in run["warnings"]]

    for key, cells in payload["cross"].items():
        i, j = (int(x) for x in key.split(">"))
        if i != 0:
            continue
        lines += [
            "",
            f"### Median time ratio: {md(payload['runs'][j]['name'])} / {md(payload['runs'][0]['name'])}",
            "",
            "| Algorithm | Median ratio over cells (size >= 1000) | Cells | Cells that differ |",
            "|---|---|---|---|",
        ]
        for algorithm in payload["algorithms"]:
            picked = [
                v
                for k, v in cells.items()
                if k.startswith(algorithm + "|") and int(k.rsplit("|", 1)[1]) >= 1000 and v["ratio"]
            ]
            if picked:
                different = sum(1 for v in picked if v["different"])
                lines.append(
                    f"| {md(algorithm)} | {statistics.median(v['ratio'] for v in picked):.2f} | {len(picked)} | {different} |"
                )
        lines += [
            "",
            (
                f"_A cell differs when its 95% interval excludes 1 and the difference is at least {MIN_EFFECT:.0%} (a factor of {1 + MIN_EFFECT}). "
                f"The interval needs {MIN_PROCESSES} processes per run._"
            ),
            "",
        ]
    return "\n".join(lines)


def write_output(path: Path, text: str) -> None:
    """Write UTF-8 text with LF line endings on every OS."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Not Path.write_text: its newline parameter needs Python 3.10.
    # JSON can hold lone surrogates, which UTF-8 cannot: write "?" for them.
    with path.open("w", encoding="utf-8", errors="replace", newline="\n") as handle:
        handle.write(text)


def printable(message: str) -> str:
    """A message for stderr that names from the input files cannot break out of.

    Control characters could add lines or send terminal codes. In a GitHub log, a line that starts
    with "::" (also when it is indented) and the older "##[" can be workflow commands.
    """
    message = re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", "?", message).replace("##[", "# #[")
    return re.sub(r"^(\s*)::", r"\1: :", message)


def warn(message: str) -> None:
    print(printable(message), file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "inputs", nargs="+", type=Path, help="run directories, results/ directories or results.csv files"
    )
    parser.add_argument("-o", "--output", type=Path, default=Path("report.html"))
    parser.add_argument("--markdown", type=Path, help="also write a Markdown summary (useful for CI job summaries)")
    parser.add_argument("--title", default="Sorting benchmark report")
    parser.add_argument("--baseline", default="quick", help="algorithm used for paired speedup ratios (default: quick)")
    parser.add_argument(
        "--fail-on-mismatch",
        action="store_true",
        help="exit with status 3 if counters differ across runs, if the runs do not cover the same cells and "
        "repetitions, if processes of a run differ in counters or coverage, if a run has no measured repetition, or if any repetition was INVALID",
    )
    args = parser.parse_args()

    try:
        runs = [load_run(path) for path in args.inputs]
    except SystemExit as exc:  # the message can quote a name from an input file
        exc.code = printable(str(exc))
        raise  # not a new exception: the old one would keep the CSV file open
    payload = build_payload(runs, args.baseline, args.title)

    write_output(args.output, render_html(payload))
    print(f"report written: {args.output} ({args.output.stat().st_size // 1024} KiB, {len(runs)} run(s))")
    if args.markdown:
        write_output(args.markdown, render_markdown(payload))
        print(f"markdown written: {args.markdown}")

    failed_checks = [c for c in payload["counter_checks"] if c["status"] != "OK"]
    invalid_runs = [run for run in payload["runs"] if run["invalid_rows"]]
    empty_runs = [run for run in payload["runs"] if not run["measured_rows"]]
    divergent_runs = [run for run in payload["runs"] if run["counter_divergence"]]
    gap_runs = [run for run in payload["runs"] if run["process_gaps"]]
    problems = failed_checks or invalid_runs or empty_runs or divergent_runs or gap_runs
    for run in invalid_runs:
        cells = ", ".join(run["invalid_cells"])
        warn(f"INVALID: {run['name']}: {run['invalid_rows']} repetition(s) failed validation: {cells}")
    for run in divergent_runs:
        warn(f"COUNTER CHECK MISMATCH: between processes of {run['name']}")
        for example in run["counter_divergence"][:MAX_EXAMPLES]:
            warn(f"  {example}")
    for run in gap_runs:
        warn(f"INCOMPLETE: {run['name']}: its processes did not measure the same cells")
        for example in run["process_gaps"][:MAX_EXAMPLES]:
            warn(f"  {example}")
    for run in empty_runs:
        warn(f"EMPTY: {run['name']}: no measured repetitions")
    for check in failed_checks:
        a, b = (payload["runs"][check[side]]["name"] for side in ("a", "b"))
        warn(
            f"COUNTER CHECK {check['status']}: {a} vs {b}: {check['mismatches']} of {check['compared']} "
            "compared repetitions differ"
        )
        for detail in check_details(check):
            warn(f"  {detail}")
    if problems and args.fail_on_mismatch:
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
