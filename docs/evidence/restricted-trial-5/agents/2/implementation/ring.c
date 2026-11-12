#include "ring.h"

void ring_init(struct ring *ring)
{
    ring->head = 0;
    ring->size = 0;
}

int ring_push(struct ring *ring, int value)
{
    if (ring->size == RING_CAPACITY) return -1;
    ring->values[(ring->head + ring->size) % RING_CAPACITY] = value;
    ring->size++;
    return 0;
}

int ring_pop(struct ring *ring, int *value)
{
    if (!ring->size) return -1;
    *value = ring->values[ring->head];
    ring->head = (ring->head + 1) % RING_CAPACITY;
    ring->size--;
    return 0;
}
