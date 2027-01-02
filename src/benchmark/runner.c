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
#include "utils.h"
#include "validation.h"

/* Sizes below BATCH_MAX_SIZE are timed in batches of about BATCH_ELEMENTS elements (32 KiB). */
#define BATCH_MAX_SIZE 1000
#define BATCH_ELEMENTS 4096
#define BATCH_SEED_MASK 0x9E3779B9U
#define ORDER_SEED_MASK 0x6A09E667U
/* Odd multipliers that spread small numbers over all 32 bits. */
#define ORDER_SIZE_FACTOR 0x85EBCA6BU
#define ORDER_DATASET_FACTOR 0xC2B2AE35U
#define CLOCK_STEP_SAMPLES 1000
#define RESULTS_DIRECTORY "results"

/*
 * A short sort takes less than a few steps of the clock (100 ns on Windows), so
 * several are timed together and the time is divided by their number. It only
 * depends on n: every algorithm and machine measures the same work. Larger
 * inputs are timed one by one, because an average hides an unusually slow sort
 * that the median over the repetitions would leave out.
 */
static int get_batch_size(int n) {
  return n < BATCH_MAX_SIZE ? BATCH_ELEMENTS / n : 1;
}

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

/* Smallest difference seen between two clock readings that are not equal. */
static double measure_clock_step(void) {
  double step = 0.0;
  double previous = now_seconds();
  int samples = 0;

  while (samples < CLOCK_STEP_SAMPLES) {
    double current = now_seconds();

    if (current > previous) {
      if (samples == 0 || current - previous < step) {
        step = current - previous;
      }
      samples++;
    }
    previous = current;
  }

  return step;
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
  int *validation_scratch;
  int *order;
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
  free(buffers->validation_scratch);
  free(buffers->order);
}

static int allocate_run_buffers(RunBuffers *buffers, int algorithm_count, int n, int repetitions) {
  size_t batch_elements = (size_t)get_batch_size(n) * (size_t)n;

  buffers->base_dataset = checked_malloc_array(batch_elements, sizeof(Image));
  buffers->work_array = checked_malloc_array(batch_elements, sizeof(Image));
  buffers->temp_buffer = checked_malloc_array((size_t)n, sizeof(Image));
  buffers->validation_scratch = checked_malloc_array((size_t)n, sizeof(int));
  buffers->order = checked_malloc_array((size_t)algorithm_count, sizeof(int));
  buffers->results = checked_malloc_array((size_t)algorithm_count, sizeof(*buffers->results));

  if (buffers->results &&
      !initialize_algorithm_results(buffers->results, algorithm_count, repetitions)) {
    free(buffers->results);
    buffers->results = NULL;
  }

  if (!buffers->base_dataset || !buffers->work_array || !buffers->temp_buffer ||
      !buffers->validation_scratch || !buffers->order || !buffers->results) {
    fprintf(stderr, "Failed to allocate memory for benchmark (n=%d, repetitions=%d).\n", n, repetitions);
    free_run_buffers(buffers, algorithm_count);
    return 0;
  }

  return 1;
}

/* Sorts each input of the batch once and returns the average time of one sort. */
static double time_batch(const SortAlgorithm *algorithm, Image inputs[], int n, int batch_size, Image temp_buffer[]) {
  Metrics unused;
  double start = now_seconds();

  for (int i = 0; i < batch_size; i++) {
    algorithm->sort(inputs + (size_t)i * (size_t)n, n, temp_buffer, &unused);
  }

  return (now_seconds() - start) / (double)batch_size;
}

static int validate_batch(const Image original[], const Image sorted[], int n, int batch_size, int scratch[]) {
  for (int i = 0; i < batch_size; i++) {
    size_t offset = (size_t)i * (size_t)n;

    if (!validate_sorted_images(original + offset, sorted + offset, n, scratch)) {
      return 0;
    }
  }

  return 1;
}

/*
 * With a fixed order every algorithm would always run after the same one, and
 * what that one leaves in the caches and the branch predictor would bias its
 * times in the same direction in every repetition.
 */
static void shuffle_order(int order[], int count, Rng *rng) {
  for (int i = 1; i < count; i++) {
    int j = rng_range(rng, 0, i);
    int swapped = order[i];

    order[i] = order[j];
    order[j] = swapped;
  }
}

