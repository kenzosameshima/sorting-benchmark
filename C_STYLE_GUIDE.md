# C Style Guide for Algorithm Analysis Project

This guide is based on the Google C++ Style Guide adapted for C, along with
best practices from the Linux Kernel. Formatting is enforced by `.clang-format`
(see section 5); the other rules are checked in review.

## 1. Naming

- Functions: `snake_case` (for example, `bubble_sort`, `generate_images`)
- Variables: `snake_case` (for example, `metrics`, `n`, `work_array`)
- Constants and macros: `ALL_CAPS` (for example, `MAX_CUSTOM_SIZES`, `RADIX_BASE`)
- Types (`struct`, `enum`): `UpperCamelCase` (for example, `Image`, `Metrics`,
  `SortAlgorithm`, `DatasetType`)
- Enum values: `ALL_CAPS` with a shared prefix (for example, `DATASET_RANDOM`)

## 2. Structure and Modularity

- One sorting algorithm per file in `src/sorting/`, declared in
  `include/sorting.h` and registered once in `src/sorting/registry.c` (see
  "Algorithm Registry" in the README).
- One header per module in `include/`.
- Data generation lives in `src/data/`, metrics in `src/metrics/`, the benchmark
  runner, statistics and validation in `src/benchmark/`, CSV output in
  `src/output/`, and command-line parsing in `src/main.c`.
- Shared helpers: the swap helpers in `include/common.h`, `is_sorted_by_size()`
  in `src/utils.c`.

## 3. Headers

- Always use header guards named after the file:

```c
#ifndef SORT_ALGORITHM_H
#define SORT_ALGORITHM_H
/* declarations */
#endif
```

- `#pragma once` is acceptable if preferred.

## 4. Comments

Comment what the code cannot say on its own: what counts as a comparison, swap
or movement, invariants, and the reason behind a non-obvious choice. A clear
name and signature make most function comments unnecessary; when a function
needs one, a short comment above it is enough. Both `/* */` and `//` are fine.

Comment critical sections, such as counting comparisons and movements.

## 5. Formatting

- `.clang-format` (LLVM based) is the source of truth: 2-space indentation,
  opening braces on the same line, indented `case` labels. Run
  `cmake --build <build dir> --target format` before committing; the CI `format`
  job fails otherwise.
- Braces style:

```c
if (condition) {
  /* code */
} else {
  /* code */
}
```

- End multi-line initializer lists with a trailing comma. clang-format then keeps
  the closing brace on its own line, and adding an element changes one line.
- Prefer lines up to 80-100 characters. This is not enforced, so long lines that
  read better unbroken (such as registry entries) may stay.

## 6. Safety and Best Practices

Always check return values of critical functions (`malloc`, `fopen`,
`snprintf`), report the problem and return a failure code:

```c
if (!ptr) {
  fprintf(stderr, "Allocation error\n");
  return 0;
}
```

Every sort function resets the metrics it receives before counting:

```c
reset_metrics(metrics);
```

Count swaps through `swap_images_counted()` (one swap, three movements) so every
algorithm counts the same way.

Update counters only with `COUNT()` (`include/metrics.h`). The uncounted build, which
is the one timed, turns it off.

Avoid unnecessary macros; prefer `const` variables or `enum` where possible.

## 7. Functions

Keep functions short and focused:

- `swap_images_counted()`: only swaps two elements and counts it.
- `is_sorted_by_size()`: only checks the order.
- Registry adapters (`run_*` in `src/sorting/registry.c`): only adapt an
  algorithm to the common `SortAlgorithmFunction` signature.

Sort functions do not allocate. Algorithms that need scratch space (merge, radix)
use the `temp` buffer the runner passes in, and set `needs_temp_buffer` in the
registry. The exception is the `std_stable_sort` baseline: `std::stable_sort` may
allocate inside the library.

Avoid deep recursion unless necessary (Quick Sort, Merge Sort).

## 8. Experiment Structure

- Separate data generation (`generator.c`), algorithm execution (`runner.c`) and
  metric recording (`csv_writer.c`).
- Every algorithm sorts its own copy of the same base dataset in each repetition.
- `src/output/csv_writer.c` is the only code that writes CSV; the columns are
  documented under "Benchmark Output" in the README.

## 9. Compilation

- C17, plus C++17 for the `std::sort` baselines; GCC or Clang.
- The warning flags are defined once, in `CMakeLists.txt` (`SB_WARNINGS`), and
  listed under "Compilation Policy" in the README. Every build treats warnings as
  errors unless configured with `-DSB_WERROR=OFF`, and code must also build with
  `-DSB_STRICT=ON`.

## Objective

Following this guide ensures:

- Readable and consistent code.
- Easier maintenance and debugging.
- Reliable metric measurement.
- A structure ready for future expansion (new algorithms or sorting criteria).
