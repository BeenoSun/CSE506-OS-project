"""Validate the paired dispatch counts against their original per-queue marginals."""
from collections import Counter
import json

from queue_depths import LAST_BIN, QUEUES, summarize_queue_depths, verify_queue_cpus

CAP = 16
ORDER = ("preferred_shorter", "equal", "preferred_longer")


def checked(condition, reason):
    if not condition:
        raise ValueError(reason)


def paired_counts(joint, both, marginals):
    """Verify positive integer bins and exact comparisons, including the double overflow."""
    checked(joint["overflow_bin"] == CAP and type(both) is int and both >= 0, "invalid paired depth header")
    cells = Counter()
    visible = Counter()
    for normal, preferred, count in joint["cells"]:
        checked(all(type(x) is int and 1 <= x <= CAP for x in (normal, preferred))
                and type(count) is int and count > 0 and (normal, preferred) not in cells,
                "invalid or duplicate joint bin")
        cells[normal, preferred] = count
        if (normal, preferred) != (CAP, CAP):
            key = "equal" if preferred == normal else "preferred_shorter" if preferred < normal else "preferred_longer"
            visible[key] += count
    checked(sum(cells.values()) == both, "joint count differs from both-nonempty")
    for axis, queue in enumerate(QUEUES):
        raw = marginals[queue]
        checked(len(raw) == LAST_BIN + 1 and all(type(x) is int and x >= 0 for x in raw)
                and raw[0] == 0 and sum(raw) == both, "invalid conditional marginal")
        projected = Counter()
        for pair, count in cells.items():
            projected[pair[axis]] += count
        expected = {i: raw[i] if i < CAP else sum(raw[CAP:]) for i in range(1, CAP + 1)}
        checked(all(projected[i] == n for i, n in expected.items()), "joint projection differs from marginal")
    checked(all(type(joint[k]) is int and joint[k] >= visible[k] for k in ORDER)
            and sum(joint[k] for k in ORDER) == both, "exact ordering contradicts the paired bins")
    return cells


def read_log(path, arm, target_cpu):
    """Read only queue rows from the private loader log and reconcile every CPU after detach."""
    per_cpu, totals = [], []
    with path.open() as stream:
        for line in stream:
            if line.startswith('{"type":"queue_depth'):
                row = json.loads(line)
                (per_cpu if row["type"] == "queue_depth_cpu" else totals).append(row)
    checked(len(totals) == 1, "expected one aggregate queue record")
    total, = totals
    summarize_queue_depths(totals, arm["final_stats"]["dispatch"])
    verified = verify_queue_cpus(per_cpu, total, target_cpu)
    checked(all(total[k] == arm["queue_depths"][k] for k in ("samples", "both_nonempty", "read_errors", "max")),
            "native trial receipt differs from final queue record")
    pooled, order = Counter(), Counter()
    for cpu in per_cpu:
        pooled.update(paired_counts(cpu["joint"], cpu["both_nonempty"], cpu["both"]))
        order.update({k: cpu["joint"][k] for k in ORDER})
    checked(pooled == paired_counts(total["joint"], total["both_nonempty"], total["both"])
            and all(order[k] == total["joint"][k] for k in ORDER), "per-CPU paired counts differ from aggregate")
    return {**{k: total[k] for k in ("samples", "both_nonempty", "read_errors", "joint", "both", "max")},
            "cpus_reconciled": verified["cpus"]}

