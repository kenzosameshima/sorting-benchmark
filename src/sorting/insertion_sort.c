#include "sorting.h"

void insertion_sort(Image arr[], int n, Metrics *metrics) {
  reset_metrics(metrics);

  for (int i = 1; i < n; i++) {
    Image key = arr[i];
    int j = i - 1;
    COUNT(metrics->movements, 1);

    while (j >= 0) {
      COUNT(metrics->comparisons, 1);
      if (arr[j].size > key.size) {
        arr[j + 1] = arr[j];
        COUNT(metrics->movements, 1);
        j--;
      } else {
        break;
      }
    }

    arr[j + 1] = key;
    COUNT(metrics->movements, 1);
  }
}
