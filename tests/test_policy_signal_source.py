"""Regression checks for the classifier and build used in policy comparisons."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import analyze_signal_timing as timing
from test_signal_timing import paired_evidence


class PolicySignalSourceTests(unittest.TestCase):
    def test_publications_are_checked_even_before_a_label_is_reused(self):
        rows = paired_evidence()
        rows[0].update(real_policy='refined', classify_wakes=True)
        publication = {'type': 'wake_class_publication', 'stack_id': 4, 'class_id': 2,
                       'first_seq': 8, 'update_begin_ns': 114, 'update_end_ns': 115}
        summary = {'type': 'wake_classifier_summary', 'tcp_stacks': 0, 'exit_pipe_stacks': 1,
                   'other_stacks': 0, 'lookup_failures': 0, 'update_failures': 0,
                   'tcp_candidates': 0, 'exit_pipe_candidates': 0}
        evidence = ROOT / 'docs/evidence/followup01-online'
        with self.assertRaisesRegex(ValueError, 'disagrees with its kernel frames'):
            timing.verify_signal_source(evidence, [*rows, publication, summary], [])
        rows[3]['frames'] = ['ep_poll_callback', 'pipe_release', 'do_exit']
        summary.update(exit_pipe_stacks=0, other_stacks=1)
        with self.assertRaisesRegex(ValueError, 'missing from publication accounting'):
            timing.verify_signal_source(evidence, [*rows, summary], [])

    def test_loader_signature_is_narrower_than_offline_tcp_category(self):
        weak = ['ep_poll_callback', 'tcp_data_ready', 'tcp_rcv_established']
        self.assertEqual(timing.classify_stack(weak), 'tcp_readable_epoll')
        self.assertEqual(timing.publication_class(weak), 0)
        path = ['trace_wakeup', None, 'ep_poll_callback', 'sock_def_readable', 'tcp_data_queue.isra.2']
        self.assertEqual(timing.publication_class(path), 1)
        for boundary in (None, 'asm_sysvec_apic_timer_interrupt'):
            self.assertEqual(timing.publication_class([*path[:-1], boundary, path[-1]]), 0)

    def test_only_ordered_pipe_release_from_exit_matches_completion(self):
        self.assertEqual(timing.publication_class(['ep_poll_callback', 'pipe_release', 'do_exit']), 2)
        for path in (['ep_poll_callback', 'pipe_release', 'exit_notify'],
                     ['ep_poll_callback', 'do_exit', 'pipe_release'],
                     ['pipe_release', 'do_exit']):
            self.assertEqual(timing.publication_class(path), 0)

    def test_preserved_source_provenance_uses_the_trial_manifest(self):
        saved = ROOT / 'docs/evidence/followup01-online'
        recorded = json.loads((saved / 'source-sha256.json').read_text())
        with tempfile.TemporaryDirectory() as tmp:
            trial = Path(tmp)
            manifest = trial / 'source-sha256.json'
            manifest.write_text(json.dumps(recorded))
            self.assertEqual(timing.recorded_signal_sources(trial)['build/scx_agent'],
                             recorded['build/scx_agent'])
            for name in ('build/scx_agent', 'src/scx_agent.bpf.c'):
                broken = {k: v for k, v in recorded.items() if k != name}
                manifest.write_text(json.dumps(broken))
                with self.assertRaises(ValueError):
                    timing.recorded_signal_sources(trial)
            recorded['build/scx_agent'] = 'unknown'
            manifest.write_text(json.dumps(recorded))
            with self.assertRaises(ValueError):
                timing.recorded_signal_sources(trial)

    def test_queue_sampling_requires_its_recorded_source_in_every_comparison_mode(self):
        previous = ROOT / 'docs/evidence/followup01-online'
        recorded = json.loads((previous / 'source-sha256.json').read_text())
        for mode in ('off', 'process', 'refined'):
            attached = {'type': 'attached', 'real_policy': mode, 'classify_wakes': True, 'queue_depths': True}
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, 'runtime source digests'):
                timing.verify_signal_source(previous, [attached], [])
        with tempfile.TemporaryDirectory() as tmp:
            trial = Path(tmp)
            recorded['src/queue_depths.h'] = 'a' * 64
            (trial / 'source-sha256.json').write_text(json.dumps(recorded))
            self.assertEqual(timing.recorded_signal_sources(trial, queue_depths=True)['src/queue_depths.h'],
                             recorded['src/queue_depths.h'])


if __name__ == '__main__':
    unittest.main()
