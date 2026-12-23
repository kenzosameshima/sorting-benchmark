#ifndef SORTING_H
#define SORTING_H

#include "metrics.h"

// Struct simulating satellite images
typedef struct {
  int id;
  int size;  // sort key
} Image;

/* The uncounted build needs names of its own. Add every new algorithm here. */
#if !SB_COUNTING
#define bubble_sort bubble_sort_uncounted
#define selection_sort selection_sort_uncounted
#define insertion_sort insertion_sort_uncounted
#define quick_sort quick_sort_uncounted
#define quick_sort_naive quick_sort_naive_uncounted
#define merge_sort merge_sort_uncounted
#define heap_sort heap_sort_uncounted
#define radix_sort radix_sort_uncounted
#define shell_sort shell_sort_uncounted
#define qsort_libc qsort_libc_uncounted
#define std_sort std_sort_uncounted
#define std_stable_sort std_stable_sort_uncounted
#endif

// Algorithm prototypes
void bubble_sort(Image arr[], int n, Metrics *metrics);
void selection_sort(Image arr[], int n, Metrics *metrics);
void insertion_sort(Image arr[], int n, Metrics *metrics);
void quick_sort(Image arr[], int n, Metrics *metrics);
void quick_sort_naive(Image arr[], int n, Metrics *metrics);
void merge_sort(Image arr[], int n, Image temp[], Metrics *metrics);
void heap_sort(Image arr[], int n, Metrics *metrics);
void radix_sort(Image arr[], int n, Image temp[], Metrics *metrics);
void shell_sort(Image arr[], int n, Metrics *metrics);
void qsort_libc(Image arr[], int n, Metrics *metrics);
void std_sort(Image arr[], int n, Metrics *metrics);
void std_stable_sort(Image arr[], int n, Metrics *metrics);

#endif
