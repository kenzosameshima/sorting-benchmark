#ifndef BENCHMARK_H
#define BENCHMARK_H

#include <stdint.h>

#include "generator.h"

typedef struct {
  uint32_t seed;
  int repetitions;
  int max_size;
  int skip_quadratic_after;
  DatasetType dataset_type;
  const int *sizes;
  int size_count;
  const char *dump_dir;  // if set, export the first repetition's dataset here
} BenchmarkConfig;

// Returns 0 if any run, validation or output file failed.
int run_experiments(const BenchmarkConfig *config);

#endif
