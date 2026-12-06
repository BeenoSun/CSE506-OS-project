#!/usr/bin/env python3
"""Public disposable coding tasks with separate, bounded acceptance checks.

Fixtures contain no downloads, credentials or network clients. The acceptance
programs are never copied into the agent workspace. They are independent checks,
not a security boundary against a malicious agent that can read this repository.
Validation runs agent-modified code and therefore refuses effective UID zero.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time


def source(value):
    return textwrap.dedent(value).lstrip("\n")


WORKLOAD_NAMES = ("intervals", "ledger", "ringbuffer")
FILES = {
    "intervals": {
        "README.md": source('''
            # Closed interval normalization

            Fix `merge_intervals` in `intervals.py`. Given a list of integer
            `(start, end)` closed intervals, return a new sorted list of tuples
            merging all overlapping or touching intervals. For example,
            `[(5, 8), (1, 3), (3, 6)]` becomes `[(1, 8)]`.
            Preserve the caller's input and accept an empty list. Reject any
            interval with start > end by raising ValueError. Endpoints may be
            negative. Do not change the public function signature.

            Run `python3 -m unittest -v` before and after changes. Add regression
            tests for the bugs you find. Only the Python standard library is
            needed; do not install packages or access the network.
        '''),
        "intervals.py": source('''
            def merge_intervals(intervals):
                intervals.sort()
                merged = [list(intervals[0])]
                for start, end in intervals[1:]:
                    if start < merged[-1][1]:
                        merged[-1][1] = end
                    else:
                        merged.append([start, end])
                return [tuple(interval) for interval in merged]
        '''),
        "test_intervals.py": source('''
            import unittest
            from intervals import merge_intervals

            class IntervalTests(unittest.TestCase):
                def test_example(self):
                    self.assertEqual(merge_intervals([(5, 8), (1, 3), (3, 6)]), [(1, 8)])

                def test_empty(self):
                    self.assertEqual(merge_intervals([]), [])

                def test_disjoint(self):
                    self.assertEqual(merge_intervals([(1, 2), (5, 7)]), [(1, 2), (5, 7)])

            if __name__ == "__main__":
                unittest.main()
        '''),
    },
    "ledger": {
        "README.md": source('''
            # CSV account totals

            Repair `summarize` and the command-line program in `ledger.py`.
            `summarize(text)` reads CSV rows containing an account name and a
            dollar amount, returning `{account: integer_cents}`. Use normal CSV
            quoting rules (account names may contain commas); ignore empty rows.
            Amounts are signed decimal values with zero, one, or two fractional
            digits. Accumulate repeated accounts exactly, including negative
            amounts; retain accounts whose total is zero. Inputs are otherwise
            well formed and have no header. The function must return a dictionary.

            `python3 ledger.py` reads CSV from stdin and writes a JSON object with
            account keys in ascending order and integer-cent totals. Do not change
            the public function signature. Run `python3 -m unittest -v` before
            and after changes and add regression tests. Standard library only;
            no downloads or network calls.
        '''),
        "ledger.py": source('''
            import json
            import sys

            def summarize(text):
                totals = {}
                for line in text.splitlines():
                    account, amount = line.split(",")
                    totals[account] = int(float(amount) * 100)
                return totals

            if __name__ == "__main__":
                print(json.dumps(summarize(sys.stdin.read())))
        '''),
        "test_ledger.py": source('''
            import unittest
            from ledger import summarize

            class LedgerTests(unittest.TestCase):
                def test_accumulate(self):
                    self.assertEqual(summarize("food,1.20\\nfood,2.05\\n"), {"food": 325})

                def test_two_accounts(self):
                    self.assertEqual(summarize("books,5.00\\nfood,2\\n"), {"books": 500, "food": 200})

                def test_empty(self):
                    self.assertEqual(summarize(""), {})

            if __name__ == "__main__":
                unittest.main()
        '''),
    },
    "ringbuffer": {
        "README.md": source('''
            # Fixed-capacity integer ring buffer

            Fix `ring.c` without changing `ring.h`. A newly initialized buffer is
            empty. `ring_push` returns 0 on success and -1 when all four slots are
            occupied; a failed push leaves the queue unchanged. `ring_pop`
            returns 0 and writes the oldest value on success, or returns -1
            without changing its output argument when empty. Pushing/popping
            repeatedly must wrap correctly and preserve FIFO order. All pointer
            arguments are valid and initialized by the caller.

            Run `make test` before and after changes; add regression tests.
            The C compiler and make are preinstalled. No packages, downloads or
            network access are needed. A foreground parallel build is allowed.
        '''),
        "ring.h": source('''
            #ifndef RING_H
            #define RING_H
            #include <stddef.h>
            #define RING_CAPACITY 4
            struct ring { int values[RING_CAPACITY]; size_t head, size; };
            void ring_init(struct ring *ring);
            int ring_push(struct ring *ring, int value);
            int ring_pop(struct ring *ring, int *value);
            #endif
        '''),
        "ring.c": source('''
            #include "ring.h"

            void ring_init(struct ring *ring)
            {
                ring->head = 0;
                ring->size = 0;
            }

            int ring_push(struct ring *ring, int value)
            {
                if (ring->size == RING_CAPACITY - 1) return -1;
                ring->values[(ring->head + ring->size) % RING_CAPACITY] = value;
                ring->size++;
                return 0;
            }

            int ring_pop(struct ring *ring, int *value)
            {
                if (!ring->size) return -1;
                *value = ring->values[ring->head];
                ring->head++;
                ring->size--;
                return 0;
            }
        '''),
        "test_ring.c": source('''
            #include <assert.h>
            #include "ring.h"

            int main(void)
            {
                struct ring ring;
                int value = 123;
                ring_init(&ring);
                assert(ring_pop(&ring, &value) == -1 && value == 123);
                for (int i = 0; i < RING_CAPACITY; i++)
                    assert(ring_push(&ring, i) == 0);
                for (int i = 0; i < RING_CAPACITY; i++) {
                    assert(ring_pop(&ring, &value) == 0);
                    assert(value == i);
                }
                return 0;
            }
        '''),
        "Makefile": "CC ?= cc\nCFLAGS ?= -O2 -Wall -Wextra -Werror -std=c11\n\n.PHONY: test clean\ntest: test_ring\n\t./test_ring\n\ntest_ring: ring.c ring.h test_ring.c\n\t$(CC) $(CFLAGS) ring.c test_ring.c -o $@\n\nclean:\n\trm -f test_ring\n",
    },
}
IMPLEMENTATIONS = {"intervals": ("intervals.py",), "ledger": ("ledger.py",),
                   "ringbuffer": ("ring.c", "ring.h")}
PUBLIC_COMMANDS = {"intervals": "python3 -m unittest -v", "ledger": "python3 -m unittest -v",
                   "ringbuffer": "make test"}

REPLAY_CONTRACT_PROFILE = "replay-public-contract-v1"
REPLAY_LEDGER_PROFILE = "replay-ledger-json-object-v2"
API_INTERVALS_PROFILE = "api-intervals-closed-endpoints-v1"
REPLAY_FIXTURE_PROFILES = {"intervals": REPLAY_CONTRACT_PROFILE, "ledger": REPLAY_LEDGER_PROFILE}

REPLAY_PUBLIC_TESTS = {
    "intervals": source('''
        import unittest
        from intervals import merge_intervals


        class PublicContract(unittest.TestCase):
            def test_preserves_original_order(self):
                data = [(23, 27), (-16, -12), (9, 11)]
                before = data.copy()
                self.assertEqual(merge_intervals(data), [(-16, -12), (9, 11), (23, 27)])
                self.assertEqual(data, before)

            def test_contained_ranges_preserve_outer_endpoint(self):
                self.assertEqual(merge_intervals([(-15, 17), (-4, 7), (12, 15)]), [(-15, 17)])
    '''),
    "ledger": source('''
        import json
        import subprocess
        import sys
        import unittest
        from ledger import summarize


        CSV = 'zinc,8\\n"red,blue",2.01\\n\\nzinc,-8.00\\n"red,blue",-0.4\\n'


        class PublicContract(unittest.TestCase):
            def test_signed_cents_quoted_account_and_zero(self):
                totals = summarize(CSV)
                self.assertEqual(totals, {"zinc": 0, "red,blue": 161})
                self.assertTrue(all(type(v) is int for v in totals.values()))

            def test_cli_sorts_accounts_and_retains_zero(self):
                run = subprocess.run([sys.executable, "ledger.py"], input=CSV, text=True,
                                     capture_output=True, timeout=3, check=True)
    '''),
}


_LEDGER_CLI_CHECKS = {
    REPLAY_CONTRACT_PROFILE: source('''
        pairs = json.loads(run.stdout, object_pairs_hook=list)
        self.assertEqual(pairs, [("red,blue", 161), ("zinc", 0)])
    '''),
    REPLAY_LEDGER_PROFILE: source('''
        totals = json.loads(run.stdout)
        self.assertIsInstance(totals, dict, "ledger.py must print a JSON object mapping account names to cents")
        self.assertEqual(list(totals.keys()), ["red,blue", "zinc"], "Print the object's keys in ascending order")
        self.assertEqual(totals, {"red,blue": 161, "zinc": 0})
    '''),
}


def fixture_files(name, profile=None):
    """Return all files visible to an agent at the start of the selected workload."""
    if name not in FILES:
        raise ValueError("unknown workload")
    if profile is None:
        return FILES[name].copy()
    if name == "intervals" and profile == API_INTERVALS_PROFILE:
        readme = FILES[name]["README.md"] + "\n" + source('''
            Two closed intervals touch when they share an endpoint. For example,
            [(10, 12), (12, 15)] merges to [(10, 15)]. A gap of one still
            separates [(10, 12), (13, 15)], so return those two intervals.
        ''')
        test = source('''
            import unittest
            from intervals import merge_intervals


            class PublicEndpointContract(unittest.TestCase):
                def test_shared_endpoint(self):
                    self.assertEqual(merge_intervals([(10, 12), (12, 15)]), [(10, 15)])

                def test_one_unit_gap(self):
                    self.assertEqual(merge_intervals([(10, 12), (13, 15)]), [(10, 12), (13, 15)])
        ''')
        return {**FILES[name], "README.md": readme, "test_replay_contract.py": test}
    if name == "ledger" and profile in _LEDGER_CLI_CHECKS:
        test = REPLAY_PUBLIC_TESTS[name] + textwrap.indent(_LEDGER_CLI_CHECKS[profile], "        ")
    elif name == "intervals" and profile == REPLAY_CONTRACT_PROFILE:
        test = REPLAY_PUBLIC_TESTS[name]
    else:
        raise ValueError("unknown fixture profile for workload")
    return {**FILES[name], "test_replay_contract.py": test}


# These independent acceptance programs are written only into a separate
# temporary validation directory after the agent process finishes.
ACCEPTANCE = {
    "intervals": source('''
        import copy
        from intervals import merge_intervals
        cases = [([], []), ([(3, 4), (1, 2)], [(1, 2), (3, 4)]),
                 ([(0, 10), (2, 3), (3, 6)], [(0, 10)]),
                 ([(3, 5), (-3, 0), (0, 3)], [(-3, 5)]),
                 ([(1, 1), (1, 1), (0, 1)], [(0, 1)]),
                 ([(7, 9), (1, 4), (4, 8), (-9, -8)], [(-9, -8), (1, 9)])]
        for data, wanted in cases:
            before = copy.deepcopy(data)
            got = merge_intervals(data)
            assert got == wanted and data == before
            assert isinstance(got, list) and all(isinstance(pair, tuple) for pair in got)
        for data in ([ (2, 1) ], [(0, 1), (9, 3)]):
            try:
                merge_intervals(data)
            except ValueError:
                pass
            else:
                raise AssertionError("reversed interval accepted")
    '''),
    "ledger": source('''
        import json
        import subprocess
        import sys
        from ledger import summarize
        cases = [("", {}), ("\\n\\n", {}),
                 ('"travel,work",0.29\\n"travel,work",-0.01\\n', {"travel,work": 28}),
                 ("x,1\\nx,-1.0\\ny,2.05\\nx,0.01\\ny,-0.05\\n", {"x": 1, "y": 200}),
                 ("z,0.29\\na,0.58\\nb,-0.29\\n", {"z": 29, "a": 58, "b": -29}),
                 ("zero,5.00\\nzero,-5\\n", {"zero": 0})]
        for text, wanted in cases:
            got = summarize(text)
            assert type(got) is dict and got == wanted
            assert all(type(value) is int for value in got.values())
        result = subprocess.run([sys.executable, "ledger.py"], input="z,2\\na,1\\n",
                                text=True, capture_output=True, timeout=3, check=True)
        pairs = json.loads(result.stdout, object_pairs_hook=list)
        assert pairs == [("a", 100), ("z", 200)]
    '''),
    "ringbuffer": source('''
        #include <assert.h>
        #include "ring.h"
        int main(void)
        {
            struct ring ring;
            int value = 123;
            ring_init(&ring);
            assert(ring_pop(&ring, &value) == -1 && value == 123);
            for (int round = 0; round < 20; round++) {
                for (int i = 0; i < RING_CAPACITY; i++)
                    assert(ring_push(&ring, round * 10 + i) == 0);
                assert(ring_push(&ring, 999) == -1);
                for (int i = 0; i < RING_CAPACITY; i++) {
                    assert(ring_pop(&ring, &value) == 0);
                    assert(value == round * 10 + i);
                }
                value = 123;
                assert(ring_pop(&ring, &value) == -1 && value == 123);
            }
            for (int i = -200; i < 200; i++) {
                assert(ring_push(&ring, i) == 0);
                assert(ring_pop(&ring, &value) == 0 && value == i);
            }
            return 0;
        }
    '''),
}


def prepare(name, workspace, profile=None):
    """Create a fresh fixture; callers handle ownership for their target UID."""
    files = fixture_files(name, profile)
    workspace = Path(workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    if any(workspace.iterdir()):
        raise ValueError("workspace must be empty")
    for filename, content in files.items():
        (workspace / filename).write_text(content)
    prompt = (f"Work only in this disposable {name} project. Read README.md, run the existing "
              f"tests before changing code, fix the implementation, add focused regression tests, "
              f"and run {PUBLIC_COMMANDS[name]} to verify your changes. Do not merely explain a fix; "
              "edit the files and test them. Use only installed local tools and dependencies. "
              "No subagents, web/MCP/network tools or detached/background commands. Run one "
              "foreground tool at a time, waiting for its result before the next. Finish with a "
              "brief description of the change and test result.")
    if profile == API_INTERVALS_PROFILE:
        prompt += (" You can inspect the fixture files and run the initial public tests in one "
                   "foreground shell call. Put new regression cases in a separate test file.")
    fixture = {"name": name, "prompt": prompt, "public_test_command": PUBLIC_COMMANDS[name],
            "implementation_files": list(IMPLEMENTATIONS[name]),
            "source_sha256": {filename: hashlib.sha256(content.encode()).hexdigest()
                              for filename, content in sorted(files.items())}}
    if profile:
        fixture["profile"] = profile
    return fixture


def bounded_run(command, directory, timeout=10):
    """No test text or agent output enters the evidence result."""
    started = time.monotonic_ns()
    process = subprocess.Popen(command, cwd=directory, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               start_new_session=True,
                               env={"PATH": "/usr/bin:/bin", "LANG": "C", "PYTHONDONTWRITEBYTECODE": "1"})
    try:
        process.wait(timeout=timeout)
        return {"ok": process.returncode == 0, "returncode": process.returncode,
                "timed_out": False, "elapsed_ns": time.monotonic_ns() - started}
    except subprocess.TimeoutExpired:
        return {"ok": False, "returncode": None, "timed_out": True,
                "elapsed_ns": time.monotonic_ns() - started}
    finally:
        # A mistaken implementation may spawn a child; terminate this dedicated
        # validation process group even if its initial process exited normally.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=3)


def validate(name, workspace):
    """Evaluate only copied implementation files under independent acceptance."""
    if os.geteuid() == 0:
        raise PermissionError("acceptance validation must run as a non-root user")
    if name not in WORKLOAD_NAMES:
        raise ValueError("unknown workload")
    workspace = Path(workspace)
    result = {"name": name, "ok": False, "uid": os.getuid(), "euid": os.geteuid(),
              "implementation_sha256": {}, "changed_implementation": [], "checks": []}
    with tempfile.TemporaryDirectory(prefix="cse506-acceptance-") as temporary:
        directory = Path(temporary)
        for filename in IMPLEMENTATIONS[name]:
            path = workspace / filename
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 1 << 20:
                result["error"] = "missing_or_invalid_implementation"
                return result
            data = path.read_bytes()
            result["implementation_sha256"][filename] = hashlib.sha256(data).hexdigest()
            if data != FILES[name][filename].encode():
                result["changed_implementation"].append(filename)
            (directory / filename).write_bytes(data)
        if name == "ringbuffer":
            # The public header is part of the unchanged API contract.
            if (directory / "ring.h").read_text() != FILES[name]["ring.h"]:
                result["error"] = "public_header_changed"
                return result
            (directory / "acceptance.c").write_text(ACCEPTANCE[name])
            compiler = shutil.which("cc")
            if not compiler:
                result["error"] = "compiler_unavailable"
                return result
            check = bounded_run([compiler, "-O2", "-Wall", "-Wextra", "-Werror", "-std=c11",
                                 "ring.c", "acceptance.c", "-o", "acceptance"], directory)
            result["checks"].append({"kind": "compile", **check})
            if check["ok"]:
                result["checks"].append({"kind": "acceptance", **bounded_run([str(directory / "acceptance")], directory)})
        else:
            (directory / "acceptance.py").write_text(ACCEPTANCE[name])
            result["checks"].append({"kind": "acceptance", **bounded_run([sys.executable, "acceptance.py"], directory)})
    result["ok"] = bool(result["changed_implementation"]) and all(check["ok"] for check in result["checks"])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "validate"))
    parser.add_argument("name", choices=WORKLOAD_NAMES)
    parser.add_argument("workspace", type=Path)
    args = parser.parse_args()
    result = prepare(args.name, args.workspace) if args.action == "prepare" else validate(args.name, args.workspace)
    print(json.dumps(result, sort_keys=True))
    return 0 if args.action == "prepare" or result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
