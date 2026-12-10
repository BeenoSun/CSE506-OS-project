"""Read the original B3 loader's line-buffered records without touching its BPF maps."""
from collections import Counter
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from benchmark_e2e_policy import FROZEN, LOADER_DIGESTS, verify_attachment


# The original BPF program numbers model TCP and hook-exit candidates 1 and 2.
# The controller numbers the corresponding model/continuation windows 1 and 3.
READINESS = {1: "RESPONSE_READY", 2: "REQUEST_READY"}
OPENING = {1: ("pre_model", 1), 3: ("tool_ok", 2)}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def number(row, key, *, positive=False):
    value = row.get(key)
    require(type(value) is int and int(positive) <= value < 2**64,
            "invalid numeric scheduler evidence")
    return value


class SchedulerFeed:
    """Consume complete records in file order. Only screened values leave the feed."""

    def __init__(self):
        self.attached = False
        self.watches = {}
        self._header = self._stats = self._terminal = self._detached = None
        self._stats_seen = 0
        self._openers = {}
        self._epochs = {}
        self._events = Counter()

    def _control(self, row):
        require(row.get("result") == "OK", "loader rejected a control marker")
        pid = number(row, "target_pid", positive=True)
        birth = number(row, "start_ticks", positive=True)
        action = row.get("action")
        if action == "WATCH":
            require(row["type"] == "runtime_marker" and number(row, "sender_uid") == 0
                    and pid not in self.watches, "invalid native watch registration")
            self.watches[pid] = birth
            return
        require(self.watches.get(pid) == birth, "control marker does not match a watched process")

        if action == "POLICY" and row["type"] == "policy_marker":
            # Keep only the latest authenticated lifecycle opener per native TGID.
            # A single helper may issue END before BEGIN at the same hook entry.
            self._openers.pop(pid, None)
            if row.get("boundary") in ("pre_model", "tool_ok"):
                self._openers[pid] = (row["boundary"], number(row, "sender_uid", positive=True),
                                      number(row, "sender_pid", positive=True),
                                      number(row, "sender_start_ticks", positive=True),
                                      number(row, "hook_entry_ns", positive=True))
        elif action == "BEGIN" and row["type"] == "runtime_marker":
            epoch = number(row, "preference_epoch")
            if not epoch:
                return
            phase = number(row, "phase", positive=True)
            require(phase in OPENING, "preference opened outside a readiness phase")
            boundary, candidate = OPENING[phase]
            opener = number(row, "opener_pid", positive=True)
            require(epoch == number(row, "window_id", positive=True) and epoch not in self._epochs
                    and opener == number(row, "sender_pid", positive=True)
                    and self._openers.pop(pid, None) == (boundary, number(row, "sender_uid", positive=True),
                        opener, number(row, "opener_start_ticks", positive=True),
                        number(row, "hook_entry_ns", positive=True)),
                    "preference epoch does not match an authenticated lifecycle opener")
            # Ring delivery is asynchronous. A late record can refer to an earlier
            # epoch whose lifetime identity remains valid after a newer BEGIN.
            self._epochs[epoch] = (pid, birth, candidate)

    def consume(self, row):
        kind = row.get("type")
        if kind == "attached":
            require(not self.attached, "duplicate scheduler attachment")
            verify_attachment(row, "refined")
            self._header, self.attached = row, True
        elif kind in ("policy_marker", "runtime_marker"):
            self._control(row)
        elif kind == "stats":
            require(self.attached and self._terminal is None, "unexpected scheduler statistics boundary")
            stats = row["stats"]
            for key in ("normal_enqueue", "policy_admissions"):
                require(number(stats, key) >= (self._stats[key] if self._stats else 0),
                        "scheduler counters decreased")
            require(number(stats, "boost_request_ready") == number(stats, "boost_response_ready") == 0,
                    "unexpected synthetic admissions in B3")
            self._stats = stats
            self._stats_seen += 1
        elif kind == "policy_event":
            event = row.get("kind")
            if event in ("activate", "refresh", "admit"):
                candidate = number(row, "candidate", positive=True)
                pid, birth = number(row, "pid", positive=True), number(row, "start_ticks", positive=True)
                epoch = number(row, "window_id", positive=True)
                require(self._epochs.get(epoch) == (pid, birth, candidate) and candidate in READINESS,
                        "policy event does not match its authenticated native epoch")
                require(event != "refresh" or candidate == 1, "unexpected request refresh")
                self._events[candidate, event] += 1
                if event != "admit":
                    return dict(kind=event, readiness=READINESS[candidate], pid=pid,
                                start_ticks=birth, window_id=epoch)
        elif kind == "policy_accounting":
            require(self._terminal is None and self._stats is not None, "invalid terminal accounting boundary")
            self._terminal = row
        elif kind == "detached":
            require(self._detached is None, "duplicate scheduler detachment")
            self._detached = row
        return None

    def snapshot(self):
        # The stats are the latest ~1 s kernel map snapshots. Their separate
        # per-CPU key reads can interleave with enqueue. Check sums only at rest.
        return dict(response_ready=self._events[1, "activate"] + self._events[1, "refresh"],
                    request_ready=self._events[2, "activate"],
                    normal_admissions=self._stats["normal_enqueue"] if self._stats is not None else None,
                    preferred_admissions=self._stats["policy_admissions"] if self._stats is not None else None)

    def finish(self, arm):
        """Reconcile the split readiness ring and both DSQs after detach and ring drain."""
        require(arm.get("source_commit") == FROZEN and arm.get("loader_sha256") in LOADER_DIGESTS
                and self.attached and self._header == arm.get("attached"),
                "original B3 loader identity is unverified")
        require(self._stats is not None and self._stats == arm.get("final_stats")
                and self._terminal and self._terminal == arm.get("policy_accounting")
                and self._terminal.get("complete") is True and arm.get("cleanup_ok") is True
                and self._detached and self._detached == arm.get("detached")
                and self._detached.get("normal") is True, "terminal scheduler validation unavailable")
        totals = self.snapshot()
        activations = self._events[1, "activate"] + self._events[2, "activate"]
        preferred = totals["preferred_admissions"]
        enqueues = totals["normal_admissions"] + preferred
        require(activations == number(self._stats, "policy_activations")
                and self._events[1, "refresh"] == number(self._stats, "policy_refreshes")
                and self._events[1, "admit"] + self._events[2, "admit"] == preferred
                == number(self._terminal, "policy_admissions") == number(self._terminal, "traced_admissions")
                and enqueues == number(self._stats, "enqueue") == number(self._terminal, "enqueues")
                == number(self._terminal, "accounted_enqueues") and number(self._stats, "policy_dropped") == 0
                and number(self._stats, "policy_conflicts") == 0, "scheduler queue or readiness counters disagree")
        require(min(totals["response_ready"], totals["request_ready"], preferred) > 0,
                "rehearsal lacks observed readiness or preferential admissions")
        return dict(**totals, activations=activations, response_refreshes=self._events[1, "refresh"],
                    response_admissions=self._events[1, "admit"], request_admissions=self._events[2, "admit"],
                    stats_samples=self._stats_seen, enqueues=enqueues, reconciled=True)
