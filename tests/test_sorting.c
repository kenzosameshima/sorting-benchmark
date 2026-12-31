#include <ctype.h>
#include <inttypes.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef _WIN32
#include <sys/resource.h>
#endif

#include "csv_writer.h"
#include "generator.h"
#include "sort_algorithm.h"
#include "sorting.h"
#include "statistics.h"
#include "utils.h"
#include "validation.h"

typedef struct {
  const char *name;
  const int *values;
  int count;
} TestCase;

static void fill_images(Image images[], const int values[], int count) {
  for (int i = 0; i < count; i++) {
    images[i].id = i;
    images[i].size = values[i];
  }
}

static int is_stable_for_equal_sizes(const Image images[], int count) {
  for (int i = 1; i < count; i++) {
    if (images[i - 1].size == images[i].size &&
        images[i - 1].id > images[i].id) {
      return 0;
    }
  }

  return 1;
}

static int run_case(const SortAlgorithm *sorter, const TestCase *test_case) {
  Metrics metrics;
  Image *images = NULL;
  Image *original = NULL;
  Image *temp = NULL;
  int *scratch = NULL;
  int ok;

  if (test_case->count > 0) {
    images = malloc((size_t)test_case->count * sizeof(Image));
    original = malloc((size_t)test_case->count * sizeof(Image));
    temp = malloc((size_t)test_case->count * sizeof(Image));
    scratch = malloc((size_t)test_case->count * sizeof(int));
    if (!images || !original || !temp || !scratch) {
      fprintf(stderr, "Failed to allocate test case.\n");
      free(images);
      free(original);
      free(temp);
      free(scratch);
      return 0;
    }

    fill_images(images, test_case->values, test_case->count);
    memcpy(original, images, (size_t)test_case->count * sizeof(Image));
  }

  sorter->sort(images, test_case->count, temp, &metrics);
  ok = validate_sorted_images(original, images, test_case->count, scratch);

  if (sorter->is_stable && ok) {
    ok = is_stable_for_equal_sizes(images, test_case->count);
  }

  if (!ok) {
    fprintf(stderr, "Failure: %s in '%s'.\n", sorter->name, test_case->name);
  }

  free(images);
  free(original);
  free(temp);
  free(scratch);
  return ok;
}

static int run_random_case(const SortAlgorithm *sorter) {
  Metrics metrics;
  Rng rng;
  const int count = 128;
  Image images[128];
  Image original[128];
  Image temp[128];
  int scratch[128];
  int ok;

  rng_seed(&rng, 12345U);
  generate_random_images(images, count, &rng);
  memcpy(original, images, sizeof(images));

  sorter->sort(images, count, temp, &metrics);
  ok = validate_sorted_images(original, images, count, scratch);

  if (!ok) {
    fprintf(stderr, "Failure: %s in 'random'.\n", sorter->name);
  }

  return ok;
}

static int test_validation_rejects_duplicate_ids(void) {
  Image images[] = {
    {0, 1},
    {1, 2},
    {1, 3},
  };
  int scratch[3];

  return !has_valid_id_permutation(images, (int)(sizeof(images) / sizeof(images[0])), scratch);
}

static int test_validation_checks_keys(void) {
  /* Ids out of index order, as in the shuffled datasets. */
  static const Image original[] = {
    {2, 30},
    {0, 10},
    {1, 20},
  };
  static const Image correct[] = {
    {0, 10},
    {1, 20},
    {2, 30},
  };
  static const Image changed_key[] = {
    {0, 10},
    {1, 25},
    {2, 30},
  };
  static const Image swapped_ids[] = {
    {1, 10},
    {0, 20},
    {2, 30},
  };
  int scratch[3];

  return validate_sorted_images(original, correct, 3, scratch) &&
         !validate_sorted_images(original, changed_key, 3, scratch) &&
         !validate_sorted_images(original, swapped_ids, 3, scratch);
}

