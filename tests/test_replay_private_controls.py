"""An opt-in private tape keeps only a native presentation event byte-for-byte."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from replay_tape import (TapeError, frame_bytes, load_tape, load_tape_for_private_audit, make_exchange,
                         request_signature, write_tape)
from replay_private_controls import is_private_control_event, moderation_frame_digest


def frame(event):
    return b'event: ' + event['type'].encode() + b'\ndata: ' + json.dumps(event).encode() + b'\n\n'


PRESENTATION = {'type':'response.metadata', 'response_id':'resp_test', 'sequence_number':3,
                'metadata':{'openai_chatgpt_moderation_metadata':{'presentation':'inline'}}}
DONE = frame({'type':'response.completed','response':{'id':'resp_test'}})
SIG = request_signature({'input': 'fixed disposable request'}, hosted=True)


class PrivateControlTests(unittest.TestCase):
    def test_exact_private_frame_replays_and_default_reader_rejects(self):
        data = frame(PRESENTATION)
        frames = [(1,data), (9,DONE)]
        with self.assertRaises(TapeError):
            make_exchange(SIG, frames)
        item = make_exchange(SIG, frames, private_controls=True)
        self.assertEqual(item['response_sha256'], hashlib.sha256(data + DONE).hexdigest())
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'intervals.json'
            write_tape(path, 'intervals', [item], private_controls=True)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(list(frame_bytes(load_tape(path, private_controls=True)['exchanges'][0])), frames)
            with self.assertRaises(TapeError):
                load_tape(path)
            path.chmod(0o644)
            with self.assertRaisesRegex(TapeError, 'location'):
                load_tape(path, private_controls=True)

    def test_control_is_not_written_to_open_directory_or_git_tree(self):
        with tempfile.TemporaryDirectory() as temp:
            d = Path(temp)
            item = make_exchange(SIG, [(1,frame(PRESENTATION)),(9,DONE)], private_controls=True)
            d.chmod(0o755)
            with self.assertRaisesRegex(TapeError, 'location'):
                write_tape(d/'intervals.json', 'intervals', [item], private_controls=True)
            d.chmod(0o700)
            (d/'.git').mkdir()
            (d/'.git'/'HEAD').write_text('ref: refs/heads/main')
            with self.assertRaisesRegex(TapeError, 'location'):
                write_tape(d/'intervals.json', 'intervals', [item], private_controls=True)
            self.assertFalse((d/'intervals.json').exists())

    def test_unknown_intervention_identity_or_duplicate_fails_closed(self):
        for metadata in ({'guardian':{'requires_review':True,'item_id':'fc_123'}},
                         {'openai_verification_recommendation':['trust']},
                         {'openai_chatgpt_moderation_metadata':{'presentation':'inline'},'cookie':'private'}):
            event = {**PRESENTATION,'metadata':metadata}
            self.assertFalse(is_private_control_event(event))
            with self.assertRaises(TapeError):
                make_exchange(SIG, [(1,frame(event)), (2,DONE)], private_controls=True)
        hidden = frame(PRESENTATION).replace(b'"presentation": ', b'"presentation":"hidden","presentation": ')
        for payload in (hidden, frame(PRESENTATION).replace(b'event:', b':secret note\nevent:'),
                        frame({**PRESENTATION,'response_id':'resp_other'})):
            with self.assertRaises(TapeError):
                make_exchange(SIG, [(1,payload),(2,DONE)], private_controls=True)

    def test_native_replays_exact_opaque_display_data(self):
        value = {'display': {'features':[0, 1.75, False, True], 'layout_version':3}, 'presentation':'inline'}
        event = {**PRESENTATION, 'metadata':{'openai_chatgpt_moderation_metadata':value}}
        private = frame(event)
        exchange = make_exchange(SIG, [(2,private),(9,DONE)], private_controls=True)
        self.assertEqual(list(frame_bytes(exchange))[0], (2,private))
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'intervals.json'
            write_tape(path, 'intervals', [exchange], private_controls=True)
            self.assertEqual(load_tape(path,private_controls=True)['visibility'], 'private_provider_controls')

    def test_moderation_coupled_to_an_action_preserves_both_controls(self):
        target = {'item_id':'fc_item', 'requires_review':False}
        event = {**PRESENTATION, 'metadata':{**PRESENTATION['metadata'], 'guardian':target},
                 'headers':{'openai-model':'gpt-test','x-request-id':'temporary-fixture-value'}}
        action = frame({'type':'response.output_item.done','item':{'type':'function_call','id':'fc_item'}})
        raw = frame(event)
        exchange = make_exchange(SIG, [(2,raw),(3,action),(9,DONE)], private_controls=True)
        projected = list(frame_bytes(exchange))[0][1]
        self.assertNotEqual(raw, projected)
        self.assertEqual(moderation_frame_digest(raw), moderation_frame_digest(projected))
        self.assertNotIn(b'temporary-fixture-value', projected)
        self.assertIn(b'fc_item', projected)
        with self.assertRaises(TapeError):
            make_exchange(SIG, [(2,raw),(9,DONE)], private_controls=True)

    def test_storage_only_cannot_be_replayed_or_relabelled(self):
        for control in ({'presentation':'inline','decision':'block'},
                        {'safety_recourse':{'status':'review'}}):
            event = {**PRESENTATION,'metadata':{'openai_chatgpt_moderation_metadata':control}}
            exchange = make_exchange(SIG, [(2,frame(event)),(9,DONE)], private_controls=True)
            with tempfile.TemporaryDirectory() as temp:
                path = Path(temp)/'intervals.json'
                write_tape(path, 'intervals', [exchange], private_controls=True)
                tape = load_tape_for_private_audit(path)
                self.assertEqual(tape['visibility'], 'private_archive_only')
                self.assertEqual(list(frame_bytes(tape['exchanges'][0]))[0], (2,frame(event)))
                with self.assertRaises(TapeError):
                    load_tape(path, private_controls=True)
                tape['visibility'] = 'private_provider_controls'
                path.write_text(json.dumps(tape))
                with self.assertRaises(TapeError):
                    load_tape(path, private_controls=True)
        credential = {**PRESENTATION,'metadata':{'openai_chatgpt_moderation_metadata':
                {'authorization':'Bearer test1234567890'}}}
        with self.assertRaises(TapeError):
            make_exchange(SIG, [(2,frame(credential)),(9,DONE)], private_controls=True)

    def test_public_compatible_tapes_remain_version_one(self):
        item = make_exchange(SIG, [(5,DONE)], private_controls=True)
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'intervals.json'
            write_tape(path,'intervals',[item],private_controls=True)
            self.assertEqual(load_tape(path)['version'],1)


if __name__ == '__main__':
    unittest.main()
