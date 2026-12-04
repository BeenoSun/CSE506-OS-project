"""Estimate exact stack-ID reuse within one verified observer attachment."""


def known_stack_sequences(pairs):
    """Return wakes whose stack ID appeared in an earlier enqueue record.

    The loader could start resolving an ID when its first enqueue is emitted.
    This replay assumes instant delivery, symbolization and map publication. It
    bounds coverage for a hypothetical per-attachment cache. Capture-only trials
    resolve symbols after detach. Capture errors never warm the cache.
    """
    first_enqueue = {}
    for pair in pairs:
        enqueue = pair['enqueue']
        stack = enqueue['wake_stack_id']
        if stack >= 0:
            first_enqueue[stack] = min(first_enqueue.get(stack, enqueue['ts_ns']),
                                       enqueue['ts_ns'])

    return {pair['enqueue']['seq'] for pair in pairs
            if pair['enqueue']['wake_stack_id'] >= 0
            and first_enqueue[pair['enqueue']['wake_stack_id']] < pair['enqueue']['waking_ns']}
