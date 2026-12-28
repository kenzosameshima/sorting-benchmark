#ifndef UTILS_H
#define UTILS_H

#include <stddef.h>

#include "sorting.h"

/* Like malloc(count * element_size), but NULL if the product overflows size_t. */
void *checked_malloc_array(size_t count, size_t element_size);
int is_sorted_by_size(const Image images[], int n);

#endif
