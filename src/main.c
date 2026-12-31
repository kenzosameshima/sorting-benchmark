#include <errno.h>
#include <stdlib.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <limits.h>

#include "benchmark.h"

#define MAX_CUSTOM_SIZES 32
#define DEFAULT_SKIP_QUADRATIC_AFTER 10000

/*
 * Only plain decimal digits are accepted: strtoull alone would skip leading
 * whitespace and wrap negative numbers. unsigned long long has at least 64 bits
 * everywhere, while long has 32 on Windows.
 */
static int parse_number(const char *text, char **end, unsigned long long max, unsigned long long *out) {
  if (*text < '0' || *text > '9') {
    return 0;
  }

  errno = 0;
  *out = strtoull(text, end, 10);
  return errno != ERANGE && *out <= max;
}

static int parse_uint32_arg(const char *value, uint32_t *out) {
  char *end = NULL;
  unsigned long long parsed;

  if (!value || !parse_number(value, &end, UINT32_MAX, &parsed) || *end != '\0') {
    return 0;
  }

  *out = (uint32_t)parsed;
  return 1;
}

static int parse_int_arg(const char *value, int *out) {
  char *end = NULL;
  unsigned long long parsed;

  if (!value || !parse_number(value, &end, INT_MAX, &parsed) || *end != '\0') {
    return 0;
  }

  *out = (int)parsed;
  return 1;
}

static void print_usage(FILE *stream, const char *program) {
  fprintf(stream,
          "Usage: %s [--mode quick|robust] [--seed NUMBER] [--repetitions N] "
          "[--max-size N] [--skip-quadratic-after N] [--dataset TYPE] "
          "[--sizes A,B,C] [--dump-dataset DIR] [--help]\n"
          "Datasets:",
          program);
  for (int i = DATASET_RANDOM; i <= DATASET_ALL; i++) {
    fprintf(stream, " %s", dataset_type_name((DatasetType)i));
  }
  fputs("\n"
        "--dump-dataset DIR: write each dataset's first repetition to "
        "DIR/<dataset>_<n>.csv (id,size).\n"
        "--mode quick: random dataset only, small sizes, fast smoke run.\n"
        "--mode robust: all dataset types, full size range.\n"
        "Flags passed after --mode override its defaults.\n",
        stream);
}

/* A NULL value means that the argument was the last one. Returns the exit code. */
static int reject_value(const char *program, const char *argument, const char *value) {
  if (value) {
    fprintf(stderr, "Invalid value for %s: '%s'\n", argument, value);
  } else {
    fprintf(stderr, "Missing value for %s\n", argument);
  }
  print_usage(stderr, program);
  return EXIT_FAILURE;
}

static int parse_sizes_arg(const char *value, int sizes[], int *size_count) {
  const char *current = value;
  int count = 0;

  if (!value) {
    return 0;
  }

  for (;;) {
    char *end = NULL;
    unsigned long long parsed;

    if (count >= MAX_CUSTOM_SIZES || !parse_number(current, &end, INT_MAX, &parsed) ||
        parsed == 0U) {
      return 0;
    }

    sizes[count] = (int)parsed;
    count++;

    if (*end == '\0') {
      break;
    }
    if (*end != ',') {
      return 0;
    }
    current = end + 1;
  }

  *size_count = count;
  return 1;
}

/* Returns the first size that appears twice, or 0 if all are different. */
static int find_repeated_size(const int sizes[], int size_count) {
  for (int i = 1; i < size_count; i++) {
    for (int j = 0; j < i; j++) {
      if (sizes[i] == sizes[j]) {
        return sizes[i];
      }
    }
  }

  return 0;
}