static int test_dataset_generation(void) {
  static const DatasetType datasets[] = {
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
  Rng rng;
  Image images[128];
  int scratch[128];

  for (size_t i = 0; i < sizeof(datasets) / sizeof(datasets[0]); i++) {
    rng_seed(&rng, 9876U);
    generate_images(images, (int)(sizeof(images) / sizeof(images[0])), &rng, datasets[i]);
    if (!has_valid_id_permutation(images, (int)(sizeof(images) / sizeof(images[0])), scratch)) {
      fprintf(stderr, "Failure: invalid dataset '%s'.\n", dataset_type_name(datasets[i]));
      return 0;
    }
  }

  return 1;
}

static int test_dataset_parse(void) {
  DatasetType type;

  return parse_dataset_type("random", &type) && type == DATASET_RANDOM &&
         parse_dataset_type("sorted", &type) && type == DATASET_SORTED &&
         parse_dataset_type("reversed", &type) && type == DATASET_REVERSED &&
         parse_dataset_type("nearly_sorted", &type) && type == DATASET_NEARLY_SORTED &&
         parse_dataset_type("few_unique", &type) && type == DATASET_FEW_UNIQUE &&
         parse_dataset_type("organ_pipe", &type) && type == DATASET_ORGAN_PIPE &&
         parse_dataset_type("sawtooth", &type) && type == DATASET_SAWTOOTH &&
         parse_dataset_type("zipf", &type) && type == DATASET_ZIPF &&
         parse_dataset_type("wide_range", &type) && type == DATASET_WIDE_RANGE &&
         parse_dataset_type("all", &type) && type == DATASET_ALL &&
         !parse_dataset_type("missing", &type);
}

/* Intervals wider than INT_MAX used to overflow int while computing their size. */
static int test_rng_range_wide_intervals(void) {
  Rng rng;
  int negative = 0;
  int positive = 0;
  int out_of_range = 0;

  rng_seed(&rng, 42U);
  for (int i = 0; i < 64; i++) {
    int full = rng_range(&rng, INT_MIN, INT_MAX);
    int wide = rng_range(&rng, -10, INT_MAX);

    negative += full < 0;
    positive += full > 0;
    out_of_range += wide < -10;
  }

  return negative > 0 && positive > 0 && out_of_range == 0 &&
         rng_range(&rng, INT_MAX, INT_MAX) == INT_MAX;
}

static int test_dataset_export(void) {
  const char *path = "./zipf_5.csv";
  Image images[5];
  char line[64];
  int lines = 0;
  FILE *file;

  for (int i = 0; i < 5; i++) {
    images[i].id = i;
    images[i].size = 10 * i;
  }

  if (!write_dataset_csv(".", "zipf", 5, images)) {
    return 0;
  }

  file = fopen(path, "r");
  if (!file) {
    return 0;
  }
  while (fgets(line, sizeof(line), file)) {
    lines++;
  }
  fclose(file);
  remove(path);

  return lines == 6; /* header + 5 rows */
}

static int almost_equal(double left, double right) {
  double diff = left > right ? left - right : right - left;

  return diff < 0.000000001;
}

static int test_statistics_module(void) {
  double times[] = {4.0, 1.0, 3.0, 2.0};
  TimeStats stats = calculate_time_stats(times, (int)(sizeof(times) / sizeof(times[0])));
  /* Deviations from the mean 6: 3, -5, 6, -3, -1. Their squares add up to 80, and 80 / 5 = 4 * 4. */
  double odd_times[] = {9.0, 1.0, 12.0, 3.0, 5.0};
  TimeStats odd = calculate_time_stats(odd_times, (int)(sizeof(odd_times) / sizeof(odd_times[0])));

  return almost_equal(stats.mean, 2.5) &&
         almost_equal(stats.median, 2.5) &&
         almost_equal(stats.min, 1.0) &&
         almost_equal(stats.max, 4.0) &&
         stats.stddev > 0.0 &&
         almost_equal(odd.mean, 6.0) &&
         almost_equal(odd.median, 5.0) &&
         almost_equal(odd.stddev, 4.0) &&
         almost_equal(odd.min, 1.0) &&
         almost_equal(odd.max, 12.0);
}

static int test_checked_malloc_array(void) {
  double *values;
  int ok;

  /* 2 * (SIZE_MAX / 2 + 2) wraps around to 2 bytes, which malloc would grant. */
  void *wrapped = checked_malloc_array(SIZE_MAX / 2U + 2U, 2U);
  ok = wrapped == NULL;
  free(wrapped);

  values = checked_malloc_array(4U, sizeof(*values));
  if (!values) {
    return 0;
  }
  for (int i = 0; i < 4; i++) {
    values[i] = (double)i;
  }
  ok = ok && almost_equal(values[0] + values[3], 3.0);
  free(values);

  return ok;
}

static int test_registry_module(void) {
  size_t count = 0U;
  const SortAlgorithm *algorithms = get_sort_algorithms(&count);

  return algorithms != NULL &&
         count >= 6U &&
         algorithms[0].name != NULL &&
         algorithms[0].description != NULL &&
         algorithms[0].sort != NULL;
}

/* The timed build must sort exactly like the counted one and never count. An
 * algorithm missing from the renames in sorting.h fails here. */
static int test_uncounted_build(void) {
  enum { COUNT_IMAGES = 500 };
  size_t count = 0U;
  size_t uncounted_count = 0U;
  const SortAlgorithm *counted = get_sort_algorithms(&count);
  const SortAlgorithm *uncounted = get_uncounted_sort_algorithms(&uncounted_count);
  Image original[COUNT_IMAGES];
  Image expected[COUNT_IMAGES];
  Image images[COUNT_IMAGES];
  Image temp[COUNT_IMAGES];
  Rng rng;
  int ok = count == uncounted_count;

  rng_seed(&rng, 7U);
  generate_images(original, COUNT_IMAGES, &rng, DATASET_FEW_UNIQUE);

  for (size_t a = 0; ok && a < count; a++) {
    Metrics metrics;

    memcpy(expected, original, sizeof(original));
    memcpy(images, original, sizeof(original));
    counted[a].sort(expected, COUNT_IMAGES, temp, &metrics);
    if (metrics.comparisons == 0U && metrics.movements == 0U) {
      fprintf(stderr, "Counted build of %s does not count.\n", counted[a].name);
      ok = 0;
    }

    uncounted[a].sort(images, COUNT_IMAGES, temp, &metrics);
    if (strcmp(counted[a].name, uncounted[a].name) != 0 || metrics.comparisons != 0U ||
        metrics.swaps != 0U || metrics.movements != 0U ||
        memcmp(images, expected, sizeof(images)) != 0) {
      fprintf(stderr, "Uncounted build of %s counts or sorts differently.\n", uncounted[a].name);
      ok = 0;
    }
  }

  return ok;
}

/* On small inputs std::sort is an insertion sort, which is stable too: only a large input with many
 * equal keys tells them apart. */
static int test_stability_on_repeated_keys(void) {
  enum { COUNT_IMAGES = 500 };
  size_t count = 0U;
  const SortAlgorithm *builds[] = {get_sort_algorithms(&count), get_uncounted_sort_algorithms(NULL)};
  Image original[COUNT_IMAGES];
  Image images[COUNT_IMAGES];
  Image temp[COUNT_IMAGES];
  Rng rng;
  int ok = 1;

  rng_seed(&rng, 7U);
  generate_images(original, COUNT_IMAGES, &rng, DATASET_FEW_UNIQUE);
  /* The generator shuffles the ids; is_stable_for_equal_sizes needs them in input order. */
  for (int i = 0; i < COUNT_IMAGES; i++) {
    original[i].id = i;
  }

  for (size_t b = 0; b < sizeof(builds) / sizeof(builds[0]); b++) {
    for (size_t a = 0; a < count; a++) {
      Metrics metrics;

      if (!builds[b][a].is_stable) {
        continue;
      }
      memcpy(images, original, sizeof(original));
      builds[b][a].sort(images, COUNT_IMAGES, temp, &metrics);
      if (!is_stable_for_equal_sizes(images, COUNT_IMAGES)) {
        fprintf(stderr, "%s build of %s is not stable.\n", b == 0U ? "Counted" : "Uncounted",
                builds[b][a].name);
        ok = 0;
      }
    }
  }

  return ok;
}

static int test_csv_writer_module(void) {
  ResultFiles files;

  files.runs = tmpfile();
  files.summary = tmpfile();
  if (!files.runs || !files.summary) {
    close_result_files(&files);
    return 0;
  }

  write_result_headers(&files);
  close_result_files(&files);
  return 1;
}

static const SortAlgorithm *find_sort_algorithm(const char *name);

static int test_summary_reports_invalid_sort(void) {
  AlgorithmResult result = {.skipped = 1, .invalid = 1};
  char line[512] = "";
  FILE *file = tmpfile();

  if (!file) {
    return 0;
  }

  write_summary_row(file, find_sort_algorithm("quick"), &result, 10, 42U, "random", "now");
  rewind(file);
  if (!fgets(line, sizeof(line), file)) {
    line[0] = '\0';
  }
  fclose(file);

  return strstr(line, ",0,\"INVALID\",NA,") != NULL;
}

static int test_csv_fields_double_quotes(void) {
  char line[512] = "";
  FILE *file = tmpfile();

  if (!file) {
    return 0;
  }

  write_skipped_run_row(file, find_sort_algorithm("quick"), 10, 1, 42U, "a \"b\", c", "now", "SKIPPED");
  rewind(file);
  if (!fgets(line, sizeof(line), file)) {
    line[0] = '\0';
  }
  fclose(file);

  return strstr(line, ",42,\"a \"\"b\"\", c\",\"now\",") != NULL;
}

/*
 * Golden counters: comparisons/swaps/movements are deterministic functions of
 * (algorithm, dataset, size, seed). They were captured with seed 42 and are
 * identical on Windows (MinGW gcc 15), Ubuntu (gcc 13) and clang, so any
 * mismatch means an algorithm, counter, or RNG/generator change.
 * Regenerate deliberately (and review the diff) when one of those changes:
 * test_sorting --print-golden prints the whole table.
 */
#define GOLDEN_SEED 42U

typedef struct {
  const char *algorithm;
  DatasetType dataset;
  int size;
  uint64_t comparisons;
  uint64_t swaps;
  uint64_t movements;
} GoldenCounters;

static const GoldenCounters golden_counters[] = {
  {"bubble", DATASET_RANDOM, 100, 4950U, 2321U, 6963U},
  {"selection", DATASET_RANDOM, 100, 4950U, 94U, 282U},
  {"insertion", DATASET_RANDOM, 100, 2418U, 0U, 2519U},
  {"quick", DATASET_RANDOM, 100, 1061U, 286U, 915U},
  {"quick_naive", DATASET_RANDOM, 100, 736U, 332U, 1063U},
  {"merge", DATASET_RANDOM, 100, 539U, 0U, 1344U},
  {"heap", DATASET_RANDOM, 100, 1018U, 581U, 1743U},
  {"radix", DATASET_RANDOM, 100, 0U, 0U, 800U},
  {"shell", DATASET_RANDOM, 100, 772U, 0U, 1162U},
  {"bubble", DATASET_SORTED, 100, 4950U, 0U, 0U},
  {"selection", DATASET_SORTED, 100, 4950U, 0U, 0U},
  {"insertion", DATASET_SORTED, 100, 99U, 0U, 198U},
  {"quick", DATASET_SORTED, 100, 863U, 0U, 57U},
  {"quick_naive", DATASET_SORTED, 100, 4950U, 0U, 99U},
  {"merge", DATASET_SORTED, 100, 356U, 0U, 1344U},
  {"heap", DATASET_SORTED, 100, 1081U, 640U, 1920U},
  {"radix", DATASET_SORTED, 100, 0U, 0U, 800U},
  {"shell", DATASET_SORTED, 100, 342U, 0U, 684U},
  {"bubble", DATASET_REVERSED, 100, 4950U, 4950U, 14850U},
  {"selection", DATASET_REVERSED, 100, 4950U, 50U, 150U},
  {"insertion", DATASET_REVERSED, 100, 4950U, 0U, 5148U},
  {"quick", DATASET_REVERSED, 100, 959U, 52U, 213U},
  {"quick_naive", DATASET_REVERSED, 100, 4950U, 50U, 249U},
  {"merge", DATASET_REVERSED, 100, 316U, 0U, 1344U},
  {"heap", DATASET_REVERSED, 100, 944U, 516U, 1548U},
  {"radix", DATASET_REVERSED, 100, 0U, 0U, 800U},
  {"shell", DATASET_REVERSED, 100, 500U, 0U, 914U},
  {"bubble", DATASET_NEARLY_SORTED, 100, 4950U, 31U, 93U},
  {"selection", DATASET_NEARLY_SORTED, 100, 4950U, 1U, 3U},
  {"insertion", DATASET_NEARLY_SORTED, 100, 130U, 0U, 229U},
  {"quick", DATASET_NEARLY_SORTED, 100, 854U, 1U, 56U},
  {"quick_naive", DATASET_NEARLY_SORTED, 100, 4134U, 1U, 101U},
  {"merge", DATASET_NEARLY_SORTED, 100, 371U, 0U, 1344U},
  {"heap", DATASET_NEARLY_SORTED, 100, 1084U, 639U, 1917U},
  {"radix", DATASET_NEARLY_SORTED, 100, 0U, 0U, 800U},
  {"shell", DATASET_NEARLY_SORTED, 100, 361U, 0U, 703U},
  {"bubble", DATASET_FEW_UNIQUE, 100, 4950U, 2128U, 6384U},
  {"selection", DATASET_FEW_UNIQUE, 100, 4950U, 90U, 270U},
  {"insertion", DATASET_FEW_UNIQUE, 100, 2226U, 0U, 2326U},
  {"quick", DATASET_FEW_UNIQUE, 100, 526U, 173U, 529U},
  {"quick_naive", DATASET_FEW_UNIQUE, 100, 825U, 153U, 549U},
  {"merge", DATASET_FEW_UNIQUE, 100, 537U, 0U, 1344U},
  {"heap", DATASET_FEW_UNIQUE, 100, 999U, 544U, 1632U},
  {"radix", DATASET_FEW_UNIQUE, 100, 0U, 0U, 800U},
  {"shell", DATASET_FEW_UNIQUE, 100, 532U, 0U, 905U},
  {"bubble", DATASET_ORGAN_PIPE, 100, 4950U, 2401U, 7203U},
  {"selection", DATASET_ORGAN_PIPE, 100, 4950U, 95U, 285U},
  {"insertion", DATASET_ORGAN_PIPE, 100, 2500U, 0U, 2599U},
  {"quick", DATASET_ORGAN_PIPE, 100, 1121U, 403U, 1258U},
  {"quick_naive", DATASET_ORGAN_PIPE, 100, 1150U, 427U, 1334U},
  {"merge", DATASET_ORGAN_PIPE, 100, 384U, 0U, 1344U},
  {"heap", DATASET_ORGAN_PIPE, 100, 1046U, 584U, 1752U},
  {"radix", DATASET_ORGAN_PIPE, 100, 0U, 0U, 800U},
  {"shell", DATASET_ORGAN_PIPE, 100, 521U, 0U, 885U},
  {"bubble", DATASET_SAWTOOTH, 100, 4950U, 2152U, 6456U},
  {"selection", DATASET_SAWTOOTH, 100, 4950U, 88U, 264U},
  {"insertion", DATASET_SAWTOOTH, 100, 2251U, 0U, 2350U},
  {"quick", DATASET_SAWTOOTH, 100, 584U, 157U, 483U},
  {"quick_naive", DATASET_SAWTOOTH, 100, 843U, 215U, 733U},
  {"merge", DATASET_SAWTOOTH, 100, 516U, 0U, 1344U},
  {"heap", DATASET_SAWTOOTH, 100, 989U, 540U, 1620U},
  {"radix", DATASET_SAWTOOTH, 100, 0U, 0U, 800U},
  {"shell", DATASET_SAWTOOTH, 100, 571U, 0U, 939U},
  {"bubble", DATASET_ZIPF, 100, 4950U, 1656U, 4968U},
  {"selection", DATASET_ZIPF, 100, 4950U, 97U, 291U},
  {"insertion", DATASET_ZIPF, 100, 1754U, 0U, 1854U},
  {"quick", DATASET_ZIPF, 100, 502U, 176U, 540U},
  {"quick_naive", DATASET_ZIPF, 100, 1764U, 135U, 495U},
  {"merge", DATASET_ZIPF, 100, 532U, 0U, 1344U},
  {"heap", DATASET_ZIPF, 100, 717U, 349U, 1047U},
  {"radix", DATASET_ZIPF, 100, 0U, 0U, 800U},
  {"shell", DATASET_ZIPF, 100, 499U, 0U, 858U},
  {"bubble", DATASET_WIDE_RANGE, 100, 4950U, 2293U, 6879U},
  {"selection", DATASET_WIDE_RANGE, 100, 4950U, 97U, 291U},
  {"insertion", DATASET_WIDE_RANGE, 100, 2386U, 0U, 2491U},
  {"quick", DATASET_WIDE_RANGE, 100, 1101U, 313U, 996U},
  {"quick_naive", DATASET_WIDE_RANGE, 100, 606U, 243U, 797U},
  {"merge", DATASET_WIDE_RANGE, 100, 531U, 0U, 1344U},
  {"heap", DATASET_WIDE_RANGE, 100, 1032U, 591U, 1773U},
  {"radix", DATASET_WIDE_RANGE, 100, 0U, 0U, 800U},
  {"shell", DATASET_WIDE_RANGE, 100, 689U, 0U, 1065U},
  {"bubble", DATASET_RANDOM, 1000, 499500U, 247908U, 743724U},
  {"selection", DATASET_RANDOM, 1000, 499500U, 992U, 2976U},
  {"insertion", DATASET_RANDOM, 1000, 248897U, 0U, 249906U},
  {"quick", DATASET_RANDOM, 1000, 15966U, 4895U, 15244U},
  {"quick_naive", DATASET_RANDOM, 1000, 10813U, 4802U, 15075U},
  {"merge", DATASET_RANDOM, 1000, 8699U, 0U, 19952U},
  {"heap", DATASET_RANDOM, 1000, 16827U, 9083U, 27249U},
  {"radix", DATASET_RANDOM, 1000, 0U, 0U, 8000U},
  {"shell", DATASET_RANDOM, 1000, 13729U, 0U, 19616U},
  {"bubble", DATASET_SORTED, 1000, 499500U, 0U, 0U},
  {"selection", DATASET_SORTED, 1000, 499500U, 0U, 0U},
  {"insertion", DATASET_SORTED, 1000, 999U, 0U, 1998U},
  {"quick", DATASET_SORTED, 1000, 12755U, 0U, 585U},
  {"quick_naive", DATASET_SORTED, 1000, 499500U, 0U, 999U},
  {"merge", DATASET_SORTED, 1000, 5044U, 0U, 19952U},
  {"heap", DATASET_SORTED, 1000, 17583U, 9708U, 29124U},
  {"radix", DATASET_SORTED, 1000, 0U, 0U, 8000U},
  {"shell", DATASET_SORTED, 1000, 5457U, 0U, 10914U},
  {"bubble", DATASET_REVERSED, 1000, 499500U, 499500U, 1498500U},
  {"selection", DATASET_REVERSED, 1000, 499500U, 500U, 1500U},
  {"insertion", DATASET_REVERSED, 1000, 499500U, 0U, 501498U},
  {"quick", DATASET_REVERSED, 1000, 13625U, 558U, 2253U},
  {"quick_naive", DATASET_REVERSED, 1000, 499500U, 500U, 2499U},
  {"merge", DATASET_REVERSED, 1000, 4932U, 0U, 19952U},
  {"heap", DATASET_REVERSED, 1000, 15965U, 8316U, 24948U},
  {"radix", DATASET_REVERSED, 1000, 0U, 0U, 8000U},
  {"shell", DATASET_REVERSED, 1000, 8550U, 0U, 14834U},
  {"bubble", DATASET_NEARLY_SORTED, 1000, 499500U, 5740U, 17220U},
  {"selection", DATASET_NEARLY_SORTED, 1000, 499500U, 10U, 30U},
  {"insertion", DATASET_NEARLY_SORTED, 1000, 6739U, 0U, 7738U},
  {"quick", DATASET_NEARLY_SORTED, 1000, 12851U, 16U, 631U},
  {"quick_naive", DATASET_NEARLY_SORTED, 1000, 107286U, 1010U, 3885U},
  {"merge", DATASET_NEARLY_SORTED, 1000, 6779U, 0U, 19952U},
  {"heap", DATASET_NEARLY_SORTED, 1000, 17571U, 9684U, 29052U},
  {"radix", DATASET_NEARLY_SORTED, 1000, 0U, 0U, 8000U},
  {"shell", DATASET_NEARLY_SORTED, 1000, 7953U, 0U, 13420U},
  {"bubble", DATASET_FEW_UNIQUE, 1000, 499500U, 222170U, 666510U},
  {"selection", DATASET_FEW_UNIQUE, 1000, 499500U, 901U, 2703U},
  {"insertion", DATASET_FEW_UNIQUE, 1000, 223167U, 0U, 224168U},
  {"quick", DATASET_FEW_UNIQUE, 1000, 5069U, 1397U, 4201U},
  {"quick_naive", DATASET_FEW_UNIQUE, 1000, 53044U, 1702U, 6096U},
  {"merge", DATASET_FEW_UNIQUE, 1000, 8503U, 0U, 19952U},
  {"heap", DATASET_FEW_UNIQUE, 1000, 15927U, 8363U, 25089U},
  {"radix", DATASET_FEW_UNIQUE, 1000, 0U, 0U, 8000U},
  {"shell", DATASET_FEW_UNIQUE, 1000, 8247U, 0U, 14019U},
  {"bubble", DATASET_ORGAN_PIPE, 1000, 499500U, 249001U, 747003U},
  {"selection", DATASET_ORGAN_PIPE, 1000, 499500U, 995U, 2985U},
  {"insertion", DATASET_ORGAN_PIPE, 1000, 250000U, 0U, 250999U},
  {"quick", DATASET_ORGAN_PIPE, 1000, 16035U, 4954U, 15361U},
  {"quick_naive", DATASET_ORGAN_PIPE, 1000, 85285U, 75726U, 227681U},
  {"merge", DATASET_ORGAN_PIPE, 1000, 5486U, 0U, 19952U},
  {"heap", DATASET_ORGAN_PIPE, 1000, 17207U, 9207U, 27621U},
  {"radix", DATASET_ORGAN_PIPE, 1000, 0U, 0U, 8000U},
  {"shell", DATASET_ORGAN_PIPE, 1000, 8235U, 0U, 13941U},
  {"bubble", DATASET_SAWTOOTH, 1000, 499500U, 217000U, 651000U},
  {"selection", DATASET_SAWTOOTH, 1000, 499500U, 986U, 2958U},
  {"insertion", DATASET_SAWTOOTH, 1000, 217999U, 0U, 218998U},
  {"quick", DATASET_SAWTOOTH, 1000, 10876U, 3784U, 11477U},
  {"quick_naive", DATASET_SAWTOOTH, 1000, 28224U, 17941U, 54698U},
  {"merge", DATASET_SAWTOOTH, 1000, 6532U, 0U, 19952U},
  {"heap", DATASET_SAWTOOTH, 1000, 16546U, 8803U, 26409U},
  {"radix", DATASET_SAWTOOTH, 1000, 0U, 0U, 8000U},
  {"shell", DATASET_SAWTOOTH, 1000, 11802U, 0U, 17919U},
  {"bubble", DATASET_ZIPF, 1000, 499500U, 179096U, 537288U},
  {"selection", DATASET_ZIPF, 1000, 499500U, 992U, 2976U},
  {"insertion", DATASET_ZIPF, 1000, 180094U, 0U, 181094U},
  {"quick", DATASET_ZIPF, 1000, 5089U, 926U, 2811U},
  {"quick_naive", DATASET_ZIPF, 1000, 159854U, 1512U, 5509U},
  {"merge", DATASET_ZIPF, 1000, 8653U, 0U, 19952U},
  {"heap", DATASET_ZIPF, 1000, 10211U, 4942U, 14826U},
  {"radix", DATASET_ZIPF, 1000, 0U, 0U, 8000U},
  {"shell", DATASET_ZIPF, 1000, 7918U, 0U, 13561U},
  {"bubble", DATASET_WIDE_RANGE, 1000, 499500U, 250401U, 751203U},
  {"selection", DATASET_WIDE_RANGE, 1000, 499500U, 997U, 2991U},
  {"insertion", DATASET_WIDE_RANGE, 1000, 251389U, 0U, 252399U},
  {"quick", DATASET_WIDE_RANGE, 1000, 16732U, 5181U, 16123U},
  {"quick_naive", DATASET_WIDE_RANGE, 1000, 10965U, 5591U, 17435U},
  {"merge", DATASET_WIDE_RANGE, 1000, 8685U, 0U, 19952U},
  {"heap", DATASET_WIDE_RANGE, 1000, 16839U, 9083U, 27249U},
  {"radix", DATASET_WIDE_RANGE, 1000, 0U, 0U, 8000U},
  {"shell", DATASET_WIDE_RANGE, 1000, 14357U, 0U, 20249U},
};

static const SortAlgorithm *find_sort_algorithm(const char *name) {
  size_t count = 0U;
  const SortAlgorithm *algorithms = get_sort_algorithms(&count);

  for (size_t i = 0; i < count; i++) {
    if (strcmp(algorithms[i].name, name) == 0) {
      return &algorithms[i];
    }
  }

  return NULL;
}

/* Sorts the GOLDEN_SEED input; returns 0 if the algorithm is unknown, memory runs out or the
 * result is not a sorted permutation. */
static int measure_counters(const char *algorithm, DatasetType dataset, int size, Metrics *metrics) {
  const SortAlgorithm *sorter = find_sort_algorithm(algorithm);
  Rng rng;
  Image *images = malloc((size_t)size * sizeof(Image));
  Image *original = malloc((size_t)size * sizeof(Image));
  Image *temp = malloc((size_t)size * sizeof(Image));
  int *scratch = malloc((size_t)size * sizeof(int));
  int ok = 0;

  if (sorter && images && original && temp && scratch) {
    rng_seed(&rng, GOLDEN_SEED);
    generate_images(images, size, &rng, dataset);
    memcpy(original, images, (size_t)size * sizeof(Image));
    sorter->sort(images, size, temp, metrics);
    ok = validate_sorted_images(original, images, size, scratch);
  }

  free(images);
  free(original);
  free(temp);
  free(scratch);
  return ok;
}

static int check_golden_entry(const GoldenCounters *golden) {
  Metrics metrics;

  if (!measure_counters(golden->algorithm, golden->dataset, golden->size, &metrics)) {
    fprintf(stderr, "Golden failure: %s/%s n=%d is missing, out of memory or invalid.\n",
            golden->algorithm, dataset_type_name(golden->dataset), golden->size);
    return 0;
  }

  if (metrics.comparisons != golden->comparisons || metrics.swaps != golden->swaps ||
      metrics.movements != golden->movements) {
    fprintf(stderr,
            "Golden failure: %s/%s n=%d expected cmp=%" PRIu64 " swp=%" PRIu64 " mov=%" PRIu64
            " got cmp=%" PRIu64 " swp=%" PRIu64 " mov=%" PRIu64 ".\n",
            golden->algorithm,
            dataset_type_name(golden->dataset),
            golden->size,
            golden->comparisons,
            golden->swaps,
            golden->movements,
            metrics.comparisons,
            metrics.swaps,
            metrics.movements);
    return 0;
  }

  return 1;
}

static int test_golden_counters(void) {
  int failures = 0;

  for (size_t i = 0; i < sizeof(golden_counters) / sizeof(golden_counters[0]); i++) {
    if (!check_golden_entry(&golden_counters[i])) {
      failures++;
    }
  }

  return failures == 0;
}

/* A quicksort with random pivots takes about 2 n ln n partition steps, and a three-way step compares at
 * most twice: 4 n ln n, or 368414 comparisons for n = 10000. No dataset may cost quick more than that. */
static int test_quick_resists_patterns(void) {
  const uint64_t limit = 368414U;
  int ok = 1;

  for (int d = 0; d < (int)DATASET_ALL; d++) {
    Metrics metrics;

    if (!measure_counters("quick", (DatasetType)d, 10000, &metrics)) {
      return 0;
    }
    if (metrics.comparisons > limit) {
      fprintf(stderr, "quick/%s n=10000: %" PRIu64 " comparisons, limit %" PRIu64 ".\n",
              dataset_type_name((DatasetType)d), metrics.comparisons, limit);
      ok = 0;
    }
  }

  return ok;
}

/* Expected values follow from the README definition of a movement (one copy of a complete
 * Image), not from recorded output, so regenerating the golden table cannot hide a miscount. */
static int test_movements_match_definition(void) {
  static const struct {
    const char *algorithm;
    DatasetType dataset;
    int size;
    uint64_t movements;
  } cases[] = {
    /* 4 byte passes, each copying n elements into temp and n back. */
    {"radix", DATASET_RANDOM, 1, 0U},
    {"radix", DATASET_RANDOM, 2, 16U},
    {"radix", DATASET_RANDOM, 1000, 8000U},
    /* One pivot copy per partition; sorted input needs n - 1 partitions and no swaps. */
    {"quick_naive", DATASET_SORTED, 100, 99U},
  };
  int failures = 0;

  for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
    Metrics metrics;

    if (!measure_counters(cases[i].algorithm, cases[i].dataset, cases[i].size, &metrics)) {
      fprintf(stderr, "Cannot measure %s n=%d.\n", cases[i].algorithm, cases[i].size);
      failures++;
    } else if (metrics.movements != cases[i].movements) {
      fprintf(stderr, "Movements of %s/%s n=%d: expected %" PRIu64 ", got %" PRIu64 ".\n",
              cases[i].algorithm, dataset_type_name(cases[i].dataset), cases[i].size,
              cases[i].movements, metrics.movements);
      failures++;
    }
  }

  return failures == 0;
}

