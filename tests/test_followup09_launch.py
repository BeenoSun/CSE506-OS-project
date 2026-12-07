import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from followup09 import run


class Followup09LaunchTests(unittest.TestCase):
    def test_isolated_planner_requires_no_host_access(self):
        out = subprocess.check_output([sys.executable, '-I', '-B', str(ROOT / 'scripts/followup09/run.py'), '--plan'])
        data = json.loads(out)
        self.assertEqual((len(data['validation']), len(data['comparison'])), (5, 27))
        self.assertEqual(len(data['diagnostics_if_blocked']), 9)
        self.assertEqual({d['contention'] for d in data['diagnostics_if_blocked']}, {'moderate'})
        self.assertRegex(data['protocol_sha256'], r'^[a-f0-9]{64}$')

    def test_handoff_rejects_missing_or_inconsistent_uid(self):
        with (patch.object(run.os, 'getuid', return_value=0), patch.object(run.os, 'geteuid', return_value=0),
              patch.object(run.sys, 'flags', isolated=True), patch.object(run.pwd, 'getpwuid') as lookup):
            for env in ({}, {'PKEXEC_UID': '1001'}, {'PKEXEC_UID': '1000', 'SUDO_UID': '1001'}):
                with self.subTest(env=env), patch.dict(os.environ, env, clear=True), self.assertRaises(ValueError):
                    run.handoff_account(1000)
            lookup.assert_not_called()
            with patch.dict(os.environ, {'SUDO_UID': '1000'}, clear=True):
                self.assertIs(run.handoff_account(1000), lookup.return_value)

    def test_failure_site_excludes_private_message(self):
        with tempfile.TemporaryDirectory() as temp:
            try:
                run.export_events(Path(temp), 'unsafe path', {})
            except ValueError as exc:
                result = run.log_failure(Path(temp), 'event-export', exc)
            self.assertEqual(set(result), {'ok', 'error_type', 'site'})
            self.assertFalse(result['ok'])
            self.assertEqual(result['site']['module'], 'run.py')
            self.assertGreater(result['site']['line'], 0)
            private, = Path(temp).glob('event-export-*.log')
            self.assertIn('invalid screened trial session', private.read_text())

    def test_protocol_replacement_archives_failure_and_refuses_to_return_to_it(self):
        revised, heavy = run.campaign.load_sources()
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            past = output / 'epochs'
            past.mkdir()
            target = output / 'status.json'
            old, new = '0' * 64, '1' * 64
            failed = run.campaign.new_campaign(revised, heavy, old)
            failed['state'] = 'stopped'
            run.save_screened(target, failed)
            run.save_screened(output / 'wake-smoke.json', {'ok': False, 'reason': 'JSONDecodeError'})
            current = run.load_state(target, past, revised, heavy, new)
            self.assertEqual(run.read(past / (old + '.json')), failed)
            self.assertEqual(run.read(output / ('wake-smoke-' + old + '.json'))['reason'], 'JSONDecodeError')
            with patch('followup09.wake_smoke.smoke', return_value={'ok': True}) as smoke:
                for _ in range(2):
                    run.smoke_receipt(output, output, 1000, 0, new)
                smoke.assert_called_once_with(output, 1000, 0)
            self.assertEqual(run.read(output / 'wake-smoke.json'), {'ok': True, 'protocol_sha256': new})
            self.assertFalse(run.read(output / ('wake-smoke-' + old + '.json'))['ok'])
            self.assertEqual(current['protocol_sha256'], new)
            current['state'] = 'stopped'
            run.save_screened(target, current)
            with self.assertRaisesRegex(ValueError, 'reopen'):
                run.load_state(target, past, revised, heavy, old)


if __name__ == '__main__':
    unittest.main()