int main(int argc, char *argv[]) {
  int custom_sizes[MAX_CUSTOM_SIZES];
  int custom_size_count = 0;
  BenchmarkConfig config = {
    (uint32_t)time(NULL),
    0,
    0,
    DEFAULT_SKIP_QUADRATIC_AFTER,
    DATASET_RANDOM,
    NULL,
    0,
    NULL,
  };

  for (int i = 1; i < argc; i++) {
    /* argv[argc] is NULL, so a missing value is NULL here. */
    const char *value = argv[i + 1];

    if (strcmp(argv[i], "--help") == 0 || strcmp(argv[i], "-h") == 0) {
      print_usage(stdout, argv[0]);
      return EXIT_SUCCESS;
    }

    if (strcmp(argv[i], "--mode") == 0) {
      static const int quick_sizes[] = {100, 1000, 5000};
      static const int robust_sizes[] = {100, 1000, 10000, 100000};

      if (value && strcmp(value, "quick") == 0) {
        config.dataset_type = DATASET_RANDOM;
        config.sizes = quick_sizes;
        config.size_count = (int)(sizeof(quick_sizes) / sizeof(quick_sizes[0]));
        config.repetitions = 5;
        config.skip_quadratic_after = 5000;
      } else if (value && strcmp(value, "robust") == 0) {
        config.dataset_type = DATASET_ALL;
        config.sizes = robust_sizes;
        config.size_count = (int)(sizeof(robust_sizes) / sizeof(robust_sizes[0]));
        config.repetitions = 0; /* by size */
        config.skip_quadratic_after = DEFAULT_SKIP_QUADRATIC_AFTER;
      } else {
        return reject_value(argv[0], argv[i], value);
      }
      i++;
    } else if (strcmp(argv[i], "--seed") == 0) {
      if (!parse_uint32_arg(value, &config.seed)) {
        return reject_value(argv[0], argv[i], value);
      }
      i++;
    } else if (strcmp(argv[i], "--repetitions") == 0) {
      if (!parse_int_arg(value, &config.repetitions) ||
          config.repetitions <= 0) {
        return reject_value(argv[0], argv[i], value);
      }
      i++;
    } else if (strcmp(argv[i], "--max-size") == 0) {
      if (!parse_int_arg(value, &config.max_size) ||
          config.max_size <= 0) {
        return reject_value(argv[0], argv[i], value);
      }
      i++;
    } else if (strcmp(argv[i], "--skip-quadratic-after") == 0) {
      if (!parse_int_arg(value, &config.skip_quadratic_after)) {
        return reject_value(argv[0], argv[i], value);
      }
      i++;
    } else if (strcmp(argv[i], "--dataset") == 0) {
      if (!parse_dataset_type(value, &config.dataset_type)) {
        return reject_value(argv[0], argv[i], value);
      }
      i++;
    } else if (strcmp(argv[i], "--dump-dataset") == 0) {
      /* A leading '-' is most likely the next argument; "./-dir" still works. */
      if (!value || *value == '\0' || *value == '-') {
        return reject_value(argv[0], argv[i], value);
      }
      config.dump_dir = value;
      i++;
    } else if (strcmp(argv[i], "--sizes") == 0) {
      if (!parse_sizes_arg(value, custom_sizes, &custom_size_count)) {
        return reject_value(argv[0], argv[i], value);
      }

      int repeated_size = find_repeated_size(custom_sizes, custom_size_count);

      if (repeated_size > 0) {
        fprintf(stderr,
                "Invalid value for %s: '%s' (size %d is repeated)\n",
                argv[i],
                value,
                repeated_size);
        print_usage(stderr, argv[0]);
        return EXIT_FAILURE;
      }
      config.sizes = custom_sizes;
      config.size_count = custom_size_count;
      i++;
    } else {
      fprintf(stderr, "Unknown argument: %s\n", argv[i]);
      print_usage(stderr, argv[0]);
      return EXIT_FAILURE;
    }
  }

  printf("Seed: %u\n", config.seed);
  return run_experiments(&config) ? EXIT_SUCCESS : EXIT_FAILURE;
}
