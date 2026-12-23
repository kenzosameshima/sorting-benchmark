#include "validation.h"

#include <stdlib.h>

#include "utils.h"

int has_valid_id_permutation(const Image images[], int n) {
  unsigned char *seen;

  if (n < 0) {
    return 0;
  }

  if (n == 0) {
    return 1;
  }

  seen = calloc((size_t)n, sizeof(*seen));
  if (!seen) {
    return 0;
  }

  for (int i = 0; i < n; i++) {
    int id = images[i].id;

    if (id < 0 || id >= n || seen[id] != 0U) {
      free(seen);
      return 0;
    }

    seen[id] = 1U;
  }

  free(seen);
  return 1;
}

/* Each id must still carry the key it had in the input. Ids are looked up
 * rather than used as positions because datasets are shuffled. */
static int has_original_keys(const Image original[], const Image sorted[], int n) {
  int *size_by_id;
  int ok = 1;

  if (n == 0) {
    return 1;
  }

  size_by_id = malloc((size_t)n * sizeof(*size_by_id));
  if (!size_by_id) {
    return 0;
  }

  for (int i = 0; i < n; i++) {
    size_by_id[original[i].id] = original[i].size;
  }

  for (int i = 0; i < n && ok; i++) {
    ok = sorted[i].size == size_by_id[sorted[i].id];
  }

  free(size_by_id);
  return ok;
}

int validate_sorted_images(const Image original[], const Image sorted[], int n) {
  return is_sorted_by_size(sorted, n) && has_valid_id_permutation(original, n) &&
         has_valid_id_permutation(sorted, n) && has_original_keys(original, sorted, n);
}
