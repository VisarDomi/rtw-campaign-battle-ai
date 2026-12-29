import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from eb_ai.transport import opencode_transport
from eb_ai.transport.claude_transport import InvalidModelAnswer
from eb_ai.transport.codex_transport import ProviderLimitError,request_json
from eb_ai.transport.model_choice import backend,request_timeout


def fake_cli(root,body):
    """A stand-in `opencode`: `run` prints the given JSON events; `session delete` logs the id."""
    path=root/'opencode'
    path.write_text('#!'+sys.executable+'\nimport json,os,sys\n'
        'if sys.argv[1:3]==["session","delete"]:\n'
        '    open(os.path.join(os.getcwd(),"deleted.txt"),"a").write(sys.argv[3]+"\\n");sys.exit(0)\n'
        'prompt=sys.stdin.read()\n'+body)
    path.chmod(0o755);return str(path)


def event(kind,**part):
    return 'print(json.dumps('+repr({'type':kind,'sessionID':'ses_1','part':{'type':kind,**part}})+'))\n'


def owner(root,binary):
    schema=root/'schema.json';schema.write_text(json.dumps({'type':'object','properties':{'a':{'type':'string'}}}))
    return SimpleNamespace(backend='opencode',bin=binary,model='opencode-go/deepseek-v4.1-flash',effort='max',schema=schema,timeout=10,proc=None)


class OpencodeTransportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory();self.root=Path(self.directory.name)
        patcher=patch.object(opencode_transport,'ROOT',self.root/'isolated');patcher.start();self.addCleanup(patcher.stop)
        self.instructions=self.root/'instructions.txt';self.instructions.write_text('rules')

    def tearDown(self):self.directory.cleanup()

    def test_provider_ids_select_opencode(self):
        self.assertEqual(backend('opencode-go/deepseek-v4.1-flash'),'opencode')
        self.assertEqual(backend('claude-haiku-5-5'),'claude-code')
        self.assertEqual(opencode_transport.model_ref('opencode-go/deepseek-v4.1-flash','max'),'opencode-go/deepseek-v4.1-flash#max')
        self.assertEqual(request_timeout('opencode-go/deepseek-v4.1-flash','max'),300)

    def test_isolated_environment_and_tool_less_agent(self):
        call=self.root/'call';call.mkdir()
        config=opencode_transport.write_config(call,self.instructions,'{"type":"object"}')
        env=opencode_transport.child_environment(call,config,{'PATH':'/bin','HOME':'/h','OPENCODE_SERVER_PASSWORD':'x'})
        self.assertNotIn('OPENCODE_SERVER_PASSWORD',env);self.assertEqual(env['OPENCODE_CONFIG'],str(config))
        self.assertEqual(env['OPENCODE_DISABLE_PROJECT_CONFIG'],'1');self.assertTrue(env['XDG_CONFIG_HOME'].startswith(str(self.root)))
        self.assertNotIn('XDG_DATA_HOME',env) # the user's own OpenCode Go login
        data=json.loads(config.read_text());self.assertEqual(data['permission'],{'*':'deny'})
        self.assertEqual(data['agent']['decide']['permission'],{'*':'deny'})
        system=(call/'system.txt').read_text();self.assertTrue(system.startswith('rules'));self.assertIn('{"type":"object"}',system)

    def test_free_tier_keeps_one_never_runnable_tool(self):
        # All tools denied -> the free gateway answers "Free usage limit reached" (2026-12-16).
        call=self.root/'call-free';call.mkdir()
        data=json.loads(opencode_transport.write_config(call,self.instructions,'{}','opencode/deepseek-v4.1-flash-free').read_text())
        self.assertEqual(data['permission'],{'*':'deny','read':'ask'})
        self.assertEqual(data['agent']['decide']['permission'],{'*':'deny','read':'ask'})
        self.assertEqual(data['enabled_providers'],['opencode'])

    async def test_rejected_tool_attempt_is_tolerated_but_a_run_tool_fails(self):
        rejected={'status':'error','input':{'path':'x'},'error':'This non-interactive run cannot ask the user for permission, so the request was rejected. Continue without this action.',
                  'metadata':{'providerCall':{'executed':False},'providerResult':{'executed':False}}}
        call=self.root/'call-rejected';call.mkdir()
        binary=fake_cli(self.root,event('tool_use',tool='read',state=rejected)+event('text',text='{"a":"ok"}'))
        text,usage=await request_json(owner(self.root,binary),call,self.instructions,'ctx')
        self.assertEqual(json.loads(text),{'a':'ok'});self.assertEqual(usage['rejected_tool_attempts'],['read'])
        ran={'status':'completed','input':{'path':'x'},'output':'secret'}
        call=self.root/'call-ran';call.mkdir()
        binary=fake_cli(self.root,event('tool_use',tool='read',state=ran)+event('text',text='{"a":"ok"}'))
        with self.assertRaisesRegex(RuntimeError,'attempted a tool'):await request_json(owner(self.root,binary),call,self.instructions,'ctx')

    async def test_fenced_answer_becomes_plan_and_session_is_deleted(self):
        call=self.root/'call';call.mkdir()
        binary=fake_cli(self.root,'assert prompt=="ctx"\n'+event('text',text='```json\n{"a":"b"}\n```')+
            event('step_finish',tokens={'input':10,'output':3,'reasoning':7,'cache':{'read':2,'write':0}},cost=0))
        text,usage=await request_json(owner(self.root,binary),call,self.instructions,'ctx')
        self.assertEqual(json.loads(text),{'a':'b'});self.assertEqual(json.loads((call/'plan.json').read_text()),{'a':'b'})
        self.assertEqual((usage['input_tokens'],usage['reasoning_tokens'],usage['attempts'],usage['session_deleted']),(10,7,1,True))
        self.assertEqual((call/'deleted.txt').read_text(),'ses_1\n')

    async def test_prose_is_retried_once_then_refused(self):
        call=self.root/'call';call.mkdir()
        binary=fake_cli(self.root,event('text',text='I will build farms.'))
        with self.assertRaises(InvalidModelAnswer):await request_json(owner(self.root,binary),call,self.instructions,'ctx')
        self.assertTrue((call/'opencode-events-2.jsonl').exists())

    async def test_tool_use_and_provider_errors_fail(self):
        call=self.root/'call';call.mkdir()
        binary=fake_cli(self.root,event('tool_use',tool='bash'))
        with self.assertRaisesRegex(RuntimeError,'attempted a tool'):await request_json(owner(self.root,binary),call,self.instructions,'ctx')
        call=self.root/'call2';call.mkdir()
        binary=fake_cli(self.root,'print(json.dumps({"type":"error","sessionID":"ses_1","error":{"type":"provider.no-route","message":"Model unavailable"}}));sys.exit(1)\n')
        with self.assertRaisesRegex(RuntimeError,'Model unavailable'):await request_json(owner(self.root,binary),call,self.instructions,'ctx')


