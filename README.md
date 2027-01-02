# Sorting Benchmark

Benchmark project for comparing sorting algorithms using execution time and operation
counters with reproducible input generation. The benchmark is written in C, with
a small C++ part for the standard-library baselines; Python is used only for offline
reporting.

## Features

- Algorithms included: bubble, selection, insertion, quick, quick_naive, merge,
  heap, radix, shell, plus the library
  baselines qsort (C), std_sort and std_stable_sort (C++).
- Multiple input sizes, configurable with `--sizes`, and a choice of algorithms with
  `--algorithms`.
- Dataset patterns: random, sorted, reversed, nearly_sorted, few_unique,
  organ_pipe, sawtooth, zipf, wide_range, or all.
- `--mode quick|robust` presets: a fast random-only smoke run, or the full
  dataset x size matrix.
- Repeated runs per size with median and standard deviation of elapsed time.
- CSV output with seed, timestamp, compiler, and compilation flags.
- Strict compilation flags with warnings treated as errors.
- Reproducible datasets using an explicit benchmark seed.
- Fair benchmark methodology: one base dataset is generated per repetition and
  copied for every algorithm before sorting.

## Results

Median time of one sort, from an `academic` run (5 processes of 10 repetitions, seed 42)
on an AMD Ryzen 7 9800X3D, Ubuntu 26.04 under WSL2, gcc 15.2.0 `-O2`:

| Algorithm | random, n = 1,000 | random, n = 10,000 | random, n = 100,000 | sorted, n = 10,000 |
| --- | ---: | ---: | ---: | ---: |
| radix | 4.93 µs | 43.4 µs | 440 µs | 63.3 µs |
| std_sort | 26.0 µs | 326 µs | 3.75 ms | 50.8 µs |
| quick | 36.3 µs | 420 µs | 3.94 ms | 74.2 µs |
| std_stable_sort | 28.8 µs | 368 µs | 4.49 ms | 25.3 µs |
| merge | 36.4 µs | 461 µs | 5.50 ms | 109 µs |
| shell | 35.0 µs | 491 µs | 6.29 ms | 32.6 µs |
| heap | 39.1 µs | 497 µs | 6.42 ms | 312 µs |
| qsort | 50.1 µs | 650 µs | 7.78 ms | 107 µs |
| quick_naive | 28.9 µs | 356 µs | not run | 10.8 ms |
| insertion | 64.4 µs | 5.42 ms | not run | 5.98 µs |
| bubble | 372 µs | 28.7 ms | not run | 12.6 ms |
| selection | 848 µs | 87.6 ms | not run | 87.7 ms |

- `radix` never compares elements, which is why it is the fastest on random data.
- `quick_naive` takes the first element as pivot, which makes it quadratic on sorted data.
  `quick` chooses better pivots and is faster there than on random data.
- Quadratic algorithms are not run above n = 10,000.

Times depend on the machine, so compare them only within one run. This is the chart for
the same run in the report that `run_suite.py --report` generates:

![Median time against input size for the 12 algorithms on random data, on logarithmic scales](docs/report.png)

## Project Structure

- include/: shared headers
- src/: entry point and utilities
- src/sorting/: sorting algorithms
- src/sorting/registry.c: single registry for algorithm metadata and adapters
- src/data/: input data generation
- src/metrics/: metric reset and counters support
- src/benchmark/: benchmark runner, statistics, and validation
- src/output/: CSV writer
- tests/test_sorting.c: sorting, validation and golden-counter tests (C)
- tests/test_report.py: tests for the report tooling (Python)
- tests/test_run_suite.py: tests for `run_suite.py` (Python)
- tests/test_cli.py: end-to-end tests of the `benchmark` command line (Python)
- scripts/run_suite.py: build + test + benchmark + environment capture
- scripts/build_report.py, scripts/report_template.html: interactive HTML report
- CMakeLists.txt, CMakePresets.json: build system
- .github/workflows/ci.yml: CI on Ubuntu, Windows and macOS
- .github/requirements/: pinned versions and hashes of the CI's clang-format and ruff
- results/: generated CSV output of a direct `./benchmark` run
- docs/: images used in this README
- runs/: one directory per `run_suite.py` run (CSV, `run_info.json`, log; git-ignored)

