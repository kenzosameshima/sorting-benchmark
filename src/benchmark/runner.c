#define _POSIX_C_SOURCE 200809L

#include "benchmark.h"

#include <inttypes.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifdef _WIN32
#include <windows.h>
#elif defined(__APPLE__)
#include <mach/mach_time.h>
#endif

#include "csv_writer.h"
#include "sort_algorithm.h"
#include "statistics.h"
#include "validation.h"

static int get_repetitions_for_size(int n) {
  if (n <= 1000) {
    return 30;
  }

  if (n <= 10000) {
    return 10;
  }

  return 3;
}

static int get_repetitions(const BenchmarkConfig *config, int n) {
  return config->repetitions > 0 ? config->repetitions : get_repetitions_for_size(n);
}

static int should_run_size(int n, int max_size) {
  return max_size <= 0 || n <= max_size;
}

static double now_seconds(void) {
#ifdef _WIN32
  static LARGE_INTEGER frequency;
  LARGE_INTEGER counter;

  if (frequency.QuadPart == 0) {
    QueryPerformanceFrequency(&frequency);
  }

  QueryPerformanceCounter(&counter);
  return (double)counter.QuadPart / (double)frequency.QuadPart;
#elif defined(__APPLE__)
  static mach_timebase_info_data_t timebase;

  if (timebase.denom == 0U) {
    mach_timebase_info(&timebase);
  }

  return (double)mach_absolute_time() * (double)timebase.numer / (double)timebase.denom /
         1000000000.0;
#else
  struct timespec ts;

  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (double)ts.tv_sec + (double)ts.tv_nsec / 1000000000.0;
#endif
}

static int checked_mul_size(size_t a, size_t b, size_t *out) {
  if (a != 0U && b > SIZE_MAX / a) {
    return 0;
  }

  *out = a * b;
  return 1;
}

static void *checked_malloc_array(size_t count, size_t element_size) {
  size_t bytes;

  if (!checked_mul_size(count, element_size, &bytes)) {
    return NULL;
  }

  return malloc(bytes);
}

static void format_timestamp(char buffer[], size_t size) {
  time_t now = time(NULL);
  const struct tm *tm_info = localtime(&now);

  if (!tm_info || strftime(buffer, size, "%Y-%m-%dT%H:%M:%S%z", tm_info) == 0U) {
    if (size > 0U) {
      buffer[0] = '\0';
    }
  }
}

typedef struct {
  Image *base_dataset;
  Image *work_array;
  Image *temp_buffer;
  AlgorithmResult *results;
} RunBuffers;

static void free_run_buffers(const RunBuffers *buffers, int algorithm_count) {
  if (buffers->results) {
    free_algorithm_results(buffers->results, algorithm_count);
  }
  free(buffers->results);
  free(buffers->base_dataset);
  free(buffers->work_array);
  free(buffers->temp_buffer);
}

static int allocate_run_buffers(RunBuffers *buffers, int algorithm_count, int n, int repetitions) {
  buffers->base_dataset = checked_malloc_array((size_t)n, sizeof(Image));
  buffers->work_array = checked_malloc_array((size_t)n, sizeof(Image));
  buffers->temp_buffer = checked_malloc_array((size_t)n, sizeof(Image));
  buffers->results = checked_malloc_array((size_t)algorithm_count, sizeof(*buffers->results));

  if (buffers->results &&
      !initialize_algorithm_results(buffers->results, algorithm_count, repetitions)) {
    free(buffers->results);
    buffers->results = NULL;
  }

  if (!buffers->base_dataset || !buffers->work_array || !buffers->temp_buffer ||
      !buffers->results) {
    fprintf(stderr, "Failed to allocate memory for benchmark (n=%d, repetitions=%d).\n", n, repetitions);
    free_run_buffers(buffers, algorithm_count);
    return 0;
  }

  return 1;
}

