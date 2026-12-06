"""Verify and pool paired normal/preferred DSQ occupancy samples at dispatch."""
from verify_real_demo import integer, require


LAST_BIN = 64
TIMING_STRIDE = 64
COHORTS = ('all', 'both')
QUEUES = ('normal', 'preferred')


def _distribution(hist, maximum):
    count = sum(hist)
    result = {'n': count, 'max': maximum if count else None,
              'last_bin_samples': hist[LAST_BIN]}
    for name, percent in (('p50', 50), ('p95', 95)):
        result[name] = None
        if not count:
            continue
        rank = (count * percent + 99) // 100
        cumulative = 0
        for depth, frequency in enumerate(hist):
            cumulative += frequency
            if cumulative >= rank:
                if depth < LAST_BIN or maximum == LAST_BIN:
                    result[name] = depth
                elif rank == count:
                    result[name] = maximum
                else:
                    # This bin represents every depth at or above LAST_BIN.
                    result[name + '_bounds'] = [LAST_BIN, maximum]
                break
    return result


def _merge_rows(rows, dispatches, per_cpu=False):
    """Check and pool raw bin counts. Per-CPU rows omit CPUs with zero calls."""
    require(integer(dispatches), 'invalid dispatch total')
    histograms = {c: {q: [0] * (LAST_BIN + 1) for q in QUEUES} for c in COHORTS}
    maxima = {c: {q: 0 for q in QUEUES} for c in COHORTS}
    total = both = empty = timed = elapsed = largest_ns = 0
    have_rows = False
    for row in rows:
        have_rows = True
        require(isinstance(row, dict) and row.get('type') == ('queue_depth_cpu' if per_cpu else 'queue_depths') and
                integer(row.get('last_bin')) and row['last_bin'] == LAST_BIN,
                'invalid queue histogram schema')
        require(integer(row.get('read_errors')) and row['read_errors'] == 0,
                'queue depth read failed')
        n, b = row.get('samples'), row.get('both_nonempty')
        require(integer(n) and integer(b) and b <= n, 'invalid queue sample counts')
        timing = row.get('timing')
        require(isinstance(timing, dict) and integer(timing.get('stride')) and
                timing['stride'] == TIMING_STRIDE, 'invalid timing stride')
        t, ns, peak = (timing.get(k) for k in ('samples', 'total_ns', 'max_ns'))
        require(integer(t) and integer(timing.get('expected_samples')) and
                t == timing['expected_samples'] and (n + TIMING_STRIDE - 1) // TIMING_STRIDE <= t <= n,
                'queue timing differs from per-CPU dispatch sampling')
        if per_cpu:
            require(integer(row.get('cpu')) and n > 0 and t == (n + TIMING_STRIDE - 1) // TIMING_STRIDE,
                    'invalid per-CPU dispatch sampling')
        require(integer(ns) and integer(peak) and bool(t) == bool(peak) and peak <= ns <= t * peak,
                'invalid queue timing totals')
        timed += t
        elapsed += ns
        largest_ns = max(largest_ns, peak)
        require(isinstance(row.get('max'), dict), 'missing queue maxima')
        for cohort, expected in (('all', n), ('both', b)):
            require(isinstance(row.get(cohort), dict) and
                    isinstance(row['max'].get(cohort), dict), 'missing queue cohort')
            for queue in QUEUES:
                bins = row[cohort].get(queue)
                require(isinstance(bins, list) and len(bins) == LAST_BIN + 1 and
                        all(integer(v) for v in bins) and sum(bins) == expected,
                        'invalid queue histogram counts')
                maximum = row['max'][cohort].get(queue)
                require(integer(maximum), 'invalid queue maximum')
                last = max((i for i, v in enumerate(bins) if v), default=0)
                require(last == min(maximum, LAST_BIN), 'queue maximum disagrees with bins')
                if cohort == 'both':
                    require(bins[0] == 0 and all(v <= a for v, a in zip(bins, row['all'][queue])),
                            'invalid both-nonempty subpopulation')
                    all_max = row['max']['all'][queue]
                    require(maximum <= all_max and (maximum == all_max or
                            bins[min(all_max, LAST_BIN)] < row['all'][queue][min(all_max, LAST_BIN)]),
                            'inconsistent queue cohort maxima')
                maxima[cohort][queue] = max(maxima[cohort][queue], maximum)
                pooled = histograms[cohort][queue]
                for i, v in enumerate(bins):
                    pooled[i] += v
        zero_normal, zero_preferred = (row['all'][q][0] for q in QUEUES)
        both_zero = zero_normal + zero_preferred + b - n
        require(0 <= both_zero <= min(zero_normal, zero_preferred), 'inconsistent joint emptiness')
        total += n
        both += b
        empty += both_zero
    require((have_rows or per_cpu) and total == dispatches, 'queue samples differ from dispatch count')
    result = {'samples': total, 'both_nonempty': both, 'both_empty': empty,
              'both_nonempty_fraction': both / total if total else None,
              'timing': {'stride': TIMING_STRIDE, 'samples': timed, 'total_ns': elapsed,
                         'mean_ns': elapsed / timed if timed else None,
                         'max_ns': largest_ns if timed else None}}
    for cohort in COHORTS:
        result[cohort] = {q: _distribution(histograms[cohort][q], maxima[cohort][q]) for q in QUEUES}
    return result, histograms, maxima


def summarize_queue_depths(rows, dispatches):
    """Pool aggregate loader rows against the sum of the final dispatch counts."""
    return _merge_rows(rows, dispatches)[0]


def summarize_cpu_queue_depths(cpu_rows, target_cpu):
    """Pool one CPU's rows across verified attachments, weighted by dispatches."""
    require(integer(target_cpu), 'invalid target CPU')
    selected = [r for r in cpu_rows if r.get('cpu') == target_cpu]
    require(all(integer(r.get('samples')) for r in selected), 'invalid per-CPU dispatch count')
    return _merge_rows(selected, sum(r['samples'] for r in selected), per_cpu=True)[0]


def verify_queue_cpus(cpu_rows, aggregate, target_cpu):
    """Reconcile every CPU's bins, extrema and timed samples with its attachment."""
    require(isinstance(aggregate, dict) and integer(aggregate.get('samples')), 'invalid queue aggregate')
    cpu_rows = list(cpu_rows)
    require(all(isinstance(r, dict) and integer(r.get('cpu')) for r in cpu_rows), 'invalid queue CPU')
    cpus = [r['cpu'] for r in cpu_rows]
    require(len(set(cpus)) == len(cpus), 'duplicate dispatch queue CPU')
    merged = _merge_rows(cpu_rows, aggregate['samples'], per_cpu=True)
    require(merged == _merge_rows([aggregate], aggregate['samples']),
            'per-CPU queue data disagree with aggregate')
    return {'cpus': sorted(cpus), 'target_cpu': target_cpu,
            'target': summarize_cpu_queue_depths(cpu_rows, target_cpu)}
