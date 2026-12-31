#include "csv_writer.h"

#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#ifdef _WIN32
#include <direct.h>
#include <windows.h>
#define MKDIR(path) _mkdir(path)
#else
#include <sys/stat.h>
#include <sys/types.h>
#define MKDIR(path) mkdir(path, 0777)
#endif

#ifndef COMPILATION_FLAGS
#define COMPILATION_FLAGS "unknown"
#endif

#define RUNS_FILE "results.csv"
#define SUMMARY_FILE "summary.csv"
/* Added to the names above until the run ends. */
#define PART_SUFFIX ".part"

static int is_directory(const char *path) {
#ifdef _WIN32
  /* Unlike _stat, this also takes a path that ends in a separator. */
  DWORD attributes = GetFileAttributesA(path);

  return attributes != INVALID_FILE_ATTRIBUTES && (attributes & FILE_ATTRIBUTE_DIRECTORY) != 0U;
#else
  struct stat status;

  return stat(path, &status) == 0 && S_ISDIR(status.st_mode);
#endif
}

int ensure_output_directory(const char *path) {
  int error;

  if (MKDIR(path) == 0) {
    return 1;
  }

  error = errno;
  if (error == EEXIST) {
    if (is_directory(path)) {
      return 1;
    }
    error = ENOTDIR;
  }

  fprintf(stderr, "Failed to create output directory: %s: %s\n", path, strerror(error));
  return 0;
}

/* length is the snprintf result: a cut path would name another file. */
static int path_fits(int length, size_t size, const char *directory) {
  if (length >= 0 && (size_t)length < size) {
    return 1;
  }

  fprintf(stderr, "Output path is too long: %s\n", directory);
  return 0;
}

static void write_csv_field(FILE *file, const char *value) {
  fputc('"', file);
  for (const char *current = value; *current != '\0'; current++) {
    if (*current == '"') {
      fputc('"', file);
    }
    fputc(*current, file);
  }
  fputc('"', file);
}

static int file_exists(const char *path) {
  FILE *file = fopen(path, "r");

  if (!file) {
    return errno != ENOENT;
  }

  fclose(file);
  return 1;
}

static FILE *open_result_file(const char *path, const char *mode) {
  FILE *file = fopen(path, mode);

  if (!file) {
    fprintf(stderr, "Failed to open results file: %s: %s\n", path, strerror(errno));
  }

  return file;
}

static int result_path(char path[], size_t size, const char *directory, const char *name) {
  return path_fits(snprintf(path, size, "%s/%s", directory, name), size, directory);
}

/* Append mode needs the same permissions as "w" but does not erase the file. */
static int can_write_result_file(const char *directory, const char *name) {
  char path[256];
  int existed;
  FILE *file;

  if (!result_path(path, sizeof(path), directory, name)) {
    return 0;
  }

  existed = file_exists(path);
  file = open_result_file(path, "a");
  if (!file) {
    return 0;
  }
  fclose(file);
  if (!existed) {
    remove(path);
  }
  return 1;
}

int open_result_files(ResultFiles *files, const char *directory) {
  char runs_path[256];
  char summary_path[256];

  files->runs = NULL;
  files->summary = NULL;

  if (!result_path(runs_path, sizeof(runs_path), directory, RUNS_FILE PART_SUFFIX) ||
      !result_path(summary_path, sizeof(summary_path), directory, SUMMARY_FILE PART_SUFFIX) ||
      !ensure_output_directory(directory) || !can_write_result_file(directory, RUNS_FILE) ||
      !can_write_result_file(directory, SUMMARY_FILE)) {
    return 0;
  }

  files->runs = open_result_file(runs_path, "w");
  if (!files->runs) {
    return 0;
  }

  files->summary = open_result_file(summary_path, "w");
  if (!files->summary) {
    close_result_files(files);
    remove(runs_path);
    return 0;
  }

  return 1;
}

/* Puts a finished file in the place of the previous one. */
static int publish_result_file(const char *directory, const char *name) {
  char path[256];
  char part_path[256];

  if (!result_path(path, sizeof(path), directory, name) ||
      snprintf(part_path, sizeof(part_path), "%s" PART_SUFFIX, path) >= (int)sizeof(part_path)) {
    return 0;
  }

#ifdef _WIN32
  /* rename does not replace a file on Windows. */
  if (MoveFileExA(part_path, path, MOVEFILE_REPLACE_EXISTING)) {
    return 1;
  }
  fprintf(stderr, "Failed to replace %s (Windows error %lu; is it open in another program?).", path, GetLastError());
#else
  if (rename(part_path, path) == 0) {
    return 1;
  }
  fprintf(stderr, "Failed to replace %s: %s.", path, strerror(errno));
#endif
  fprintf(stderr, " The new results are in %s\n", part_path);
  return 0;
}

int publish_result_files(ResultFiles *files, const char *directory) {
  int written = !ferror(files->runs) && !ferror(files->summary);

  /* fclose writes what is still in the buffer, so it can fail too. */
  if (!close_result_files(files) || !written) {
    fprintf(stderr, "The results are incomplete; the previous results in %s were not replaced.\n", directory);
    return 0;
  }

  /* Both are tried, so that each message names a file that still has to be moved. */
  return publish_result_file(directory, RUNS_FILE) & publish_result_file(directory, SUMMARY_FILE);
}

