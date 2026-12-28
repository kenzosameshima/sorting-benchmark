#include "utils.h"

#include <stdint.h>
#include <stdlib.h>

static int checked_mul_size(size_t a, size_t b, size_t *out) {
  if (a != 0U && b > SIZE_MAX / a) {
    return 0;
  }

  *out = a * b;
  return 1;
}

void *checked_malloc_array(size_t count, size_t element_size) {
  size_t bytes;

  if (!checked_mul_size(count, element_size, &bytes)) {
    return NULL;
  }

  return malloc(bytes);
}

int is_sorted_by_size(const Image images[], int n) {
  for (int i = 1; i < n; i++) {
    if (images[i - 1].size > images[i].size) {
      return 0;
    }
  }

  return 1;
}
