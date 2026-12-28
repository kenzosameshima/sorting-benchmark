#include "common.h"

static void heapify(Image arr[], int n, int i, Metrics *metrics) {
  /* A leaf has no children. Returning here also keeps 2 * i + 2 within int. */
  if (i >= n / 2) {
    return;
  }

  int largest = i;
  int l = 2 * i + 1;
  int r = 2 * i + 2;

  if (l < n) {
    COUNT(metrics->comparisons, 1);
    if (arr[l].size > arr[largest].size) {
      largest = l;
    }
  }

  if (r < n) {
    COUNT(metrics->comparisons, 1);
    if (arr[r].size > arr[largest].size) {
      largest = r;
    }
  }

  if (largest != i) {
    swap_images_counted(&arr[i], &arr[largest], metrics);
    heapify(arr, n, largest, metrics);
  }
}

void heap_sort(Image arr[], int n, Metrics *metrics) {
  reset_metrics(metrics);

  if (n <= 1) {
    return;
  }

  for (int i = n / 2; i > 0; i--) {
    heapify(arr, n, i - 1, metrics);
  }

  for (int i = n; i > 1; i--) {
    int last = i - 1;
    swap_images_counted(&arr[0], &arr[last], metrics);
    heapify(arr, last, 0, metrics);
  }
}