#ifndef _WIN32
/* Sorted input is quick_naive's worst case: recursing into the larger side would take one frame
 * per element, far more than this stack holds. */
static int test_quick_naive_stack(void) {
  struct rlimit previous;
  struct rlimit small;
  Metrics metrics;
  int ok;

  if (getrlimit(RLIMIT_STACK, &previous) != 0) {
    return 0;
  }
  small = previous;
  small.rlim_cur = 256U * 1024U;
  if (setrlimit(RLIMIT_STACK, &small) != 0) {
    return 0;
  }

  ok = measure_counters("quick_naive", DATASET_SORTED, 20000, &metrics);

  return setrlimit(RLIMIT_STACK, &previous) == 0 && ok;
}
#endif

static const int golden_sizes[] = {100, 1000};

static int has_golden_entry(const char *algorithm, DatasetType dataset, int size) {
  for (size_t i = 0; i < sizeof(golden_counters) / sizeof(golden_counters[0]); i++) {
    if (strcmp(golden_counters[i].algorithm, algorithm) == 0 &&
        golden_counters[i].dataset == dataset && golden_counters[i].size == size) {
      return 1;
    }
  }

  return 0;
}

/* Library baselines are left out: their counters depend on the platform's libc/libstdc++. */
static int test_golden_coverage(void) {
  size_t count = 0U;
  const SortAlgorithm *algorithms = get_sort_algorithms(&count);
  int missing = 0;

  for (size_t a = 0; a < count; a++) {
    if (algorithms[a].is_library_baseline) {
      continue;
    }
    for (int d = DATASET_RANDOM; d < DATASET_ALL; d++) {
      for (size_t s = 0; s < sizeof(golden_sizes) / sizeof(golden_sizes[0]); s++) {
        if (!has_golden_entry(algorithms[a].name, (DatasetType)d, golden_sizes[s])) {
          fprintf(stderr, "Golden counters missing: %s/%s n=%d.\n",
                  algorithms[a].name, dataset_type_name((DatasetType)d), golden_sizes[s]);
          missing++;
        }
      }
    }
  }

  return missing == 0;
}