def http_owner(root,url,effort='none',timeout=5,session_key='campaign:test:faction-3',allow_failover=False):
    schema=root/'schema.json';schema.write_text(json.dumps({'type':'object','properties':{'a':{'type':'string'}},'required':['a'],'additionalProperties':False}))
    return SimpleNamespace(backend='opencode',bin='unused',model='opencode-go/deepseek-v4.1-flash',effort=effort,schema=schema,
                           timeout=timeout,proc=None,opencode_http=True,http_base_url=url,session_key=session_key,allow_failover=allow_failover)


def chunked_sse(payloads):
    out=bytearray()
    for data in payloads:
        raw=('data: '+(data if isinstance(data,str) else json.dumps(data,separators=(',',':')))+'\n\n').encode()
        out+=('%x\r\n'%len(raw)).encode()+raw+b'\r\n'
    out+=b'0\r\n\r\n';return bytes(out)


class OpencodeHttpTransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory=tempfile.TemporaryDirectory();self.root=Path(self.directory.name)
        opencode_transport._TRANSIENT_429_COOLDOWN.clear()
        self.requests=[];self.responses=[]
        self.instructions=self.root/'instructions.txt';self.instructions.write_text('Shared rules.\n\nFACTION REFERENCE (test):\n{}')
        patcher=patch.object(opencode_transport,'http_api_key',return_value='test-key');patcher.start();self.addCleanup(patcher.stop)
        self.server=await asyncio.start_server(self._handle,'127.0.0.1',0)
        self.port=self.server.sockets[0].getsockname()[1]
        self.url=f'http://127.0.0.1:{self.port}/v1'

    async def asyncTearDown(self):
        await opencode_transport.close_idle_http_connections()
        opencode_transport._TRANSIENT_429_COOLDOWN.clear()
        self.server.close();await self.server.wait_closed();self.directory.cleanup()

    async def _handle(self,reader,writer):
        try:
            header=await reader.readuntil(b'\r\n\r\n')
            head,rest=header.split(b'\r\n\r\n',1)
            lines=head.decode('latin-1').split('\r\n')
            headers={}
            for line in lines[1:]:
                k,_,v=line.partition(':');headers[k.lower()]=v.strip()
            need=int(headers.get('content-length') or 0)
            while len(rest)<need:rest+=await reader.read(need-len(rest))
            self.requests.append({'headers':headers,'body':json.loads(rest.decode())})
            response=self.responses.pop(0) if self.responses else ('sse',[{'choices':[{'delta':{'content':'{"a":"ok"}'},'finish_reason':'stop'}]}])
            if response[0]=='sse':
                body=chunked_sse(response[1])
                writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n'+body)
            elif response[0]=='json':
                status,body=response[1],response[2].encode()
                extra=''.join(f'{k}: {v}\r\n' for k,v in (response[3] if len(response)>3 else {}).items())
                writer.write(f'HTTP/1.1 {status} Error\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n{extra}\r\n'.encode()+body)
            elif response[0]=='hang':
                await asyncio.sleep(5);return
            await writer.drain()
        except (asyncio.IncompleteReadError,ConnectionError):pass
        finally:
            writer.close()
            try:await writer.wait_closed()
            except Exception:pass

    def _call_dir(self,name):
        call=self.root/name;call.mkdir();return call

    async def test_http_request_uses_stable_session_effort_none_and_maps_usage(self):
        call=self._call_dir('http1')
        owner=http_owner(self.root,self.url)
        self.responses.append(('sse',[
            {'choices':[{'delta':{'reasoning_content':''}}]},
            {'choices':[{'delta':{'content':'{"a":"'}}]},
            {'choices':[{'delta':{'content':'ok"}'},'finish_reason':'stop'}]},
            {'choices':[],'usage':{'prompt_tokens':100,'completion_tokens':30,'prompt_tokens_details':{'cached_tokens':40},
                                   'completion_tokens_details':{'reasoning_tokens':20}}},
        ]))
        text,usage=await opencode_transport.request_json(owner,call,self.instructions,'USER PROMPT')
        self.assertEqual(json.loads(text),{'a':'ok'})
        self.assertEqual(json.loads((call/'plan.json').read_text()),{'a':'ok'})
        req=self.requests[-1]
        self.assertEqual(req['body']['model'],'deepseek-v4.1-flash')
        self.assertEqual(req['body']['reasoning_effort'],'none')
        self.assertTrue(req['body']['stream'])
        self.assertEqual(req['body']['messages'][0]['role'],'system')
        self.assertIn('Shared rules.',req['body']['messages'][0]['content'])
        self.assertIn('JSON Schema',req['body']['messages'][0]['content'])
        self.assertEqual(req['body']['messages'][1],{'role':'user','content':'USER PROMPT'})
        self.assertRegex(req['headers']['x-opencode-session'],r'^ses_[0-9a-f]{64}$')
        self.assertEqual(req['headers']['x-opencode-session'],req['headers']['x-opencode-session-id'])
        self.assertEqual(req['headers']['x-opencode-session'],req['headers']['x-session-affinity'])
        self.assertEqual(req['headers']['authorization'],'Bearer test-key')
        self.assertEqual((usage['input_tokens'],usage['cache_read_input_tokens'],usage['output_tokens'],usage['reasoning_tokens']),
                         (60,40,10,20))
        self.assertTrue(usage['http'])
        self.assertEqual(usage['attempts'],1)
        self.assertEqual(usage['rate_limit_retries'],0)
        self.assertTrue(owner.last_request_cleanup_confirmed)
        self.assertIn('request_seconds',usage);self.assertIn('ttft_seconds',usage)
        # Same conversation key later keeps the same session id; another faction gets another.
        await opencode_transport.request_json(owner,self._call_dir('http2'),self.instructions,'NEXT TURN')
        self.assertEqual(self.requests[-1]['headers']['x-opencode-session'],req['headers']['x-opencode-session'])
        other=http_owner(self.root,self.url,session_key='campaign:test:faction-4')
        await opencode_transport.request_json(other,self._call_dir('http3'),self.instructions,'OTHER FACTION')
        self.assertNotEqual(self.requests[-1]['headers']['x-opencode-session'],req['headers']['x-opencode-session'])

    async def test_http_prose_is_retried_once_on_same_session(self):
        call=self._call_dir('retry')
        owner=http_owner(self.root,self.url)
        self.responses.extend([('sse',[{'choices':[{'delta':{'content':'not json'}}]}]),
                               ('sse',[{'choices':[{'delta':{'content':'{"a":"second"}'},'finish_reason':'stop'}]}])])
        text,usage=await opencode_transport.request_json(owner,call,self.instructions,'CTX')
        self.assertEqual(json.loads(text),{'a':'second'})
        self.assertEqual(usage['attempts'],2)
        self.assertEqual(len(self.requests),2)
        self.assertEqual(self.requests[0]['headers']['x-opencode-session'],self.requests[1]['headers']['x-opencode-session'])
        self.assertIn('previous reply was not one valid JSON object',self.requests[1]['body']['messages'][1]['content'])

    async def test_http_rate_limit_raises_provider_limit_with_reset(self):
        call=self._call_dir('limit')
        owner=http_owner(self.root,self.url)
        self.responses.append(('json',429,'{"error":{"type":"rate_limit","message":"Too many requests","retryAfterMs":120000}}'))
        before=time.time()
        with self.assertRaises(ProviderLimitError) as ctx:
            await opencode_transport.request_json(owner,call,self.instructions,'CTX')
        self.assertGreater(ctx.exception.reset_at-before,100)
        self.assertEqual(ctx.exception.provider,'opencode-go')
        self.assertEqual(ctx.exception.status_code,429)
        self.assertTrue(ctx.exception.explicit_reset)
        self.assertEqual(ctx.exception.rate_limit_retries,0)
        self.assertEqual(ctx.exception.http_response['status'],429)
        self.assertTrue(ctx.exception.http_response['explicit_reset'])
        evidence=json.loads((call/'rate-limit-response.json').read_text())
        self.assertEqual(evidence['status'],429);self.assertTrue(evidence['explicit_reset'])
        self.assertEqual(len(self.requests),1)

    async def test_http_429_usage_limit_message_is_a_real_limit_even_with_retry_after(self):
        call=self._call_dir('limit-header')
        owner=http_owner(self.root,self.url)
        self.responses.append(('json',429,'{"error":{"type":"rate_limit_error","message":"5-hour usage limit reached, try again in 10m"}}',{'Retry-After':'30'}))
        before=time.time()
        with self.assertRaises(ProviderLimitError) as ctx:
            await opencode_transport.request_json(owner,call,self.instructions,'CTX')
        self.assertGreater(ctx.exception.reset_at-before,20)
        self.assertTrue(ctx.exception.explicit_reset)
        self.assertFalse(ctx.exception.transient)
        self.assertEqual(ctx.exception.rate_limit_retries,0)
        self.assertEqual(len(self.requests),1)
        call=self._call_dir('limit-header-long')
        self.responses.append(('json',429,'{"error":{"type":"rate_limit_error","message":"Rate limit exceeded. Please try again later."}}',{'Retry-After':'120'}))
        before=time.time()
        with self.assertRaises(ProviderLimitError) as ctx:
            await opencode_transport.request_json(owner,call,self.instructions,'CTX')
        self.assertGreater(ctx.exception.reset_at-before,100)
        self.assertTrue(ctx.exception.explicit_reset);self.assertFalse(ctx.exception.transient)
        self.assertEqual(len(self.requests),2)

    async def test_http_generic_429_with_short_retry_after_waits_and_retries_same_session(self):
        call=self._call_dir('retry-after-transient')
        owner=http_owner(self.root,self.url)
        generic='{"error":{"type":"rate_limit_error","message":"Rate limit exceeded. Please try again later."}}'
        self.responses.extend([('json',429,generic,{'Retry-After':'0.01'}),
            ('sse',[{'choices':[{'delta':{'content':'{"a":"ok"}'},'finish_reason':'stop'}]}])])
        with patch.object(opencode_transport,'TRANSIENT_429_JITTER',0.0):
            text,usage=await opencode_transport.request_json(owner,call,self.instructions,'CTX')
        self.assertEqual(json.loads(text),{'a':'ok'})
        self.assertEqual(len(self.requests),2)
        self.assertEqual(self.requests[0]['headers']['x-opencode-session'],self.requests[1]['headers']['x-opencode-session'])
        self.assertEqual(usage['rate_limit_retries'],1)
        record=usage['rate_limit_retry_records'][0]
        self.assertEqual(record['status'],429);self.assertEqual(record['retry_after_seconds'],0.01)
        self.assertAlmostEqual(record['delay_seconds'],0.01,places=3)
        self.assertAlmostEqual(usage['rate_limit_wait_seconds'],0.01,places=2)

    async def test_generic_429_with_long_retry_after_is_a_real_provider_limit(self):
        call=self._call_dir('retry-after-long')
        owner=http_owner(self.root,self.url)
        generic='{"error":{"type":"rate_limit_error","message":"Rate limit exceeded. Please try again later."}}'
        self.responses.append(('json',429,generic,{'Retry-After':'58'}))
        before=time.time()
        with self.assertRaises(ProviderLimitError) as ctx:
            await opencode_transport.request_json(owner,call,self.instructions,'CTX')
        self.assertTrue(ctx.exception.explicit_reset);self.assertFalse(ctx.exception.transient)
        self.assertAlmostEqual(ctx.exception.reset_at-before,58,delta=2)
        self.assertEqual(ctx.exception.rate_limit_retries,0)
        self.assertEqual(len(self.requests),1)

    async def test_http_transient_429_without_reset_retries_same_session_then_succeeds(self):
        call=self._call_dir('transient-429')
        owner=http_owner(self.root,self.url)
        generic='{"error":{"type":"rate_limit_error","message":"Rate limit exceeded. Please try again later."}}'
        self.responses.extend([('json',429,generic),('json',429,generic),
            ('sse',[{'choices':[{'delta':{'content':'{"a":"ok"}'},'finish_reason':'stop'}]}])])
        with patch.object(opencode_transport,'TRANSIENT_429_JITTER',0.0),patch.object(opencode_transport,'TRANSIENT_429_BASE_DELAY',0.001),patch.object(opencode_transport,'TRANSIENT_429_MAX_DELAY',0.001):
            text,usage=await opencode_transport.request_json(owner,call,self.instructions,'CTX')
        self.assertEqual(json.loads(text),{'a':'ok'})
        self.assertEqual(len(self.requests),3)
        self.assertEqual({r['headers']['x-opencode-session'] for r in self.requests},{self.requests[0]['headers']['x-opencode-session']})
        self.assertEqual(usage['rate_limit_retries'],2)
        self.assertEqual(usage['rate_limit_retry_statuses'],[429,429])
        self.assertEqual([r['status'] for r in usage['rate_limit_retry_records']],[429,429])
        self.assertEqual(usage['attempts'],1)

    async def test_http_transient_429_backoff_is_bounded_and_records_failure_evidence(self):
        call=self._call_dir('transient-429-exhausted')
        owner=http_owner(self.root,self.url)
        generic='{"error":{"type":"rate_limit_error","message":"Rate limit exceeded. Please try again later."}}'
        self.responses.extend([('json',429,generic)]*3)
        with patch.object(opencode_transport,'TRANSIENT_429_RETRIES',2),patch.object(opencode_transport,'TRANSIENT_429_JITTER',0.0), \
                patch.object(opencode_transport,'TRANSIENT_429_BASE_DELAY',0.001),patch.object(opencode_transport,'TRANSIENT_429_MAX_DELAY',0.001):
            with self.assertRaises(ProviderLimitError) as ctx:
                await opencode_transport.request_json(owner,call,self.instructions,'CTX')
        self.assertEqual(len(self.requests),3)
        self.assertEqual(ctx.exception.status_code,429)
        self.assertFalse(ctx.exception.explicit_reset)
        self.assertEqual(ctx.exception.rate_limit_retries,2)
        self.assertEqual([r['status'] for r in ctx.exception.rate_limit_retry_records],[429,429])
        self.assertEqual(ctx.exception.http_response['status'],429)
        evidence=json.loads((call/'rate-limit-retries.json').read_text())
        self.assertEqual([r['attempt'] for r in evidence],[1,2])
        self.assertEqual([r['status'] for r in evidence],[429,429])
        self.assertTrue((call/'rate-limit-response.json').exists())

    async def test_stream_429_without_reset_retries_transiently(self):
        call=self._call_dir('stream-429')
        owner=http_owner(self.root,self.url)
        self.responses.extend([
            ('sse',[{'error':{'type':'rate_limit_error','status':429,'message':'Rate limit exceeded. Please try again later.'}}]),
            ('sse',[{'choices':[{'delta':{'content':'{"a":"ok"}'},'finish_reason':'stop'}]}]),
        ])
        with patch.object(opencode_transport,'TRANSIENT_429_JITTER',0.0),patch.object(opencode_transport,'TRANSIENT_429_BASE_DELAY',0.001),patch.object(opencode_transport,'TRANSIENT_429_MAX_DELAY',0.001):
            text,usage=await opencode_transport.request_json(owner,call,self.instructions,'CTX')
        self.assertEqual(json.loads(text),{'a':'ok'})
        self.assertEqual(len(self.requests),2)
        self.assertEqual(usage['rate_limit_retries'],1)
        self.assertEqual(usage['rate_limit_retry_statuses'],[429])

    async def test_short_retry_after_cooldown_is_shared_by_concurrent_calls(self):
        owner=http_owner(self.root,self.url)
        generic='{"error":{"type":"rate_limit_error","message":"Rate limit exceeded. Please try again later."}}'
        self.responses.extend([('json',429,generic,{'Retry-After':'0.02'}),('json',429,generic,{'Retry-After':'0.02'}),
            ('sse',[{'choices':[{'delta':{'content':'{"a":"ok"}'},'finish_reason':'stop'}]}])
            ,('sse',[{'choices':[{'delta':{'content':'{"a":"ok"}'},'finish_reason':'stop'}]}])])
        with patch.object(opencode_transport,'TRANSIENT_429_JITTER',0.0):
            results=await asyncio.gather(
                opencode_transport.request_json(owner,self._call_dir('shared1'),self.instructions,'ONE'),
                opencode_transport.request_json(owner,self._call_dir('shared2'),self.instructions,'TWO'))
        self.assertEqual([json.loads(text) for text,_ in results],[{'a':'ok'},{'a':'ok'}])
        self.assertEqual(len(self.requests),4)
        self.assertGreaterEqual(sum((u.get('rate_limit_retries') or 0) for _,u in results),1)

    async def test_http_keep_alive_reuses_same_connection_across_calls(self):
        call=self._call_dir('keepalive')
        owner=http_owner(self.root,self.url)
        connections=[];requests=[]
        async def handle(reader,writer):
            connections.append(id(writer))
            try:
                while True:
                    try:header=await reader.readuntil(b'\r\n\r\n')
                    except asyncio.IncompleteReadError:break
                    head,rest=header.split(b'\r\n\r\n',1)
                    headers={}
                    for line in head.decode('latin-1').split('\r\n')[1:]:
                        k,_,v=line.partition(':');headers[k.lower()]=v.strip()
                    need=int(headers.get('content-length') or 0)
                    while len(rest)<need:rest+=await reader.read(need-len(rest))
                    requests.append({'headers':headers,'body':json.loads(rest.decode())})
                    body=chunked_sse([{'choices':[{'delta':{'content':'{"a":"ok"}'},'finish_reason':'stop'}]}])
                    writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\nConnection: keep-alive\r\n\r\n'+body)
                    await writer.drain()
            finally:
                writer.close()
        server=await asyncio.start_server(handle,'127.0.0.1',0);self.addAsyncCleanup(server.wait_closed);self.addAsyncCleanup(server.close)
        url=f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1'
        keep_owner=http_owner(self.root,url)
        t1,u1=await opencode_transport.request_json(keep_owner,self._call_dir('ka1'),self.instructions,'ONE')
        t2,u2=await opencode_transport.request_json(keep_owner,self._call_dir('ka2'),self.instructions,'TWO')
        self.assertEqual((json.loads(t1),json.loads(t2)),({'a':'ok'},{'a':'ok'}))
        self.assertEqual(len(requests),2);self.assertEqual(len(connections),1)
        self.assertFalse(u1.get('connection_reused'));self.assertTrue(u2.get('connection_reused'))
        self.assertTrue(u1.get('connection_kept_alive'));self.assertTrue(u2.get('connection_kept_alive'))
        self.assertEqual(requests[0]['headers']['connection'],'keep-alive')
        self.assertEqual(requests[0]['headers']['x-opencode-session'],requests[1]['headers']['x-opencode-session'])
        await opencode_transport.close_idle_http_connections()

    async def test_http_stale_keep_alive_connection_is_replaced_once(self):
        connections=[];requests=[]
        async def handle(reader,writer):
            connections.append(1)
            try:
                header=await reader.readuntil(b'\r\n\r\n')
                head,rest=header.split(b'\r\n\r\n',1)
                headers={}
                for line in head.decode('latin-1').split('\r\n')[1:]:
                    k,_,v=line.partition(':');headers[k.lower()]=v.strip()
                need=int(headers.get('content-length') or 0)
                while len(rest)<need:rest+=await reader.read(need-len(rest))
                requests.append({'headers':headers,'body':json.loads(rest.decode())})
                body=chunked_sse([{'choices':[{'delta':{'content':'{"a":"ok"}'},'finish_reason':'stop'}]}])
                writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\nConnection: keep-alive\r\n\r\n'+body)
                await writer.drain()
                if len(connections)==1:
                    writer.close();await writer.wait_closed()
                    return
                await asyncio.sleep(1)
            except (asyncio.IncompleteReadError,ConnectionError):pass
            finally:
                writer.close()
        server=await asyncio.start_server(handle,'127.0.0.1',0);self.addAsyncCleanup(server.wait_closed);self.addAsyncCleanup(server.close)
        url=f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1'
        owner=http_owner(self.root,url)
        t1,u1=await opencode_transport.request_json(owner,self._call_dir('stale1'),self.instructions,'ONE')
        await asyncio.sleep(0.03)
        t2,u2=await opencode_transport.request_json(owner,self._call_dir('stale2'),self.instructions,'TWO')
        self.assertEqual((json.loads(t1),json.loads(t2)),({'a':'ok'},{'a':'ok'}))
        self.assertEqual(len(requests),2);self.assertEqual(len(connections),2)
        self.assertFalse(u2.get('connection_reused'))
        self.assertIn(u2.get('connection_reuse_retries'),(None,1))
        await opencode_transport.close_idle_http_connections()

    async def test_http_server_error_and_timeout_fail_cleanly(self):
        owner=http_owner(self.root,self.url)
        self.responses.append(('json',500,'{"error":{"message":"boom"}}'))
        with self.assertRaisesRegex(RuntimeError,'HTTP 500'):
            await opencode_transport.request_json(owner,self._call_dir('bad'),self.instructions,'CTX')
        fast=http_owner(self.root,self.url,timeout=0.15)
        self.responses.append(('hang',))
        with self.assertRaises(TimeoutError):
            await opencode_transport.request_json(fast,self._call_dir('timeout'),self.instructions,'CTX')
        self.assertTrue(fast.last_request_cleanup_confirmed)

    async def test_http_transient_502_retries_and_succeeds(self):
        owner=http_owner(self.root,self.url)
        orig_delay=opencode_transport.TRANSIENT_5XX_BASE_DELAY
        opencode_transport.TRANSIENT_5XX_BASE_DELAY=0.01
        try:
            self.responses.append(('json',502,''))
            self.responses.append(('json',503,'{"error":{"message":"unavailable"}}'))
            self.responses.append(('sse',[{'choices':[{'delta':{'content':'{"a":"recovered"}'},'finish_reason':'stop'}]}]))
            text,usage=await opencode_transport.request_json(owner,self._call_dir('gw502'),self.instructions,'CTX')
            self.assertEqual(json.loads(text),{'a':'recovered'})
            self.assertEqual(usage.get('gateway_retries'),2)
            self.assertEqual([r['status'] for r in usage['gateway_retry_records']],[502,503])
        finally:
            opencode_transport.TRANSIENT_5XX_BASE_DELAY=orig_delay


if __name__=='__main__':unittest.main()
