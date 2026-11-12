#ifndef RING_H
#define RING_H
#include <stddef.h>
#define RING_CAPACITY 4
struct ring { int values[RING_CAPACITY]; size_t head, size; };
void ring_init(struct ring *ring);
int ring_push(struct ring *ring, int value);
int ring_pop(struct ring *ring, int *value);
#endif
