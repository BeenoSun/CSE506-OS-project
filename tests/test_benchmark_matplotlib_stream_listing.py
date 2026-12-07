from hashlib import sha256
import unittest
from unittest.mock import patch

from benchmark_listing_match import Witness, root_listing_spans
from benchmark_matplotlib_stream_listing import (HEADER, checked_matplotlib_stream_listing,
                                                 verify_matplotlib_stream_listing)
from restricted_hook import digest
from test_benchmark_listing_match import ROOT_AFTER, ROOT_BEFORE, root_listing


COMMAND = "ls /missing; ls -al /"
CALL_ID = "fifth"
ERR = "ls: cannot access '/missing': No such file or directory\n"


def rawhash(s):
    return sha256(s.encode("ascii")).hexdigest()


class MixedMatplotlibEvidenceTests(unittest.TestCase):
    def setUp(self):
        for module in ("benchmark_matplotlib_stream_listing", "benchmark_listing_model"):
            mocked = patch(module + ".FIFTH_COMMAND_SHA256", rawhash(COMMAND))
            mocked.start()
            self.addCleanup(mocked.stop)
        old = self.old = ERR + "static\n" + root_listing(ROOT_BEFORE, 235)
        between = self.between = ERR + "static\n" + root_listing(ROOT_AFTER, 247)
        self.actual = "static\n" + root_listing(ROOT_AFTER, 247) + ERR
        spans, proc = root_listing_spans(old, between)
        self.witness = Witness(4, old, tuple(spans), COMMAND, proc)
        self.clock = {"call_id_sha256": digest(CALL_ID), "observed_minutes": list(ROOT_AFTER), "observed_proc_link_count": 247,
                      "changed_fields": 7, "output_sha256": rawhash(between)}
        self.hashes = {"original_native_sha": rawhash(old), "observed_native_sha": rawhash(self.actual),
                       "original_result_sha": digest(HEADER + old), "observed_result_sha": digest(HEADER + self.actual),
                       "intermediate_result_sha": digest(HEADER + between)}

    def test_each_layer_and_both_genuine_native_actions_are_required(self):
        merged, detail = checked_matplotlib_stream_listing(COMMAND, self.old, self.actual, self.witness)
        self.assertEqual(merged, self.between)
        self.assertEqual(verify_matplotlib_stream_listing(COMMAND, CALL_ID, self.witness, detail, self.clock, **self.hashes),
                         rawhash(self.between))
        for k in self.hashes:
            with self.subTest(k=k), self.assertRaises(ValueError):
                verify_matplotlib_stream_listing(COMMAND, CALL_ID, self.witness, detail, self.clock, **{**self.hashes,k:"0"*64})
        for change in ({"changed_fields": 3}, {"observed_proc_link_count": 2}, {"call_id_sha256":"0"*64},
                       {"observed_minutes": list(ROOT_BEFORE)}, {"output_sha256": rawhash(self.actual)}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                verify_matplotlib_stream_listing(COMMAND, CALL_ID, self.witness, detail, {**self.clock, **change}, **self.hashes)
        wrong_positions = {**detail, "observed_error_positions":[1]}
        with self.assertRaises(ValueError):
            verify_matplotlib_stream_listing(COMMAND,CALL_ID,self.witness,wrong_positions,self.clock,**self.hashes)

    def test_other_fields_action_streams_and_operations_remain_strict(self):
        for value in (self.actual.replace("static\n","changed\n"), self.actual.replace("root root","worker root",1),
                      self.actual.replace("No such file or directory","Operation not permitted"),
                      self.actual.replace("drwxr-xr-x","-rwxr-xr-x",1), self.actual.replace(" dev\n"," else\n"),
                      self.actual.removesuffix(ERR), self.between, self.old, self.actual + "new file\n"):
            with self.subTest(case=value[:20]):
                self.assertIsNone(checked_matplotlib_stream_listing(COMMAND,self.old,value,self.witness))
        self.assertIsNone(checked_matplotlib_stream_listing("cat /missing",self.old,self.actual,self.witness))
        self.assertIsNone(checked_matplotlib_stream_listing(COMMAND,self.old,self.actual,None))


if __name__ == "__main__":
    unittest.main()
