"""Lossless application frames, public projection and strict tape validation."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from replay_tape import (TapeError, frame_bytes, load_tape, make_exchange, project_frame,
                         request_signature, signature_differences, write_tape)


def event(kind, **fields):
    return ('event: ' + kind + '\r\ndata: ' + json.dumps({'type':kind, **fields}, ensure_ascii=False) +
            '\r\n\r\n').encode()


class TapeTests(unittest.TestCase):
    def setUp(self):
        self.req = {'model': 'test', 'input': [{'role':'user','content':'private unique request text'}]}
        self.sig = request_signature(self.req)
        self.start = event('response.created', response={'id':'resp_1'})
        self.delta = event('response.output_text.delta', delta='fixture λ🙂')
        self.done = event('response.completed', response={'id':'resp_1','status':'completed'})
        self.frames = list(zip([10,20,20], [self.start,self.delta,self.done]))

    def test_literal_split_utf8_and_same_offsets_survive_round_trip(self):
        where = self.delta.index('🙂'.encode()) + 2
        frames = [(10,self.start), (20,self.delta[:where]), (20,self.delta[where:]), (30,self.done)]
        exchange = make_exchange(self.sig, frames, 5)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'recording.json'
            write_tape(path, 'intervals', [exchange])
            self.assertNotIn('private unique request text', path.read_text())
            stored = load_tape(path)['exchanges'][0]
            self.assertEqual(stored['response_sha256'], hashlib.sha256(b''.join(v for _,v in frames)).hexdigest())
            self.assertEqual(list(frame_bytes(stored)), frames)
            with self.assertRaises(FileExistsError):
                write_tape(path, 'intervals', [exchange])

    def test_missing_or_failed_or_reordered_stream_rejected(self):
        failed = event('response.failed', response={'status':'failed'})
        for frames in ([(1,self.start)], [(1,self.start),(2,failed),(3,self.done)],
                       [(2,self.start),(1,self.done)], [(1,self.start),(2,self.done[:-4])],
                       [(1,self.start),(2,self.done),(3,self.delta)]):
            with self.subTest(frames=len(frames)), self.assertRaises(TapeError):
                make_exchange(self.sig, frames)
        with self.assertRaises(TapeError):
            make_exchange(self.sig, self.frames, headers_ns=11)

    def test_native_terminal_without_created_uses_response_id(self):
        # OpenAI Codex rust-v0.169.0 responses.rs has both variants in its SSE tests.
        terminal = event('response.completed', response={'id':'resp_1'})
        item = event('response.output_item.done', item={'type':'message','role':'assistant',
                    'content':[{'type':'output_text','text':'fixture result'}]})
        for frames in ([(2,terminal)], [(1,item), (2,terminal)]):
            self.assertEqual(list(frame_bytes(make_exchange(self.sig, frames))), frames)
        for response in (None, {}, {'id':None}, {'id':1}, {'id':''}):
            with self.subTest(response=response), self.assertRaisesRegex(TapeError, 'unmatched'):
                make_exchange(self.sig, [(1,event('response.completed', response=response))])

    def test_loaded_tape_checks_signature_and_response_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'r.json'
            original = make_exchange(self.sig, self.frames)
            write_tape(path, 'ledger', [original])
            for action in ['modify_content', 'modify_request', 'unknown_field']:
                tape = {'version':1,'workload':'ledger','exchanges':[copy.deepcopy(original)]}
                row = tape['exchanges'][0]
                if action == 'modify_content':
                    row['frames'][1]['data'] += '\n'
                if action == 'modify_request':
                    row['request']['fields']['model'] = '1'*64
                if action == 'unknown_field':
                    row['private_headers'] = {}
                path.write_text(json.dumps(tape))
                with self.subTest(action=action), self.assertRaises(TapeError):
                    load_tape(path)

    def test_private_opaque_items_project_consistently_and_keep_output_text(self):
        private = 'opaque_fixture_bytes'
        item = {'id':'rs_1', 'type':'reasoning', 'encrypted_content':private}
        response = {'id':'resp_1','output':[item], 'instructions':'private fixture prompt',
                    'metadata':{'test':'private fixture metadata'}}
        visible = event('response.output_text.delta', delta='keep the word encrypted_content literally')
        raw = [(1,self.start),(2,event('response.output_item.done', item=item)),(3,visible),
               (4,event('response.completed', response=response))]
        exchange = make_exchange(self.sig, raw)
        public = list(frame_bytes(exchange))
        self.assertEqual(public[0], raw[0])
        self.assertEqual(public[2], raw[2])
        joined = b''.join(v for _,v in public).decode()
        self.assertNotIn(private, joined)
        self.assertNotIn('private fixture', joined)
        token = 'cse506-replay-sha256:' + hashlib.sha256(private.encode()).hexdigest()
        self.assertEqual(joined.count(token), 2)
        self.assertEqual(project_frame(public[1][1]), public[1][1])
        self.assertEqual(request_signature({'input':[item]}),
                         request_signature({'input':[{**item,'encrypted_content':token}]}))

    def test_multiline_private_event_is_projected_at_original_frame_time(self):
        multi = (b'event: response.output_item.done\r\ndata: {"type": "response.output_item.done",\r\n'
                 b'data: "item": {"type": "reasoning", "encrypted_content": "opaque_demo"}}\r\n\r\n')
        result = make_exchange(self.sig, [(1,self.start), (2,multi), (4,self.done)])
        public = list(frame_bytes(result))
        self.assertEqual([t for t,_ in public], [1,2,4])
        self.assertNotIn(b'opaque_demo', public[1][1])
        self.assertIn(b'cse506-replay-sha256:', public[1][1])
        self.assertEqual(project_frame(public[1][1]), public[1][1])

    def test_split_private_json_fails_closed_before_tape_creation(self):
        private = event('response.output_item.done', item={'type':'reasoning','encrypted_content':'opaque123'})
        i = private.index(b'opaque123') + 3
        with self.assertRaisesRegex(TapeError, 'unprojected private'):
            make_exchange(self.sig, [(1,self.start), (2,private[:i]), (3,private[i:]), (4,self.done)])

    def test_markdown_wrapped_workspace_path_in_developer_permissions(self):
        def signed(path):
            return request_signature({'input':[{'role':'developer','content':[
                    {'type':'input_text','text': f'<permissions instructions>Root is `{path}`'}]}]}, path)
        self.assertEqual(signed('/tmp/fixture-a'), signed('/tmp/fixture-b'))

    def test_fresh_local_output_wrapper_preserves_actual_model_call_identity(self):
        def sig(n, call_id='call_tool1', text='local result'):
            return request_signature({'input':[{'type':'function_call_output',
                'id':f'fco_06027775-b462-4fa2-a0ab-{n:012d}', 'call_id':call_id, 'output':text}]})
        self.assertEqual(sig(1), sig(2))
        self.assertNotEqual(sig(1), sig(2,'other-call'))
        self.assertNotEqual(sig(1), sig(2,text='different result'))

    def test_client_ids_do_not_erase_semantic_metadata(self):
        def body(n, sandbox):
            uid = f'aaaaaaaa-bbbb-cccc-dddd-{n:012x}'
            return {'input':[{'id':'msg_'+uid, 'role':'user','content':'read file'}], 'client_metadata':{
                'session_id': uid, 'x-codex-turn-metadata': json.dumps({'sandbox':sandbox,'thread_id':uid})}}
        a = request_signature(body(1,'workspace-write'))
        b = request_signature(body(2,'workspace-write'))
        c = request_signature(body(3,'read-only'))
        self.assertEqual(a,b)
        self.assertEqual(signature_differences(a,c), ['client_metadata'])


if __name__ == '__main__':
    unittest.main()
