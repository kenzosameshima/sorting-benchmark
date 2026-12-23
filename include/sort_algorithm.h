#ifndef SORT_ALGORITHM_H
#define SORT_ALGORITHM_H

#include <stddef.h>

#include "sorting.h"

typedef void (*SortAlgorithmFunction)(Image arr[],
                                      int n,
                                      Image temp[],
                                      Metrics *metrics);

typedef struct {
  const char *name;
  const char *description;
  SortAlgorithmFunction sort;
  int is_quadratic;
  int is_stable;
  int needs_temp_buffer;
  int is_library_baseline;
} SortAlgorithm;

// The same algorithms in the same order. The first list counts operations; the
// second leaves its metrics at zero and is the one to time.
const SortAlgorithm *get_sort_algorithms(size_t *count);
const SortAlgorithm *get_uncounted_sort_algorithms(size_t *count);

#endif
