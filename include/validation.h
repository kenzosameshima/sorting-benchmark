#ifndef VALIDATION_H
#define VALIDATION_H

#include "sorting.h"

/* scratch holds n ints. They are passed in so that validating cannot fail for lack of memory. */
int has_valid_id_permutation(const Image images[], int n, int scratch[]);
int validate_sorted_images(const Image original[], const Image sorted[], int n, int scratch[]);

#endif
