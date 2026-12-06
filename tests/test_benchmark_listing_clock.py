from hashlib import sha256
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_listing_clock import MOUNT_CLOCKS, ROOT_NAMES, reconstruct_fifth


def sample(minute, count):
    rows = ["grep and sources\ntotal 100\n"]
    for name in ROOT_NAMES:
        stamp = minute if name in MOUNT_CLOCKS else "00:00"
        links = count if name == "proc" else 1
        rows.append(f"drwxr-xr-x {links} user group 60 Jan  7 {stamp} {name}\n")
    return "".join(rows)


class RootListingTests(unittest.TestCase):
    def test_exact_digest_recovers_six_synthetic_clocks_and_only_proc_nlink(self):
        before = sample("14:05", 374)
        expected = sample("14:02", 363)
        self.assertEqual(reconstruct_fifth(before.encode(), sha256(expected.encode()).hexdigest(), ["14:02"]), expected)

    def test_name_mode_nonproc_link_source_and_static_clock_change_fail(self):
        before = sample("14:05", 374)
        for value in (before.replace("dir", "other") + "extra\n", before.replace("drwxr-xr-x", "drwxrwxrwx", 1),
                      before.replace("usr\n", "other\n"), before.replace(" 1 user", " 2 user", 1),
                      before.replace("sources", "other"), before.replace("00:00", "02:45", 1)):
            with self.subTest(value=value[:25]), self.assertRaises(ValueError):
                reconstruct_fifth(value.encode(), sha256(before.encode()).hexdigest(), ["14:05"])