/* `test_sorting --print-golden` prints a complete golden_counters table, in the same order
 * (size, dataset, algorithm), to paste over the one above after a deliberate change. */
static int print_golden_table(void) {
  size_t count = 0U;
  const SortAlgorithm *algorithms = get_sort_algorithms(&count);

  for (size_t s = 0; s < sizeof(golden_sizes) / sizeof(golden_sizes[0]); s++) {
    for (int d = DATASET_RANDOM; d < DATASET_ALL; d++) {
      for (size_t a = 0; a < count; a++) {
        const char *dataset = dataset_type_name((DatasetType)d);
        Metrics metrics;

        if (algorithms[a].is_library_baseline) {
          continue;
        }
        if (!measure_counters(algorithms[a].name, (DatasetType)d, golden_sizes[s], &metrics)) {
          fprintf(stderr, "Cannot measure %s/%s n=%d.\n", algorithms[a].name, dataset, golden_sizes[s]);
          return 1;
        }

        printf("  {\"%s\", DATASET_", algorithms[a].name);
        for (const char *c = dataset; *c != '\0'; c++) {
          putchar(toupper((unsigned char)*c));
        }
        printf(", %d, %" PRIu64 "U, %" PRIu64 "U, %" PRIu64 "U},\n",
               golden_sizes[s], metrics.comparisons, metrics.swaps, metrics.movements);
      }
    }
  }

  return 0;
}

