#ifndef METRICS_H
#define METRICS_H

#include <stdint.h>

/*
 * The sorting sources are compiled twice from the same code: once counting
 * operations and once, with SB_COUNTING=0, for the timed runs, where the
 * counters would distort the time by a different amount per algorithm.
 */
#ifndef SB_COUNTING
#define SB_COUNTING 1
#endif

#if SB_COUNTING
#define COUNT(counter, amount) ((counter) += (amount))
#else
#define COUNT(counter, amount) ((void)(counter))
#endif

typedef struct {
  uint64_t comparisons;
  uint64_t swaps;
  uint64_t movements;
} Metrics;

void reset_metrics(Metrics *m);

#endif
