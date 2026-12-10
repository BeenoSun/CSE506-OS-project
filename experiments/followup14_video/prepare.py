"""Check the original replay prerequisites without attaching a scheduler."""
import os
from pathlib import Path
import shlex
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from benchmark_e2e_policy import BUILD, DEFAULT_LOADER, LOADER_DIGESTS, build_frozen
from followup09 import campaign
from run_benchmark_cohort import CODEX
from run_benchmark_e2e import CODEX_SHA256, digest, topology

# DW_AT_comp_dir from the original measured executable. This is debug metadata.
RECORDED_BUILD_DIR = "/home/sun/Documents/osproject/CSE506-OS-project/build/followup08-policy"


def prepare():
    if os.geteuid() == 0:
        raise ValueError("run preparation as the ordinary project user")
    baseline = campaign.new_campaign(*campaign.load_sources(), campaign.protocol_digest())
    host = topology()
    load = baseline["freeze"]["moderate"]
    if (baseline["host"] != host or host["workload_cpus"] != [2, 4]
            or host["service_cpus"] != [0, 6, 8, 10] or load["workers"] != 4
            or load["worker_profile"] != {"busy_ms": 10, "period_ms": 40}):
        raise ValueError("this machine differs from the frozen demonstration assignment")
    if digest(CODEX) != CODEX_SHA256:
        raise ValueError("installed Codex differs from the frozen offline client")
    if not DEFAULT_LOADER.exists():
        # The original build includes compiler paths in the sealed binary. Recreate
        # those bytes when the presenter prepares a second checkout of this repo.
        mapped = shlex.quote(f"-ffile-prefix-map={BUILD}={RECORDED_BUILD_DIR}")
        os.environ.update(CC="cc " + mapped, CLANG="clang " + mapped)
        build_frozen()
    loader = digest(DEFAULT_LOADER)
    if loader not in LOADER_DIGESTS:
        raise ValueError("original scheduler executable differs from its recorded build digests")
    if Path("/sys/kernel/sched_ext/state").read_text().strip() != "disabled":
        raise ValueError("a scheduler is already attached")
    print(f"Original B3 loader verified: {loader}")
    print(f"Frozen Codex executable verified: {CODEX_SHA256}")
    print("Offline mixed roster: " + ", ".join(baseline["design"]["compositions"]["mixed"]))
    print("Workload CPUs 2,4 / service CPUs 0,6,8,10 / four 10/40 ms workers.")
    print("The authenticated launcher checks the private recordings and restores clean workspaces.")


if __name__ == "__main__":
    try:
        prepare()
    except (OSError, ValueError) as error:
        sys.exit(f"Preparation failed: {error}")
