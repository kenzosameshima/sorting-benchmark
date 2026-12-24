#include "common.h"

/* Ranges with more elements than this take their pivot from random positions. In shorter ones a bad
 * pivot costs little and drawing three numbers would cost more. */
#define FIXED_PIVOT_MAX_COUNT 32

/* Xorshift. Every sort starts from the same state, so its counters are reproducible. */
static int random_index(int low, int high, uint32_t *state) {
  uint64_t count = (uint64_t)(high - low) + 1U;

  *state ^= *state << 13;
  *state ^= *state >> 17;
  *state ^= *state << 5;
  return low + (int)((*state * count) >> 32);
}

static int median_of_three(Image arr[], int a, int b, int c, Metrics *metrics) {
  COUNT(metrics->comparisons, 1);
  if (arr[a].size > arr[b].size) {
    int temp = a;
    a = b;
    b = temp;
  }

  /* Now arr[a] <= arr[b]. Only the larger of a and c matters from here on. */
  COUNT(metrics->comparisons, 1);
  if (arr[a].size > arr[c].size) {
    c = a;
  }

  /* The median is the smaller of b and that larger value. */
  COUNT(metrics->comparisons, 1);
  if (arr[b].size > arr[c].size) {
    b = c;
  }

  return b;
}

/* The pivot stays in place and elements already on the right side do not move, so ordered input stays
 * ordered. Random positions keep regular patterns, such as several ascending runs, from producing one
 * bad pivot after another. */
static void partition_3way(Image arr[], int low, int high, int *lt, int *gt, uint32_t *state, Metrics *metrics) {
  int a = low;
  int b = low + (high - low) / 2;
  int c = high;

  if (high - low >= FIXED_PIVOT_MAX_COUNT) {
    a = random_index(low, high, state);
    b = random_index(low, high, state);
    c = random_index(low, high, state);
  }
  Image pivot = arr[median_of_three(arr, a, b, c, metrics)];
  COUNT(metrics->movements, 1);

  *lt = low;
  *gt = high;
  int i = low;

  while (i <= *gt) {
    COUNT(metrics->comparisons, 1);
    if (arr[i].size < pivot.size) {
      if (*lt != i) {
        swap_images_counted(&arr[*lt], &arr[i], metrics);
      }
      (*lt)++;
      i++;
      continue;
    }

    COUNT(metrics->comparisons, 1);
    if (arr[i].size > pivot.size) {
      while (i < *gt) {
        COUNT(metrics->comparisons, 1);
        if (arr[*gt].size <= pivot.size) {
          swap_images_counted(&arr[i], &arr[*gt], metrics);
          break;
        }
        (*gt)--;
      }
      (*gt)--;
    } else {
      i++;
    }
  }
}

static void quick_sort_impl(Image arr[], int low, int high, uint32_t *state, Metrics *metrics) {
  while (low < high) {
    int lt;
    int gt;
    int left_size;
    int right_size;

    partition_3way(arr, low, high, &lt, &gt, state, metrics);
    left_size = lt - low;
    right_size = high - gt;

    if (left_size < right_size) {
      quick_sort_impl(arr, low, lt - 1, state, metrics);
      low = gt + 1;
    } else {
      quick_sort_impl(arr, gt + 1, high, state, metrics);
      high = lt - 1;
    }
  }
}

void quick_sort(Image arr[], int n, Metrics *metrics) {
  uint32_t state = 0x9E3779B9U;

  reset_metrics(metrics);

  if (n <= 1) {
    return;
  }

  quick_sort_impl(arr, 0, n - 1, &state, metrics);
}
