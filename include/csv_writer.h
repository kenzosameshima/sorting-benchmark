#ifndef CSV_WRITER_H
#define CSV_WRITER_H

#include <stdint.h>
#include <stdio.h>

#include "sort_algorithm.h"
#include "statistics.h"

typedef struct {
  FILE *runs;
  FILE *summary;
} ResultFiles;

/* Succeeds if the directory exists afterwards; if not, reports why. */
int ensure_output_directory(const char *path);
int open_result_files(ResultFiles *files, const char *directory);
void close_result_files(ResultFiles *files);
/* Checks the path of a dataset file and creates its directory, but writes no file. */
int prepare_dataset_file(const char *directory, const char *dataset, int n);
int write_dataset_csv(const char *directory, const char *dataset, int n, const Image images[]);
void write_result_headers(const ResultFiles *files);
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
                   const Metrics *metrics);
void write_skipped_run_row(FILE *file,
                           const SortAlgorithm *algorithm,
                           int n,
                           int repetition,
                           uint32_t seed,
                           const char *dataset_type,
                           const char *timestamp,
                           const char *status);
void write_summary_row(FILE *file,
                       const SortAlgorithm *algorithm,
                       AlgorithmResult *result,
                       int n,
                       uint32_t seed,
                       const char *dataset_type,
                       const char *timestamp);

#endif