## Build Requirements

- GCC or Clang with C17 and C++17 support (`gcc`+`g++` or `clang`+`clang++`) (MinGW/MSYS2 UCRT64 on Windows; MSVC is not supported)
- CMake 3.21+ and Ninja (recommended), or a Makefiles generator
- Python 3.8+ for `scripts/run_suite.py` and `scripts/build_report.py` (standard library only)
- clang-format for the `format` target, cppcheck for the `lint` target, ruff for the
  Python scripts (optional)

## Installation

Ubuntu and WSL (CMake 3.21+ needs Ubuntu 22.04 or later):

```bash
sudo apt update
sudo apt install build-essential cmake ninja-build python3
```

macOS, with the Xcode command line tools (Apple clang) and [Homebrew](https://brew.sh):

```bash
xcode-select --install
brew install cmake ninja python
```

Windows, with [MSYS2](https://www.msys2.org). Run this, and every later command, in the
**MSYS2 UCRT64** shell:

```bash
pacman -S mingw-w64-ucrt-x86_64-gcc mingw-w64-ucrt-x86_64-cmake \
  mingw-w64-ucrt-x86_64-ninja mingw-w64-ucrt-x86_64-python
```

The examples below call `python`. On Linux and macOS, use `python3` where `python` does
not exist.

## Recommended Workflow (CMake + run_suite)

One command that builds with strict warnings, runs the tests, measures, and records
the environment. It behaves the same on Windows, Ubuntu and WSL:

```bash
python scripts/run_suite.py --profile quick --report
```

Profiles: `smoke` (CI: 1 process, 5 reps), `quick` (sizes 100..10000, 5 processes of
5 reps), `academic` (sizes 100..100000, 5 processes of 10 reps). Any option can be
overridden (`--seed`, `--sizes`, `--processes`, `--repetitions`, `--dataset`,
`--algorithms`, `--cc clang`, ...). Results go to `runs/<label>/`:

- `process-N/results/results.csv` and `summary.csv`: the output of each benchmark
  process, or directly `results/` when there is only one. Every process sorts the same
  inputs, so only the times differ between them
- `run_info.json`: CPU, OS/kernel, WSL flag, C and C++ compilers (banner and target), CMake
  configuration, power plan/governor, git commit and dirty flag, command line,
  pinned CPU and priority. It also says if `--skip-build` was used: the program may then
  come from another commit, and the report warns about it
- `run.log`, and `report.html` when `--report` is given

The default label is the OS, the compiler and the start time. With `--label NAME` the
script refuses to write into a directory that already holds results or other files, unless
`--force` is given. What a run that left no finished results wrote there can be replaced.
A forced run replaces the earlier one only once it has results of its own; if it is stopped
with Ctrl+C, the earlier one is kept.

`--cc` picks the C compiler (default: `$CC`, then gcc, then clang). The C++ compiler is
`--cxx`, then `$CXX`, then the one that matches the C compiler: `gcc-14` gives `g++-14`,
`/usr/bin/clang` gives `/usr/bin/clang++`. For a C compiler with any other name CMake
chooses. The script warns when one is GCC and the other Clang, because the C++ baselines
are then not comparable with the C algorithms. Changing a compiler reconfigures the
build directory from scratch. A compiler with arguments, such as `CC="ccache gcc"`, is
rejected: set `CMAKE_C_COMPILER_LAUNCHER=ccache` and `CMAKE_CXX_COMPILER_LAUNCHER=ccache`
in the environment instead.

The script refuses to benchmark a build whose tests fail. It pins the benchmark to
one CPU and raises its priority (`--pin none` / `--no-priority` disable this). On Linux
and macOS that is `nice -5`, silently ignored without permission. macOS
cannot pin a process, so `--pin N` is an error there. On a hybrid Intel CPU it prefers a
performance core (Windows and native Linux); WSL2 does not expose the topology, so pass
`--pin N` explicitly there.

Direct CMake usage (presets `release`, `debug`, `strict`, `sanitize`):

```bash
cmake --preset release && cmake --build --preset release && ctest --preset release
```

Test presets exist only for `release` and `sanitize`. For the other two, run for example
`ctest --test-dir build/cmake-debug --output-on-failure`.

The presets use Ninja. Without Ninja on Windows, pass a generator explicitly, for
example `cmake -S . -B build/mingw -G "MinGW Makefiles"` (this generator requires
that `sh.exe` is **not** on `PATH`; with Git Bash/MSYS2 on `PATH` use Ninja or
`-G "MSYS Makefiles"`). `run_suite.py` selects a working generator automatically.

The default `Release` build uses `-O2` and no `-DNDEBUG`, like the Makefile used before
it, so results stay comparable with earlier runs.

## Comparing Windows and Ubuntu

1. Run the same profile with the same seed on each OS (use the same compiler and
   version on both if you want to isolate the OS effect):
   `python scripts/run_suite.py --profile academic --seed 42`
2. Copy the run directories to one machine and build the cross-platform report:
   `python scripts/build_report.py runs/windows-... runs/wsl-... -o report.html`
3. Open `report.html`. It shows the environment of each run, integrity checks,
   interactive curves with error bars, a run-to-run ratio table with confidence
   intervals, and per-cell data-quality flags.

The ratio table marks a cell only when the 95% interval of the ratio excludes 1 and the
difference is at least 5% (a factor of 1.05). The interval comes from the variation between processes, so
each run needs at least 3 of them: repetitions inside one process look much more alike
than two processes of the same program do. It cannot tell a slower program from a slower
machine: if load, heat or power management changed between the two runs, repeat both,
alternating them. The report warns when the speed changed within a run.

The operation counters are deterministic: with the same seed they must be identical
on every OS and compiler. The report checks this and `build_report.py
--fail-on-mismatch` exits with status 3 otherwise (this is what CI uses). It also exits
with 3 when nothing could be compared, when a cell (algorithm, dataset, size) or a
repetition was measured in only one of the runs (library baselines are exempt), when any
repetition was INVALID, when the processes of one run differ in counters or in what they
measured, and when a run has no measured repetition at all. A single run has nothing to
compare with, so it passes as long as it has valid measurements. The reasons are printed
on stderr.

Known limitations of the time measurements (also stated in the report):

- Times are measured without the operation counters, which are collected in a second,
  untimed pass. Earlier versions counted inside the timed region, which slowed each
  algorithm by a different amount: their times are not comparable with current ones, and
  the report says so when the two are mixed.
- One sort of a small input is too short for the clock, which advances in steps of
  100 ns on Windows. Below n = 1000 the benchmark therefore times a batch of
  `4096 / n` sorts and divides by their number. Each one sorts a different input of the
  same pattern, because the processor learns a repeated input and sorts it several times
  faster. `sorted`, `reversed`, `organ_pipe` and `sawtooth` have no randomness, and
  `nearly_sorted` has little, so their small sizes still benefit from this. The report
  flags a *coarse clock* when a time covers fewer than 20 clock steps, which on Windows
  can still happen from n = 1000 for `insertion` on `sorted` data. It also warns when
  runs used different batch sizes: times for n < 1000 from earlier versions are not
  comparable with current ones.
- What an algorithm leaves in the caches and the branch predictor affects the next one.
  Their order is therefore shuffled in every repetition, so that this does not always
  favour or slow down the same ones. The order follows the seed: every process of a run
  uses the same ones. Up to version 2.0.0 it was fixed.
- Each (dataset, size) gets one untimed warm-up pass. A first repetition that is still
  much slower than the rest is flagged as *cold start*.
- Cross-OS time ratios mix OS, compiler and libc effects unless the compiler is the
  same. WSL2 runs inside a VM.

## Continuous Integration

`.github/workflows/ci.yml` runs on pushes to `main`, on pull requests and on manual
runs:

- `format`: fails if any C/C++ source differs from `.clang-format` (clang-format 19.1.5)
- `lint`: fails on any cppcheck finding (cppcheck 2.13 from Ubuntu 24.04)
- `python-lint`: fails on any ruff finding or unformatted file in `scripts/` and
  `tests/` (ruff 0.17.6)
- `python-3.8`: runs the tests of the Python scripts on the oldest supported version
- `build-test`: Ubuntu (gcc, clang, both with `SB_STRICT`, and gcc with ASan+UBSan),
  Windows (MSYS2 UCRT64 gcc) and macOS (Apple clang with `SB_STRICT`, Apple Silicon):
  build with `-Werror` and the matching C++ compiler, then `ctest`
- `benchmark`: `run_suite.py` on Ubuntu (gcc), Windows (gcc) and macOS (clang) with
  the same seed
- `compare`: builds the cross-platform report, publishes it as an artifact and in the
  job summary, and **fails if counters differ between the three OSes**

Timings on shared runners are noisy; treat them as indicative and the counter check
as the hard gate. `workflow_dispatch` accepts a `profile` input for longer runs.

## Build and Run

Build, test and run with the CMake presets (see above for builds without Ninja):

```bash
cmake --preset release
cmake --build --preset release
ctest --preset release
build/cmake-release/benchmark --seed 42 --repetitions 5 --max-size 1000
```

The benchmark writes `results/` in the current directory. On Windows the
executable is `build\cmake-release\benchmark.exe`. Useful runs:

- All dataset patterns over explicit sizes:
  `benchmark --seed 42 --repetitions 5 --sizes 100,1000,10000 --dataset all`
- Only some algorithms: `benchmark --seed 42 --algorithms quick,std_sort`. They sort the
  same inputs as in a run of all of them
- Quick smoke run (`--mode quick`) or the full dataset x size matrix
  (`--mode robust`); flags passed after `--mode` override its defaults
- One process of the academic profile:
  `benchmark --seed 42 --repetitions 10 --skip-quadratic-after 10000`.
  `python scripts/run_suite.py --profile academic` runs five and records the environment

Defaults of `benchmark` when run directly:

| Option | Default | Meaning |
| --- | --- | --- |
| `--seed N` | current time | seed of the input data |
| `--dataset TYPE` | `random` | dataset pattern, or `all` |
| `--sizes A,B,C` | 100,1000,10000,100000 | input sizes, at most 32 |
| `--algorithms A,B,C` | all | algorithms to run, by their names in the results |
| `--repetitions N` | 30, 10 or 3 | by size: up to 1,000, up to 10,000, above |
| `--skip-quadratic-after N` | 10000 | largest size for the quadratic algorithms |
| `--max-size N` | no limit | leave out sizes above N |
| `--mode quick\|robust` | none | preset, see below |
| `--dump-dataset DIR` | off | export the datasets (see Dataset Generation) |

`--mode quick` sets `random`, sizes 100,1000,5000, 5 repetitions and a quadratic limit of
5000. `--mode robust` sets `all` and the default sizes, repetitions and quadratic limit.

Other presets: `debug` (`-O0 -g`), `strict` (extra warnings) and `sanitize`
(ASan + UBSan; `ctest --preset sanitize` sets `ASAN_OPTIONS=detect_leaks=0`).
Delete `build/` to start from scratch.

The C tests include **golden counters**: `comparisons`, `swaps` and `movements` for
every algorithm x dataset at n=100 and n=1000 with seed 42 are pinned in
`tests/test_sorting.c`, except the library baselines, whose counters depend on the
platform's libc/libstdc++. They are deterministic and identical across operating
systems and compilers; CI checks them on MinGW gcc, Ubuntu gcc and clang, and macOS Apple clang. A failure
means an algorithm, a counter, the RNG or a generator changed. If that change is
intentional, run `test_sorting --print-golden`, paste its output over the
`golden_counters` table and review the diff. A test also fails when an algorithm or
dataset has no entries, so a new one needs the same step. `tests/test_report.py`
covers the report statistics and the
counter cross-check, and `tests/test_run_suite.py` covers `run_suite.py`
(`python -m unittest discover -s tests -p "test_*.py"`). `tests/test_cli.py` tests the
built `benchmark` program: `ctest` runs it, and the command above skips it unless
`SB_BENCHMARK` holds the path of the executable.

Formatting and static analysis (need `clang-format` and `cppcheck` on `PATH`):

```bash
cmake --build --preset release --target format        # rewrite files in place
cmake --build --preset release --target format-check  # what CI runs
cmake --build --preset release --target lint          # what CI runs
```

`lint` fails on any finding. A false positive is suppressed in place with
`// cppcheck-suppress <id>` and a comment saying why. CI uses cppcheck 2.13
(`apt install cppcheck` on Ubuntu 24.04); other versions may report different
findings.

CI pins clang-format 19.1.5, since other major versions format slightly differently.
Install the same one with `pip install clang-format==19.1.5` (or
`uv tool install clang-format==19.1.5`).

The Python scripts and tests use ruff, configured in `ruff.toml`. CI pins ruff
0.17.6 (`pip install ruff==0.17.6` or `uv tool install ruff==0.17.6`):

```bash
ruff check scripts tests         # what CI runs; --fix applies safe fixes
ruff format --check scripts tests  # what CI runs; drop --check to rewrite
```

## Compilation Policy

Every build uses strict flags, including:

- -std=c17
- -Wall -Wextra -Wpedantic
- -Wconversion -Wsign-conversion -Wshadow
- -Wformat=2 -Wcast-align -Wmissing-declarations
- -Wstrict-overflow=5 -Wundef
- -Werror

`-Werror` is on by default. If a newer compiler adds a warning that stops the build,
configure with `-DSB_WERROR=OFF`, for example `cmake --preset release -DSB_WERROR=OFF`.

Each preset builds in its own directory: build/cmake-release, build/cmake-debug,
build/cmake-strict and build/cmake-sanitize.

## Benchmark Output

The benchmark generates:

- results/results.csv: detailed per-run measurements
- results/summary.csv: aggregated statistics per algorithm and size

Both are written as `.part` files and replace the previous results only when the run
ends, so a run that is stopped does not cost them.

Detailed CSV header:

- algorithm,size,rep,seed,dataset_type,timestamp,compiler,flags,status,time,comparisons,swaps,movements,library_baseline,time_includes_counters,batch_size,clock_step

Summary CSV header:

- algorithm,size,seed,dataset_type,timestamp,compiler,flags,repetitions,status,time_mean,time_median,time_stddev,time_min,time_max,average_comparisons,average_swaps,average_movements

Notes:

- When an expensive run is intentionally skipped, status is `SKIPPED` and metric
  fields are written as `NA`.
- When a sort fails validation, status is `INVALID` in both files, also with `NA`
  metric fields.
- Quadratic algorithms are skipped for very large inputs when above the
  configured threshold.
- For a given size and repetition, every algorithm receives a copy of the same
  inputs, and the counters describe the first one. The detailed CSV records `rep`, `seed`, and `dataset_type` to
  make this pairing explicit. Its rows are in the order in which the algorithms ran.
- `flags` holds the C flags of the build type in use, `CMAKE_C_FLAGS` included, joined by
  `_`. Quotes, backslashes and other special characters in them also become `_`,
  and each path becomes `PATH`, since it can hold the user name.
- `time_includes_counters` is always `0`. Files without the column come from versions
  that updated the counters inside the timed region.
- `batch_size` is the number of sorts timed together and `time` the average of one of
  them. `clock_step` is the smallest step of the machine's clock, in seconds, seen
  when the benchmark started. Files without these columns timed one sort at a time.

## Metrics

| Metric | Meaning |
| --- | --- |
| comparisons | Logical comparisons between elements |
| swaps | Complete swaps between two `Image` elements (each also adds 3 to movements) |
| movements | Assignments/copies of complete `Image` elements |
| time_mean | Mean elapsed time across repetitions |
| time_median | Median elapsed time across repetitions |
| time_stddev | Population standard deviation of elapsed time |

`merge_sort` and `radix_sort` count both copies to the auxiliary buffer and writes
back to the original array. Both quicksorts count the pivot copy made by each
partition.

Earlier versions left out the write-back in `radix` and the pivot copy in
`quick_naive`, so `movements` in results they produced is not comparable with
current results for these two algorithms. They also chose the pivot of `quick`
differently, so neither its counters nor its times are comparable.

## Analyzing Benchmark Results

Prefer the interactive report (`scripts/build_report.py`, see above): it needs no
dependencies, keeps datasets and sizes separate, and shows confidence intervals.

## Experimental Environment

Recorded automatically in `runs/<label>/run_info.json` by `scripts/run_suite.py` and
shown in the report: CPU, RAM, operating system and kernel (including WSL2), compiler
banner and target, compilation flags, number of repetitions, RNG seed, pinned CPU,
priority, power plan/governor, and git commit. Runs made by calling `./benchmark`
directly only have the `compiler`, `flags` and `seed` columns of the CSV.

## Reproducibility

Use `--seed` to repeat the same input sequence. Each dataset and size is seeded on
its own, so an input does not depend on which other datasets or sizes run with it.
The benchmark exits with a non-zero code if a run, validation or output file fails. It
also does so, without touching `results/`, for an invalid argument, when `--max-size`
excludes every size, or when `--skip-quadratic-after` excludes every chosen algorithm. The
values of `--sizes` and of `--algorithms` must differ and be separated by commas without
spaces. `--help` lists all options.

- `build/cmake-release/benchmark --seed 12345`

The selected seed is written to `results/results.csv` along with the timestamp,
compiler version, and compilation flags.

## Algorithm Registry

Algorithms are registered once in `src/sorting/registry.c` through
`SortAlgorithm` metadata:

- `name`: stable CSV/test identifier
- `description`: human-readable algorithm summary
- `sort`: adapter with the common benchmark/test signature. `get_sort_algorithms()`
  returns the build that counts operations and `get_uncounted_sort_algorithms()` the
  one that is timed
- `is_quadratic`: enables skip policy for expensive sizes
- `is_stable`: used by tests that validate stable algorithms
- `needs_temp_buffer`: documents algorithms such as merge sort
- `is_library_baseline`: written to the `library_baseline` column of `results.csv`;
  the report skips the cross-platform counter check for these, because their
  counters depend on the platform's libc/libstdc++

Adding an algorithm requires one sorting implementation that updates its counters with
`COUNT()`, one adapter entry in the registry, one line in the list of renames in
`include/sorting.h`, and its name in `ALGORITHMS` in `scripts/run_suite.py`, with no
benchmark/test loop changes. The tests fail if the rename or the name is missing.

## Dataset Generation

`--dump-dataset DIR` exports the first repetition's dataset (the exact input every
algorithm sorts, and the first one of the batch for n < 1000) to `DIR/<dataset>_<n>.csv` with columns `id,size`, for example
`benchmark --seed 42 --dataset zipf --sizes 1000 --dump-dataset datasets`. A directory
whose name starts with `-` must be written as `./-dir`.

Dataset generation is centralized in `src/data/generator.c`.

- `random`: random sizes in the `0..9999` range, shuffled by id
- `sorted`: ascending sizes
- `reversed`: descending sizes
- `nearly_sorted`: ascending data with about 1% random swaps
- `few_unique`: random values in a small `0..9` range, then shuffled
- `organ_pipe`: ascending then descending (ramps up to the midpoint, then back down)
- `sawtooth`: 8 ascending runs back to back (`i % (n / 8)`)
- `zipf`: skewed duplicates, `1000 / rank` for a random rank in `1..1000`, so small
  values repeat a lot and large ones are rare
- `wide_range`: keys over the full 32-bit range, negatives included, unlike the narrow
  `0..9999` of `random`; exercises every radix pass
- `all`: benchmark convenience mode that runs every concrete dataset type

Validation checks, in O(n) and outside the timed region, that the output is
sorted, that every generated element id appears exactly once, and that each id
still has the size it had in the input.

## Algorithms Evaluated

- bubble
- selection
- insertion
- quick: three-way quicksort with a median-of-three pivot, taken from random positions
  in ranges of more than 32 elements, so that patterns in the input do not slow it down
- quick_naive: first-element-pivot quicksort, quadratic on sorted/reversed
  input, kept alongside the hardened `quick` to show what pivot choice buys you
- merge
- heap
- radix: LSD radix sort (base 256) over the sort key, with no comparisons
- shell: Shell sort with Knuth gaps (3k+1), between the quadratic sorts and `n log n`
- qsort: C library `qsort` as a baseline; only comparisons are counted (swaps and
  movements happen inside libc and are reported as 0), and it is not guaranteed stable
- std_sort / std_stable_sort: C++ `std::sort` (introsort) and `std::stable_sort` as
  baselines, in `src/sorting/std_sort.cpp` exposed through `extern "C"`; only
  comparisons are counted. They need a C++17 compiler (`g++`/`clang++`).

## Contributing

1. Follow the style guide in C_STYLE_GUIDE.md.
2. Keep functions focused and modular.
3. Preserve strict-flag compatibility (no warnings).