/* Writes the path of a dataset file into path and creates its directory. */
static int dataset_path(char path[], size_t size, const char *directory, const char *dataset, int n) {
  return path_fits(snprintf(path, size, "%s/%s_%d.csv", directory, dataset, n), size, directory) &&
         ensure_output_directory(directory);
}

int prepare_dataset_file(const char *directory, const char *dataset, int n) {
  char path[256];

  return dataset_path(path, sizeof(path), directory, dataset, n);
}

int write_dataset_csv(const char *directory, const char *dataset, int n, const Image images[]) {
  char path[256];
  FILE *file;
  int write_failed;

  if (!dataset_path(path, sizeof(path), directory, dataset, n)) {
    return 0;
  }

  file = fopen(path, "w");
  if (!file) {
    fprintf(stderr, "Failed to open dataset file: %s: %s\n", path, strerror(errno));
    return 0;
  }

  fputs("id,size\n", file);
  for (int i = 0; i < n; i++) {
    fprintf(file, "%d,%d\n", images[i].id, images[i].size);
  }

  /* Buffered data may only fail to reach the disk when the file is closed. */
  write_failed = ferror(file);
  if (fclose(file) != 0 || write_failed) {
    fprintf(stderr, "Failed to write dataset file: %s\n", path);
    return 0;
  }

  return 1;
}

int close_result_files(ResultFiles *files) {
  int ok = 1;

  if (files->runs) {
    ok &= fclose(files->runs) == 0;
    files->runs = NULL;
  }
  if (files->summary) {
    ok &= fclose(files->summary) == 0;
    files->summary = NULL;
  }

  return ok;
}

void write_result_headers(const ResultFiles *files) {
  fprintf(files->runs,
          "algorithm,size,rep,seed,dataset_type,timestamp,compiler,flags,status,time,"
          "comparisons,swaps,movements,library_baseline,time_includes_counters,"
          "batch_size,clock_step\n");
  fprintf(files->summary,
          "algorithm,size,seed,dataset_type,timestamp,compiler,flags,repetitions,status,"
          "time_mean,time_median,time_stddev,time_min,time_max,average_comparisons,average_swaps,"
          "average_movements\n");
}

void write_run_row(FILE *file,
                   const SortAlgorithm *algorithm,
                   int n,
                   int repetition,
                   uint32_t seed,
                   const char *dataset_type,
                   const char *timestamp,
                   const char *status,
                   double elapsed_seconds,
                   int batch_size,
                   double clock_step,
                   const Metrics *metrics) {
  write_csv_field(file, algorithm->name);
  fprintf(file, ",%d,%d,%" PRIu32 ",", n, repetition, seed);
  write_csv_field(file, dataset_type);
  fputc(',', file);
  write_csv_field(file, timestamp);
  fputc(',', file);
  write_csv_field(file, __VERSION__);
  fputc(',', file);
  write_csv_field(file, COMPILATION_FLAGS);
  fputc(',', file);
  write_csv_field(file, status);
  fprintf(file,
          ",%.12f,%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%d,0,%d,%.12f\n",
          elapsed_seconds,
          metrics->comparisons,
          metrics->swaps,
          metrics->movements,
          algorithm->is_library_baseline,
          batch_size,
          clock_step);
}

void write_skipped_run_row(FILE *file,
                           const SortAlgorithm *algorithm,
                           int n,
                           int repetition,
                           uint32_t seed,
                           const char *dataset_type,
                           const char *timestamp,
                           const char *status) {
  write_csv_field(file, algorithm->name);
  fprintf(file, ",%d,%d,%" PRIu32 ",", n, repetition, seed);
  write_csv_field(file, dataset_type);
  fputc(',', file);
  write_csv_field(file, timestamp);
  fputc(',', file);
  write_csv_field(file, __VERSION__);
  fputc(',', file);
  write_csv_field(file, COMPILATION_FLAGS);
  fputc(',', file);
  write_csv_field(file, status);
  fprintf(file, ",NA,NA,NA,NA,%d,0,NA,NA\n", algorithm->is_library_baseline);
}

void write_summary_row(FILE *file,
                       const SortAlgorithm *algorithm,
                       AlgorithmResult *result,
                       int n,
                       uint32_t seed,
                       const char *dataset_type,
                       const char *timestamp) {
  write_csv_field(file, algorithm->name);
  fprintf(file, ",%d,%" PRIu32 ",", n, seed);
  write_csv_field(file, dataset_type);
  fputc(',', file);
  write_csv_field(file, timestamp);
  fputc(',', file);
  write_csv_field(file, __VERSION__);
  fputc(',', file);
  write_csv_field(file, COMPILATION_FLAGS);

  if (result->skipped || result->runs == 0) {
    fprintf(file, ",0,");
    write_csv_field(file, result->invalid ? "INVALID" : "SKIPPED");
    fprintf(file, ",NA,NA,NA,NA,NA,NA,NA,NA\n");
    return;
  }

  TimeStats stats = calculate_time_stats(result->times, result->runs);

  fprintf(file,
          ",%d,",
          result->runs);
  write_csv_field(file, "OK");
  fprintf(file,
          ",%.12f,%.12f,%.12f,%.12f,%.12f,%" PRIu64 ",%" PRIu64 ",%" PRIu64 "\n",
          stats.mean,
          stats.median,
          stats.stddev,
          stats.min,
          stats.max,
          result->comparisons / (uint64_t)result->runs,
          result->swaps / (uint64_t)result->runs,
          result->movements / (uint64_t)result->runs);
}