/* The C standard fixes main's parameter types, so argv stays non-const. */
// cppcheck-suppress constParameter
int main(int argc, char *argv[]) {
  static const int single[] = {42};
  static const int sorted[] = {1, 2, 3, 4, 5, 6};
  static const int reversed[] = {6, 5, 4, 3, 2, 1};
  static const int duplicates[] = {7, 7, 7, 7, 7};
  static const int many_duplicates[] = {3, 1, 3, 2, 3, 1, 2, 2, 3, 1, 3};
  static const int mixed[] = {3, 1, 2, 3, 0, -1, 2};

  const TestCase cases[] = {
    {"empty", NULL, 0},
    {"single", single, (int)(sizeof(single) / sizeof(single[0]))},
    {"sorted", sorted, (int)(sizeof(sorted) / sizeof(sorted[0]))},
    {"reversed", reversed, (int)(sizeof(reversed) / sizeof(reversed[0]))},
    {"duplicates", duplicates, (int)(sizeof(duplicates) / sizeof(duplicates[0]))},
    {"many_duplicates", many_duplicates, (int)(sizeof(many_duplicates) / sizeof(many_duplicates[0]))},
    {"mixed", mixed, (int)(sizeof(mixed) / sizeof(mixed[0]))},
  };
  int failures = 0;
  int num_cases = (int)(sizeof(cases) / sizeof(cases[0]));
  size_t sorter_count = 0U;
  const SortAlgorithm *sorters = get_sort_algorithms(&sorter_count);

  if (argc == 2 && strcmp(argv[1], "--print-golden") == 0) {
    return print_golden_table();
  }

  for (size_t s = 0; s < sorter_count; s++) {
    for (int c = 0; c < num_cases; c++) {
      if (!run_case(&sorters[s], &cases[c])) {
        failures++;
      }
    }

    if (!run_random_case(&sorters[s])) {
      failures++;
    }
  }

  if (!test_validation_rejects_duplicate_ids()) {
    fprintf(stderr, "Failure: validation accepted duplicate ids.\n");
    failures++;
  }

  if (!test_validation_checks_keys()) {
    fprintf(stderr, "Failure: validation accepted altered keys.\n");
    failures++;
  }

  if (!test_dataset_generation()) {
    failures++;
  }

  if (!test_dataset_parse()) {
    fprintf(stderr, "Failure: dataset parsing.\n");
    failures++;
  }

  if (!test_rng_range_wide_intervals()) {
    fprintf(stderr, "Failure: rng_range on intervals wider than INT_MAX.\n");
    failures++;
  }

  if (!test_dataset_export()) {
    fprintf(stderr, "Failure: dataset export.\n");
    failures++;
  }

  if (!test_statistics_module()) {
    fprintf(stderr, "Failure: statistics module.\n");
    failures++;
  }

  if (!test_checked_malloc_array()) {
    fprintf(stderr, "Failure: checked_malloc_array.\n");
    failures++;
  }

  if (!test_registry_module()) {
    fprintf(stderr, "Failure: registry module.\n");
    failures++;
  }

  if (!test_uncounted_build()) {
    fprintf(stderr, "Failure: uncounted build.\n");
    failures++;
  }

  if (!test_stability_on_repeated_keys()) {
    fprintf(stderr, "Failure: stability on repeated keys.\n");
    failures++;
  }

  if (!test_csv_writer_module()) {
    fprintf(stderr, "Failure: csv_writer module.\n");
    failures++;
  }

  if (!test_summary_reports_invalid_sort()) {
    fprintf(stderr, "Failure: summary status for an invalid sort.\n");
    failures++;
  }

  if (!test_csv_fields_double_quotes()) {
    fprintf(stderr, "Failure: quotes in a CSV field are not doubled.\n");
    failures++;
  }

  if (!test_golden_counters()) {
    fprintf(stderr, "Failure: golden counters diverge.\n");
    failures++;
  }

  if (!test_quick_resists_patterns()) {
    fprintf(stderr, "Failure: quick is slow on patterned data.\n");
    failures++;
  }

  if (!test_golden_coverage()) {
    fprintf(stderr, "Failure: golden counters do not cover every algorithm, dataset and size.\n");
    failures++;
  }

  if (!test_movements_match_definition()) {
    fprintf(stderr, "Failure: movements do not match their definition.\n");
    failures++;
  }

#ifndef _WIN32
  if (!test_quick_naive_stack()) {
    fprintf(stderr, "Failure: quick_naive on a small stack.\n");
    failures++;
  }
#endif

  if (failures != 0) {
    fprintf(stderr, "%d test(s) failed.\n", failures);
    return 1;
  }

  printf("All sorting tests passed.\n");
  return 0;
}