static int run_size(const BenchmarkConfig *config,
                    const SortAlgorithm algorithms[],
                    int algorithm_count,
                    int n,
                    DatasetType dataset_type,
                    const char *timestamp,
                    const ResultFiles *files) {
  const SortAlgorithm *timed = get_uncounted_sort_algorithms(NULL);
  int repetitions = get_repetitions(config, n);
  const char *dataset_name = dataset_type_name(dataset_type);
  RunBuffers buffers;
  Image *base_dataset;
  Image *work_array;
  Image *temp_buffer;
  AlgorithmResult *results;
  Rng rng;
  int ok = 1;

  if (!allocate_run_buffers(&buffers, algorithm_count, n, repetitions)) {
    return 0;
  }
  base_dataset = buffers.base_dataset;
  work_array = buffers.work_array;
  temp_buffer = buffers.temp_buffer;
  results = buffers.results;

  for (int a = 0; a < algorithm_count; a++) {
    if (algorithms[a].is_quadratic && n > config->skip_quadratic_after) {
      results[a].skipped = 1;
    }
  }

  printf("Running dataset=%s n=%d with %d repetitions and seed %" PRIu32 "...\n",
         dataset_name,
         n,
         repetitions,
         config->seed);

  /* Seeded per (dataset, size): the input never depends on what ran before. */
  rng_seed(&rng, config->seed);

  for (int rep = 0; rep < repetitions; rep++) {
    generate_images(base_dataset, n, &rng, dataset_type);

    if (rep == 0 && config->dump_dir) {
      ok &= write_dataset_csv(config->dump_dir, dataset_name, n, base_dataset);
    }

    /* Untimed warm-up on the first input, so repetition 1 does not run cold. */
    if (rep == 0) {
      for (int a = 0; a < algorithm_count; a++) {
        Metrics discarded;

        if (!results[a].skipped) {
          memcpy(work_array, base_dataset, (size_t)n * sizeof(Image));
          timed[a].sort(work_array, n, temp_buffer, &discarded);
        }
      }
    }

    for (int a = 0; a < algorithm_count; a++) {
      Metrics metrics;
      double start;
      double end;
      int valid;

      if (results[a].skipped) {
        write_skipped_run_row(files->runs,
                              &algorithms[a],
                              n,
                              rep + 1,
                              config->seed,
                              dataset_name,
                              timestamp,
                              "SKIPPED");
        continue;
      }

      memcpy(work_array, base_dataset, (size_t)n * sizeof(Image));

      start = now_seconds();
      timed[a].sort(work_array, n, temp_buffer, &metrics);
      end = now_seconds();
      valid = validate_sorted_images(base_dataset, work_array, n);

      /* Untimed second pass over the same input, only to count operations. */
      if (valid) {
        memcpy(work_array, base_dataset, (size_t)n * sizeof(Image));
        algorithms[a].sort(work_array, n, temp_buffer, &metrics);
        valid = validate_sorted_images(base_dataset, work_array, n);
      }

      if (!valid) {
        fprintf(stderr,
                "Validation failed: %s (dataset=%s, n=%d, repetition=%d).\n",
                algorithms[a].name,
                dataset_name,
                n,
                rep + 1);
        results[a].skipped = 1;
        results[a].invalid = 1;
        ok = 0;
        write_skipped_run_row(files->runs,
                              &algorithms[a],
                              n,
                              rep + 1,
                              config->seed,
                              dataset_name,
                              timestamp,
                              "INVALID");
        continue;
      }

      write_run_row(files->runs,
                    &algorithms[a],
                    n,
                    rep + 1,
                    config->seed,
                    dataset_name,
                    timestamp,
                    "OK",
                    end - start,
                    &metrics);

      results[a].times[results[a].runs] = end - start;
      results[a].comparisons += metrics.comparisons;
      results[a].swaps += metrics.swaps;
      results[a].movements += metrics.movements;
      results[a].runs++;
    }
  }

  for (int a = 0; a < algorithm_count; a++) {
    write_summary_row(files->summary,
                      &algorithms[a],
                      &results[a],
                      n,
                      config->seed,
                      dataset_name,
                      timestamp);
  }
  if (fflush(files->runs) != 0 || fflush(files->summary) != 0 ||
      ferror(files->runs) || ferror(files->summary)) {
    fprintf(stderr, "Failed to write results (n=%d).\n", n);
    ok = 0;
  }

  free_run_buffers(&buffers, algorithm_count);
  return ok;
}

/*
 * Opening the result files erases the previous results, so first check that at
 * least one size runs and that the memory for each one can be allocated.
 */
static int check_sizes(const BenchmarkConfig *config,
                       const int sizes[],
                       int size_count,
                       int algorithm_count) {
  int runnable = 0;

  for (int s = 0; s < size_count; s++) {
    RunBuffers buffers;

    if (!should_run_size(sizes[s], config->max_size)) {
      continue;
    }
    if (!allocate_run_buffers(&buffers, algorithm_count, sizes[s], get_repetitions(config, sizes[s]))) {
      return 0;
    }
    free_run_buffers(&buffers, algorithm_count);
    runnable++;
  }

  if (runnable == 0) {
    fprintf(stderr, "No size to run: every size is above --max-size %d.\n", config->max_size);
    return 0;
  }

  return 1;
}

int run_experiments(const BenchmarkConfig *config) {
  static const int default_sizes[] = {100, 1000, 10000, 100000};
  static const DatasetType all_datasets[] = {
    DATASET_RANDOM,
    DATASET_SORTED,
    DATASET_REVERSED,
    DATASET_NEARLY_SORTED,
    DATASET_FEW_UNIQUE,
    DATASET_ORGAN_PIPE,
    DATASET_SAWTOOTH,
    DATASET_ZIPF,
    DATASET_WIDE_RANGE,
  };
  const int all_dataset_count = (int)(sizeof(all_datasets) / sizeof(all_datasets[0]));
  const int *sizes = config->sizes ? config->sizes : default_sizes;
  int size_count = config->sizes ? config->size_count :
                                   (int)(sizeof(default_sizes) / sizeof(default_sizes[0]));
  const DatasetType *datasets = config->dataset_type == DATASET_ALL ? all_datasets :
                                                                      &config->dataset_type;
  int dataset_count = config->dataset_type == DATASET_ALL ? all_dataset_count : 1;
  size_t algorithm_count_size = 0U;
  const SortAlgorithm *algorithms = get_sort_algorithms(&algorithm_count_size);
  int algorithm_count;
  char timestamp[32];
  ResultFiles files;
  int ok = 1;

  if (algorithm_count_size > (size_t)INT_MAX) {
    fprintf(stderr, "Algorithm count exceeds the supported limit.\n");
    return 0;
  }
  algorithm_count = (int)algorithm_count_size;

  if (!check_sizes(config, sizes, size_count, algorithm_count) ||
      !open_result_files(&files, "results")) {
    return 0;
  }

  format_timestamp(timestamp, sizeof(timestamp));
  write_result_headers(&files);

  for (int d = 0; d < dataset_count; d++) {
    for (int s = 0; s < size_count; s++) {
      int n = sizes[s];

      if (!should_run_size(n, config->max_size)) {
        continue;
      }

      ok &= run_size(config, algorithms, algorithm_count, n, datasets[d], timestamp, &files);
    }
  }

  close_result_files(&files);
  if (!ok) {
    fprintf(stderr, "Experiments failed; see the errors above.\n");
    return 0;
  }

  printf("Experiments finished. Results saved to results/results.csv and results/summary.csv\n");
  return 1;
}