static int run_size(const BenchmarkConfig *config,
                    const SortAlgorithm algorithms[],
                    const SortAlgorithm timed[],
                    int algorithm_count,
                    int n,
                    DatasetType dataset_type,
                    const char *timestamp,
                    double clock_step,
                    const ResultFiles *files) {
  int repetitions = get_repetitions(config, n);
  int batch_size = get_batch_size(n);
  size_t batch_bytes = (size_t)batch_size * (size_t)n * sizeof(Image);
  const char *dataset_name = dataset_type_name(dataset_type);
  RunBuffers buffers;
  Image *base_dataset;
  Image *work_array;
  Image *temp_buffer;
  int *scratch;
  int *order;
  AlgorithmResult *results;
  Rng rng;
  Rng batch_rng;
  Rng order_rng;
  int ok = 1;

  if (!allocate_run_buffers(&buffers, algorithm_count, n, repetitions)) {
    return 0;
  }
  base_dataset = buffers.base_dataset;
  work_array = buffers.work_array;
  temp_buffer = buffers.temp_buffer;
  scratch = buffers.validation_scratch;
  order = buffers.order;
  results = buffers.results;

  for (int a = 0; a < algorithm_count; a++) {
    order[a] = a;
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
  /* The other inputs of a batch have their own sequence, so the first one of
   * each repetition, which is dumped and counted, does not depend on them. */
  rng_seed(&batch_rng, config->seed ^ BATCH_SEED_MASK);
  /* So does the order of the algorithms, which also differs between datasets and sizes. */
  rng_seed(&order_rng,
           (config->seed ^ ORDER_SEED_MASK) + (uint32_t)n * ORDER_SIZE_FACTOR +
             (uint32_t)dataset_type * ORDER_DATASET_FACTOR);

  for (int rep = 0; rep < repetitions; rep++) {
    /* All inputs of a batch differ: the branch predictor would learn a repeated
     * one, which made some sorts look up to five times faster. */
    generate_images(base_dataset, n, &rng, dataset_type);
    for (int i = 1; i < batch_size; i++) {
      generate_images(base_dataset + (size_t)i * (size_t)n, n, &batch_rng, dataset_type);
    }

    if (rep == 0 && config->dump_dir) {
      ok &= write_dataset_csv(config->dump_dir, dataset_name, n, base_dataset);
    }

    /* Untimed warm-up on the first inputs, so repetition 1 does not run cold. */
    if (rep == 0) {
      for (int a = 0; a < algorithm_count; a++) {
        if (!results[a].skipped) {
          memcpy(work_array, base_dataset, batch_bytes);
          (void)time_batch(&timed[a], work_array, n, batch_size, temp_buffer);
        }
      }
    }

    shuffle_order(order, algorithm_count, &order_rng);
    for (int position = 0; position < algorithm_count; position++) {
      int a = order[position];
      Metrics metrics;
      double elapsed;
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

      memcpy(work_array, base_dataset, batch_bytes);
      elapsed = time_batch(&timed[a], work_array, n, batch_size, temp_buffer);
      valid = validate_batch(base_dataset, work_array, n, batch_size, scratch);

      /* Untimed second pass over the first input, only to count operations. */
      if (valid) {
        memcpy(work_array, base_dataset, (size_t)n * sizeof(Image));
        algorithms[a].sort(work_array, n, temp_buffer, &metrics);
        valid = validate_sorted_images(base_dataset, work_array, n, scratch);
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
                    elapsed,
                    batch_size,
                    clock_step,
                    &metrics);

      results[a].times[results[a].runs] = elapsed;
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
 * Before measuring anything, check that at least one algorithm runs in at least
 * one size and that the memory for each size can be allocated.
 */
static int check_sizes(const BenchmarkConfig *config,
                       const int sizes[],
                       int size_count,
                       const SortAlgorithm algorithms[],
                       int algorithm_count) {
  int all_quadratic = 1;
  int runnable = 0;
  int measured = 0;

  for (int a = 0; a < algorithm_count; a++) {
    all_quadratic &= algorithms[a].is_quadratic;
  }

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
    measured += !all_quadratic || sizes[s] <= config->skip_quadratic_after;
  }

  if (runnable == 0) {
    fprintf(stderr, "No size to run: every size is above --max-size %d.\n", config->max_size);
    return 0;
  }
  if (measured == 0) {
    fprintf(stderr,
            "Nothing to measure: the chosen algorithms are quadratic and every size is above "
            "--skip-quadratic-after %d.\n",
            config->skip_quadratic_after);
    return 0;
  }

  return 1;
}

/* A dataset directory that cannot be used must not cost a whole run. */
static int prepare_dataset_files(const BenchmarkConfig *config,
                                 const DatasetType datasets[],
                                 int dataset_count,
                                 const int sizes[],
                                 int size_count) {
  for (int d = 0; d < dataset_count; d++) {
    for (int s = 0; s < size_count; s++) {
      if (should_run_size(sizes[s], config->max_size) &&
          !prepare_dataset_file(config->dump_dir, dataset_type_name(datasets[d]), sizes[s])) {
        return 0;
      }
    }
  }

  return 1;
}

/* Copies the algorithms that the configuration selects, in registry order, and returns their number. */
static int select_algorithms(const BenchmarkConfig *config,
                             const SortAlgorithm all[],
                             size_t count,
                             SortAlgorithm selected[]) {
  int selected_count = 0;

  for (size_t i = 0; i < count; i++) {
    if (config->algorithms == 0U || (i < 64U && (config->algorithms >> i & 1U) != 0U)) {
      selected[selected_count] = all[i];
      selected_count++;
    }
  }

  return selected_count;
}

static int run_algorithms(const BenchmarkConfig *config,
                          const SortAlgorithm algorithms[],
                          const SortAlgorithm timed[],
                          int algorithm_count) {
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
  char timestamp[32];
  double clock_step;
  ResultFiles files;
  int ok = 1;
  int results_lost = 0;

  /* The results directory first: the dataset directory may be inside it. */
  if (!check_sizes(config, sizes, size_count, algorithms, algorithm_count) ||
      !ensure_output_directory(RESULTS_DIRECTORY) ||
      (config->dump_dir &&
       !prepare_dataset_files(config, datasets, dataset_count, sizes, size_count)) ||
      !open_result_files(&files, RESULTS_DIRECTORY)) {
    return 0;
  }

  format_timestamp(timestamp, sizeof(timestamp));
  clock_step = measure_clock_step();
  write_result_headers(&files);

  for (int d = 0; d < dataset_count && !results_lost; d++) {
    for (int s = 0; s < size_count && !results_lost; s++) {
      int n = sizes[s];

      if (!should_run_size(n, config->max_size)) {
        continue;
      }

      ok &= run_size(config, algorithms, timed, algorithm_count, n, datasets[d], timestamp, clock_step, &files);
      /* Do not measure what cannot be saved. */
      results_lost = ferror(files.runs) || ferror(files.summary);
    }
  }

  /* Also when a sort failed: its rows say INVALID, which is a result. */
  ok &= publish_result_files(&files, RESULTS_DIRECTORY);
  if (!ok) {
    fprintf(stderr, "Experiments failed; see the errors above.\n");
    return 0;
  }

  printf("Experiments finished. Results saved to results/results.csv and results/summary.csv\n");
  return 1;
}

int run_experiments(const BenchmarkConfig *config) {
  size_t count = 0U;
  const SortAlgorithm *all = get_sort_algorithms(&count);
  const SortAlgorithm *all_timed = get_uncounted_sort_algorithms(NULL);
  SortAlgorithm *algorithms;
  SortAlgorithm *timed;
  int ok = 0;

  if (count > (size_t)INT_MAX) {
    fprintf(stderr, "Algorithm count exceeds the supported limit.\n");
    return 0;
  }

  algorithms = checked_malloc_array(count, sizeof(*algorithms));
  timed = checked_malloc_array(count, sizeof(*timed));
  if (!algorithms || !timed) {
    fprintf(stderr, "Failed to allocate memory for the algorithm list.\n");
  } else {
    int selected = select_algorithms(config, all, count, algorithms);

    (void)select_algorithms(config, all_timed, count, timed);
    ok = run_algorithms(config, algorithms, timed, selected);
  }

  free(algorithms);
  free(timed);
  return ok;
}
