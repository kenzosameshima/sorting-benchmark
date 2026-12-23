#include "csv_writer.h"

#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#ifdef _WIN32
#include <direct.h>
#define MKDIR(path) _mkdir(path)
#else
#include <sys/stat.h>
#include <sys/types.h>
#define MKDIR(path) mkdir(path, 0777)
#endif

#ifndef COMPILATION_FLAGS
#define COMPILATION_FLAGS "unknown"
#endif

static int ensure_output_directory(const char *path) {
  if (MKDIR(path) == 0 || errno == EEXIST) {
    return 1;
  }

  fprintf(stderr, "Failed to create output directory: %s\n", path);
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

int open_result_files(ResultFiles *files, const char *directory) {
  char runs_path[256];
  char summary_path[256];

  files->runs = NULL;
  files->summary = NULL;

  if (!path_fits(snprintf(runs_path, sizeof(runs_path), "%s/results.csv", directory),
                 sizeof(runs_path),
                 directory) ||
      !path_fits(snprintf(summary_path, sizeof(summary_path), "%s/summary.csv", directory),
                 sizeof(summary_path),
                 directory)) {
    return 0;
  }

  if (!ensure_output_directory(directory)) {
    return 0;
  }

  files->runs = fopen(runs_path, "w");
  if (!files->runs) {
    fprintf(stderr, "Failed to open detailed results file.\n");
    return 0;
  }

  files->summary = fopen(summary_path, "w");
  if (!files->summary) {
    fprintf(stderr, "Failed to open summary file.\n");
    fclose(files->runs);
    files->runs = NULL;
    return 0;
  }

  return 1;
}

int write_dataset_csv(const char *directory, const char *dataset, int n, const Image images[]) {
  char path[256];
  FILE *file;
  int write_failed;

  if (!path_fits(snprintf(path, sizeof(path), "%s/%s_%d.csv", directory, dataset, n),
                 sizeof(path),
                 directory)) {
    return 0;
  }

  if (!ensure_output_directory(directory)) {
    return 0;
  }

  file = fopen(path, "w");
  if (!file) {
    fprintf(stderr, "Failed to open dataset file: %s\n", path);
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

void close_result_files(ResultFiles *files) {
  if (files->runs) {
    fclose(files->runs);
    files->runs = NULL;
  }
  if (files->summary) {
    fclose(files->summary);
    files->summary = NULL;
  }
}

void write_result_headers(const ResultFiles *files) {
  fprintf(files->runs,
          "algorithm,size,rep,seed,dataset_type,timestamp,compiler,flags,status,time,"
          "comparisons,swaps,movements,library_baseline\n");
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
          ",%.9f,%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%d\n",
          elapsed_seconds,
          metrics->comparisons,
          metrics->swaps,
          metrics->movements,
          algorithm->is_library_baseline);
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
  fprintf(file, ",NA,NA,NA,NA,%d\n", algorithm->is_library_baseline);
}

void write_summary_row(FILE *file,
                       const SortAlgorithm *algorithm,
                       const AlgorithmResult *result,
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
          ",%.9f,%.9f,%.9f,%.9f,%.9f,%" PRIu64 ",%" PRIu64 ",%" PRIu64 "\n",
          stats.mean,
          stats.median,
          stats.stddev,
          stats.min,
          stats.max,
          result->comparisons / (uint64_t)result->runs,
          result->swaps / (uint64_t)result->runs,
          result->movements / (uint64_t)result->runs);
}
