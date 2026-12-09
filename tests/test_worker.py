"""Credential-free worker tests: no provider, Docker, home cache or network access."""
import io
import json
from pathlib import Path
import queue
import tempfile
import time
import unittest
from unittest.mock import patch

from swarmbridge import worker as w


class ProtocolTests(unittest.TestCase):
    def test_parser_rejects_nonobjects_and_oversize(self):
        for content in ('[]\n','not json\n','x'*(w.MAX_LINE+1)):
            inbox = queue.Queue()
            w.read_lines(io.StringIO(content),inbox)
            with self.assertRaises(w.WorkerError):
                w.take(inbox,time.monotonic()+1)

    def test_output_is_ndjson_and_redacted(self):
        stream = io.StringIO()
        output = w.Output(w.Redactor([]),stream)
        output.event('message_delta',text='Bearer private-token sk-secret ya29.secret')
        value = json.loads(stream.getvalue())
        self.assertEqual(value['payload']['text'],'Bearer [REDACTED] [REDACTED] [REDACTED]')

    def test_cache_rotation_retains_old_and_new_redactions(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'cache.json'
            path.write_text(json.dumps({'nested':[{'access_token':'old-secret'}]}))
            redactor = w.Redactor([path])
            self.assertEqual(redactor.text('old-secret'),'[REDACTED]')
            path.write_text(json.dumps({'nested':{'refresh_token':'new-secret-longer'}}))
            self.assertEqual(redactor.text('old-secret new-secret-longer'),'[REDACTED] [REDACTED]')

    def test_callback_exact_scope_name_and_item(self):
        params = dict(threadId='t',turnId='u',callId='c',tool='swarm_state',arguments={})
        started = {'c':{'tool':'swarm_state','arguments':{}}}
        self.assertEqual(w.callback(params,'t','u',started,set()),('c','swarm_state',{}))
        for changed in (dict(threadId='other'),dict(turnId='other'),dict(callId='other'),
                        dict(tool='exec'),dict(arguments={'extra':1}),dict(namespace='other')):
            with self.assertRaises(w.WorkerError):
                w.callback(params|changed,'t','u',started,set())
        with self.assertRaises(w.WorkerError):
            w.callback(params,'t','u',started,{'c'})

    def test_agy_provenance_and_terminal(self):
        with self.assertRaises(w.WorkerError):
            w.parse_agy({'event':'step_update','step_update':{}},'exact',False)
        with self.assertRaises(w.WorkerError):
            w.parse_agy({'event':'init','init':{'model':'substitute'}},'exact',False)
        self.assertEqual(w.parse_agy({'event':'init','init':{'model':'exact'}},'exact',False)[0],'init')
        with self.assertRaises(w.WorkerError):
            w.parse_agy({'event':'result','result':{'status':'ERROR'}},'exact',True)

    def test_privacy_is_fail_closed(self):
        self.assertTrue(w.telemetry_off('\x1b[32mEnable Telemetry\x1b[0m off'))
        for value in ('Enable Telemetry on','Telemetry off','Enable Telemetry off Sign in',
                      'Enable Telemetry off Accept Terms','Enable Telemetry off Enable Telemetry on'):
            self.assertFalse(w.telemetry_off(value))

    def test_review_schema(self):
        value = dict(verdict='accept',findings=[],summary='Ready')
        self.assertEqual(w.parse_review(json.dumps(value)),value)
        for invalid in (value|{'verdict':'maybe'},value|{'findings':[1]},value|{'extra':'x'}):
            with self.assertRaises(w.WorkerError):
                w.parse_review(json.dumps(invalid))

    def test_path_prefix_cannot_escape(self):
        w.validate_path('src/new.py',['src'])
        for path in ('../secret','/etc/config','src/../../secret','src/.git/config',
                     'src\\secret','src2/file','C:/secret'):
            with self.assertRaises(w.WorkerError):
                w.validate_path(path,['src'])


class FakeNative:
    events = []
    instances = []

    def __init__(self,*args):
        self.sent = []
        self.closed = False
        self.events = iter(type(self).events)
        type(self).instances.append(self)

    def request(self,method,params):
        self.sent.append((method,params))
        if method=='initialize':
            return {}
        if method=='model/list':
            return {'data':[{'model':'exact','hidden':False}]}
        if method=='thread/start':
            return {'model':'exact','thread':{'id':'t'}}
        return {'turn':{'id':'u'}}

    def send(self,value):
        self.sent.append(value)

    def event(self):
        return next(self.events)

    def close(self):
        self.closed = True


class AdapterTests(unittest.TestCase):
    def test_schema_integer_number_semantics(self):
        w.validate_schema(1360.0, {'type':'integer'})
        for value in (True, 1.5, '1360', float('inf')):
            with self.assertRaises(w.WorkerError):
                w.validate_schema(value, {'type':'integer'})

    def test_invalid_arguments_denied_without_host_dispatch_then_model_can_recover(self):
        item = dict(id='call',type='dynamicToolCall',tool='swarm_wait',arguments={'after':'invalid'})
        FakeNative.events = [
            dict(method='item/started',params=dict(threadId='t',turnId='u',item=item)),
            dict(id=90,method='item/tool/call',params=dict(threadId='t',turnId='u',callId='call',tool='swarm_wait',arguments={'after':'invalid'})),
            dict(method='turn/completed',params=dict(threadId='t',turn=dict(id='u',status='completed')))]
        stream=io.StringIO()
        with patch.object(w,'Native',FakeNative):
            w.run_codex(self.request(),Path('.'),time.monotonic()+2,w.Output(w.Redactor([]),stream),queue.Queue())
        self.assertNotIn('"type": "tool_call"',stream.getvalue())
        reply=next(e for e in FakeNative.instances[-1].sent if isinstance(e,dict) and e.get('id')==90)
        self.assertFalse(reply['result']['success'])

    def test_agy_review_uses_terminal_structured_output(self):
        value = dict(verdict='accept', findings=[], summary='verified diff and checks')
        self.assertEqual(json.loads(w.agy_answer({'structured_output':value,'response':''},'review',[])), value)
        for body in ({'status':'SUCCESS','response':''}, {'structured_output':{'verdict':'accept'}}):
            with self.assertRaises(w.WorkerError):
                w.agy_answer(body,'review',[])
        self.assertEqual(w.agy_answer({'response':'final'},'implement',['partial']), 'final')

    def request(self,role='coordinator'):
        return dict(model='exact',role=role,objective='task',base_commit='a'*40,paths=[],checks=[])

    def test_dynamic_tool_round_trip_and_cleanup(self):
        item = dict(id='call',type='dynamicToolCall',tool='swarm_state',arguments={})
        FakeNative.events = [
            dict(method='item/started',params=dict(threadId='t',turnId='u',item=item)),
            dict(id=90,method='item/tool/call',params=dict(threadId='t',turnId='u',callId='call',tool='swarm_state',arguments={})),
            dict(method='item/completed',params=dict(threadId='t',turnId='u',item=dict(type='agentMessage',text='Done'))),
            dict(method='turn/completed',params=dict(threadId='t',turn=dict(id='u',status='completed')))]
        host = queue.Queue()
        host.put(dict(op='tool_result',id='call',result={'ready':True}))
        stream = io.StringIO()
        with patch.object(w,'Native',FakeNative):
            summary = w.run_codex(self.request(),Path('.'),time.monotonic()+2,w.Output(w.Redactor([]),stream),host)
        self.assertEqual(summary,'Done')
        native = FakeNative.instances[-1]
        self.assertTrue(native.closed)
        reply = next(e for e in native.sent if isinstance(e,dict) and e.get('id')==90)
        self.assertEqual(json.loads(reply['result']['contentItems'][0]['text']),{'ready':True})
        self.assertEqual(reply['result']['contentItems'][0]['type'],'inputText')
        self.assertIn('tool_call',stream.getvalue())

    def test_worker_approval_denied_and_no_host_tools(self):
        FakeNative.events = [dict(id=2,method='item/commandExecution/requestApproval',params={})]
        with patch.object(w,'Native',FakeNative):
            with self.assertRaises(w.WorkerError):
                w.run_codex(self.request('implement'),Path('.'),time.monotonic()+2,
                            w.Output(w.Redactor([]),io.StringIO()),queue.Queue())
        native = FakeNative.instances[-1]
        params = next(e[1] for e in native.sent if isinstance(e,tuple) and e[0]=='thread/start')
        self.assertNotIn('dynamicTools',params)
        self.assertEqual(params['sandbox'],'danger-full-access')
        self.assertTrue(native.closed)
        self.assertIn('error',native.sent[-1])


class GitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)/'repo'
        self.repo.mkdir()
        w.git(self.repo,'init')
        (self.repo/'original.txt').write_text('base')
        w.git(self.repo,'add','-A')
        w.git(self.repo,'commit','-m','base')
        self.base = w.git(self.repo,'rev-parse','HEAD').decode().strip()

    def test_binary_untracked_and_model_commits_squashed_bundle(self):
        (self.repo/'original.txt').write_text('model commit')
        w.git(self.repo,'add','-A')
        w.git(self.repo,'commit','-m','intermediate')
        binary = bytes(range(256))*8
        (self.repo/'binary.bin').write_bytes(binary)
        bundle = Path(self.temp.name)/'candidate.bundle'
        commit = w.make_candidate(self.repo,self.base,[],bundle)
        self.assertEqual(w.git(self.repo,'show','HEAD:binary.bin'),binary)
        self.assertEqual(w.git(self.repo,'rev-parse','HEAD^').decode().strip(),self.base)
        self.assertEqual(commit,w.git(self.repo,'rev-parse','HEAD').decode().strip())
        clone = Path(self.temp.name)/'clone'
        w.git(Path(self.temp.name),'clone',str(bundle),str(clone))
        self.assertEqual((clone/'binary.bin').read_bytes(),binary)

    def test_review_detects_untracked_and_head_change(self):
        w.assert_readonly(self.repo,self.base.encode())
        (self.repo/'new.txt').write_text('mutation')
        with self.assertRaises(w.WorkerError):
            w.assert_readonly(self.repo,self.base.encode())
        w.git(self.repo,'add','-A')
        w.git(self.repo,'commit','-m','mutation')
        with self.assertRaises(w.WorkerError):
            w.assert_readonly(self.repo,self.base.encode())

    def test_disallowed_candidate_rejected(self):
        (self.repo/'outside.txt').write_text('outside')
        with self.assertRaises(w.WorkerError):
            w.make_candidate(self.repo,self.base,['src'],Path(self.temp.name)/'out.bundle')


if __name__ == '__main__':
    unittest.main()
