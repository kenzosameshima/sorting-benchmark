#include "utils.h"

int is_sorted_by_size(const Image images[], int n) {
  for (int i = 1; i < n; i++) {
    if (images[i - 1].size > images[i].size) {
      return 0;
    }
  }

  return 1;
}
