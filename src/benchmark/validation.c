#include "validation.h"

#include "utils.h"

int has_valid_id_permutation(const Image images[], int n, int scratch[]) {
  if (n < 0) {
    return 0;
  }

  for (int i = 0; i < n; i++) {
    scratch[i] = 0;
  }

  for (int i = 0; i < n; i++) {
    int id = images[i].id;

    if (id < 0 || id >= n || scratch[id] != 0) {
      return 0;
    }

    scratch[id] = 1;
  }

  return 1;
}

/* Each id must still carry the key it had in the input. Ids are looked up
 * rather than used as positions because datasets are shuffled. */
static int has_original_keys(const Image original[], const Image sorted[], int n, int size_by_id[]) {
  for (int i = 0; i < n; i++) {
    size_by_id[original[i].id] = original[i].size;
  }

  for (int i = 0; i < n; i++) {
    if (sorted[i].size != size_by_id[sorted[i].id]) {
      return 0;
    }
  }

  return 1;
}

int validate_sorted_images(const Image original[], const Image sorted[], int n, int scratch[]) {
  return is_sorted_by_size(sorted, n) && has_valid_id_permutation(original, n, scratch) &&
         has_valid_id_permutation(sorted, n, scratch) &&
         has_original_keys(original, sorted, n, scratch);
}
