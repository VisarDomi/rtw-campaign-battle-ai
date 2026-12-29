import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from eb_ai.transport import model_choice
from eb_ai.transport import opencode_transport
from eb_ai.transport.codex_transport import ProviderLimitError,is_rate_limit_text,parse_reset_at,request_json


def fake_opencode(root,body,name='opencode'):
    path=root/name
    path.write_text('#!'+sys.executable+'\nimport json,os,sys\n'
        'if sys.argv[1:3]==["session","delete"]:sys.exit(0)\n'
        'open(os.path.join(os.path.dirname(__file__),"opencode-calls.txt"),"a").write("call\\n")\n'
        'prompt=sys.stdin.read()\n'+body)
    path.chmod(0o755);return str(path)


def fake_claude(root,body,name='claude'):
    path=root/name
    path.write_text('#!'+sys.executable+'\nimport json,os,sys\n'
        'open(os.path.join(os.path.dirname(__file__),"claude-calls.txt"),"a").write("call\\n")\n'
        'prompt=sys.stdin.read()\n'+body)
    path.chmod(0o755);return str(path)


class ProviderPriorityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory();self.root=Path(self.directory.name)
        self.limits=self.root/'provider-limits.json'
        self.usage=self.root/'claude-usage.json'
        self.instructions=self.root/'instructions.txt';self.instructions.write_text('rules')
        self.schema=self.root/'schema.json'
        self.schema.write_text(json.dumps({'type':'object','properties':{'a':{'type':'string'}},'required':['a'],'additionalProperties':False}))
        self._patches=[
            patch.object(model_choice,'LIMITS_FILE',self.limits),
            patch.object(model_choice,'USAGE_FILE',self.usage),
            patch.object(opencode_transport,'ROOT',self.root/'opencode-isolated'),
        ]
        for p in self._patches:p.start()

    def tearDown(self):
        for p in reversed(self._patches):p.stop()
        self.directory.cleanup()

    def _owner(self,model,effort,bin_path,allow_failover=True):
        return SimpleNamespace(backend=model_choice.backend(model),bin=bin_path,model=model,effort=effort,
                               schema=self.schema,timeout=10,proc=None,allow_failover=allow_failover)

    def test_defaults_priority_and_campaign_override(self):
        # The user's order (2026-12-17): Go-plan DeepSeek Flash non-fast first, now at playable effort none
        # (high emitted 7k-10k reasoning tokens / 156 s on a real prompt; none took 5.6 s), then Haiku medium.
        self.assertEqual(model_choice.PROVIDER_PRIORITY,(('opencode-go/deepseek-v4.1-flash','none'),
            ('claude-haiku-5-5','medium')))
        self.assertEqual((model_choice.CAMPAIGN_MODEL,model_choice.CAMPAIGN_EFFORT),('opencode-go/deepseek-v4.1-flash','none'))
        self.assertEqual((model_choice.BATTLE_MODEL,model_choice.BATTLE_EFFORT),('opencode-go/deepseek-v4.1-flash','none'))
        self.assertEqual(model_choice.provider_of('opencode/deepseek-v4.1-flash-free'),'opencode')
        self.assertEqual(model_choice.provider_of('opencode-go/deepseek-v4.1-flash'),'opencode-go')
        self.assertEqual(model_choice.CAMPAIGN_PRESETS['free-high'],('opencode/deepseek-v4.1-flash-free','high'))
        self.assertEqual(model_choice.CAMPAIGN_PRESETS['deepseek-high'],('opencode-go/deepseek-v4.1-flash','high'))
        self.assertEqual(model_choice.CAMPAIGN_PRESETS['deepseek'],('opencode-go/deepseek-v4.1-flash','none'))
        self.assertEqual(model_choice.CAMPAIGN_PRESETS['deepseek-none'],('opencode-go/deepseek-v4.1-flash','none'))
        with patch.dict(os.environ,{model_choice.OVERRIDE_ENV:'opencode-go/deepseek-v4.1-flash:low'}):
            self.assertEqual(model_choice.campaign_override(),('opencode-go/deepseek-v4.1-flash','low'))
        with patch.dict(os.environ,{model_choice.OVERRIDE_ENV:'opencode-go/deepseek-v4.1-flash:none'}):
            self.assertEqual(model_choice.campaign_override(),('opencode-go/deepseek-v4.1-flash','none'))
        with patch.dict(os.environ,{model_choice.OVERRIDE_ENV:'claude-haiku-5-5:medium'}):
            self.assertEqual(model_choice.campaign_override(),('claude-haiku-5-5','medium'))
            self.assertEqual(model_choice.battle_choice(),('claude-haiku-5-5','medium'))
        with patch.dict(os.environ,{},clear=False):
            os.environ.pop(model_choice.OVERRIDE_ENV,None)
            self.assertEqual(model_choice.battle_choice(),(model_choice.BATTLE_MODEL,model_choice.BATTLE_EFFORT))
        with patch.dict(os.environ,{model_choice.OVERRIDE_ENV:'bad-model:low'}):
            with self.assertRaises(ValueError):model_choice.campaign_override()

    def test_opencode_cost_estimation_and_limit_text_matching(self):
        usd,basis=model_choice.estimate_opencode_usd('opencode-go/deepseek-v4.1-flash',
            {'input_tokens':1_000_000,'cache_read_input_tokens':1_000_000,'output_tokens':500_000,'reasoning_tokens':500_000,'cost':0.0})
        self.assertAlmostEqual(usd,0.15+0.003+0.60,places=5)
        self.assertIn('deepseek-v4.1-flash',basis)
        self.assertTrue(is_rate_limit_text('HTTP 429: 5-hour usage limit reached, try again in 20m'))
        self.assertFalse(is_rate_limit_text('Variant unavailable for opencode-go/deepseek-v4.1-flash: bogus'))
        self.assertAlmostEqual(parse_reset_at('try again in 1h 30m',now=1000),1000+5400,places=1)
        usd,basis=model_choice.estimate_opencode_usd('opencode/deepseek-v4.1-flash-free',{'input_tokens':1_000_000,'output_tokens':1_000,'cost':0.0})
        self.assertEqual(usd,0.0);self.assertIn('free',basis)
        # The free gateway's refusal text (also what an all-denied, tool-less request gets).
        self.assertTrue(is_rate_limit_text('Free usage limit reached. Connect a provider or subscribe to OpenCode Go to keep going, or switch models.'))

    async def test_haiku_limit_fails_over_to_go_deepseek_and_free_honors_retry_after(self):
        # Explicit Haiku medium hitting its limit fails over to OpenCode Go DeepSeek Flash at the playable
        # priority effort (none) with Go's own DENY_ALL permissions; explicit free model request hitting 429 honors retryAfterMs.
        oc_bin=fake_opencode(self.root,'model=sys.argv[sys.argv.index("-m")+1]\n'
            'if "flash-free" in model:\n'
            '    print(json.dumps({"type":"error","sessionID":"s1","error":{"type":"provider.free-limit","status":429,"retryAfterMs":4262000,"message":"Free usage limit reached. Connect a provider or subscribe to OpenCode Go to keep going, or switch models."}}));sys.exit(1)\n'
            'print(json.dumps({"type":"text","sessionID":"s2","part":{"type":"text","text":"{\\"a\\":\\"from_go\\"}"}}))\n')
        cl_bin=fake_claude(self.root,'print(json.dumps({"type":"result","is_error":True,"result":"You have hit your 5-hour usage limit"}));sys.exit(1)\n')
        bins={'opencode':oc_bin,'claude-code':cl_bin}
        with patch.object(model_choice,'binary',side_effect=lambda m:bins[model_choice.backend(m)]):
            call=self.root/'call-haiku';call.mkdir()
            o=self._owner('claude-haiku-5-5','medium',cl_bin,allow_failover=True)
            text,_=await request_json(o,call,self.instructions,'ctx')
            self.assertEqual(json.loads(text),{'a':'from_go'})
            self.assertEqual((o.last_model,o.last_effort),('opencode-go/deepseek-v4.1-flash','none'))
            self.assertEqual([x['provider'] for x in o.last_failover],['claude-code'])
            self.assertIsNotNone(model_choice.active_limit('claude-haiku-5-5'))
            go_config=json.loads((call/'failover-1'/'opencode.json').read_text())
            self.assertEqual(go_config['permission'],{'*':'deny'})
            self.assertEqual(go_config['enabled_providers'],['opencode-go'])
            # Explicit free model request skips limited Haiku and fails over to Go, recording retryAfterMs.
            call_free=self.root/'call-free';call_free.mkdir()
            o_free=self._owner(model_choice.FREE_DEEPSEEK,'high',oc_bin,allow_failover=True)
            before=time.time()
            text2,_=await request_json(o_free,call_free,self.instructions,'ctx')
            self.assertEqual(json.loads(text2),{'a':'from_go'})
            lim=model_choice.active_limit('opencode/deepseek-v4.1-flash-free')
            self.assertIsNotNone(lim)
            self.assertGreater(lim['reset_at']-before,4000)
            free_config=json.loads((call_free/'failover-0'/'opencode.json').read_text())
            self.assertEqual(free_config['permission'],{'*':'deny','read':'ask'})
            self.assertEqual(free_config['enabled_providers'],['opencode'])

    async def test_opencode_limit_fails_over_to_haiku_persists_cooldown_and_recovers(self):
        oc_bin=fake_opencode(self.root,'print(json.dumps({"type":"error","sessionID":"s1","error":{"type":"provider.rate-limit","status":429,"message":"5-hour limit reached, try again in 10m"}}));sys.exit(1)\n')
        cl_bin=fake_claude(self.root,'print(json.dumps({"type":"result","is_error":False,"structured_output":{"a":"from_haiku"},"total_cost_usd":0.002,"usage":{"input_tokens":10,"output_tokens":5}}))\n')
        bins={'opencode':oc_bin,'claude-code':cl_bin}
        with patch.object(model_choice,'binary',side_effect=lambda m:bins[model_choice.backend(m)]):
            # Call 1: OpenCode Go hits 429 -> persist cooldown -> fail over to Haiku medium.
            call1=self.root/'call1';call1.mkdir()
            o=self._owner('opencode-go/deepseek-v4.1-flash','high',oc_bin,allow_failover=True)
            text,usage=await request_json(o,call1,self.instructions,'ctx')
            self.assertEqual(json.loads(text),{'a':'from_haiku'})
            self.assertEqual((o.last_model,o.last_effort),('claude-haiku-5-5','medium'))
            self.assertEqual([x['provider'] for x in o.last_failover],['opencode-go'])
            self.assertEqual((o.model,o.effort),('opencode-go/deepseek-v4.1-flash','high'))
            self.assertIsNotNone(model_choice.active_limit('opencode-go/deepseek-v4.1-flash'))
            self.assertEqual(len((self.root/'opencode-calls.txt').read_text().splitlines()),1)
            self.assertEqual(len((self.root/'claude-calls.txt').read_text().splitlines()),1)
            # Call 2: while OpenCode Go is limited, skips OpenCode completely and goes straight to Haiku.
            call2=self.root/'call2';call2.mkdir()
            text2,_=await request_json(o,call2,self.instructions,'ctx')
            self.assertEqual(json.loads(text2),{'a':'from_haiku'})
            self.assertEqual(len((self.root/'opencode-calls.txt').read_text().splitlines()),1)
            self.assertEqual(len((self.root/'claude-calls.txt').read_text().splitlines()),2)
            # Simulate cooldown expiry and OpenCode Go recovering: Priority 1 is used again and limit cleared.
            data=json.loads(self.limits.read_text());data['opencode-go']['reset_at']=time.time()-1
            self.limits.write_text(json.dumps(data))
            oc_ok=fake_opencode(self.root,'print(json.dumps({"type":"text","sessionID":"s2","part":{"type":"text","text":"{\\"a\\":\\"back_to_deepseek\\"}"}}))\n'
                'print(json.dumps({"type":"step_finish","sessionID":"s2","part":{"type":"step-finish","cost":0,"tokens":{"input":100,"output":10,"reasoning":50,"cache":{"read":0,"write":0}}}}))\n',name='opencode-ok')
            bins['opencode']=oc_ok
            o.bin=oc_ok
            call3=self.root/'call3';call3.mkdir()
            text3,usage3=await request_json(o,call3,self.instructions,'ctx')
            self.assertEqual(json.loads(text3),{'a':'back_to_deepseek'})
            self.assertEqual((o.last_model,o.last_effort),('opencode-go/deepseek-v4.1-flash','high'))
            self.assertEqual(o.last_failover,[])
            self.assertIsNone(model_choice.active_limit('opencode-go/deepseek-v4.1-flash'))
            self.assertGreater(usage3['api_equivalent_usd'],0.0)

    async def test_priority_gate_and_concurrent_limit_skip(self):
        import asyncio
        gate=opencode_transport._PriorityGate(1)
        order=[]
        async def worker(label,priority,hold=0.0):
            async with gate.acquire(priority):
                order.append(label)
                if hold:await asyncio.sleep(hold)
        t0=asyncio.create_task(worker('holder',10,hold=0.05))
        await asyncio.sleep(0.01)
        t_bg2=asyncio.create_task(worker('bg-20',20))
        t_bg1=asyncio.create_task(worker('bg-11',11))
        t_fg=asyncio.create_task(worker('fg-0',0))
        await asyncio.gather(t0,t_bg2,t_bg1,t_fg)
        self.assertEqual(order,['holder','fg-0','bg-11','bg-20'])
        # Concurrent tasks queued behind a rate-limited provider must skip it once the first hits 429.
        oc_bin=fake_opencode(self.root,'import time;time.sleep(0.03)\n'
            'print(json.dumps({"type":"error","sessionID":"s1","error":{"type":"provider.rate-limit","status":429,"retryAfterMs":60000,"message":"rate limited"}}));sys.exit(1)\n',name='oc-429')
        cl_bin=fake_claude(self.root,'print(json.dumps({"type":"result","is_error":False,"structured_output":{"a":"ok_haiku"}}))\n',name='cl-ok')
        bins={'opencode':oc_bin,'claude-code':cl_bin}
        with patch.dict(os.environ,{opencode_transport.CONCURRENCY_ENV:'1'}),patch.object(model_choice,'binary',side_effect=lambda m:bins[model_choice.backend(m)]):
            calls=[]
            for i in range(4):
                d=self.root/('conc-'+str(i));d.mkdir()
                o=self._owner('opencode-go/deepseek-v4.1-flash','high',oc_bin,allow_failover=True)
                calls.append(request_json(o,d,self.instructions,'ctx'))
            results=await asyncio.gather(*calls)
            self.assertTrue(all(json.loads(t)=={'a':'ok_haiku'} for t,_ in results))
            # With concurrency=1, only the first call actually spawned opencode; the other 3 skipped immediately.
            self.assertEqual(len((self.root/'opencode-calls.txt').read_text().splitlines()),1)
            self.assertEqual(len((self.root/'claude-calls.txt').read_text().splitlines()),4)

    async def test_non_limit_error_never_fails_over(self):
        oc_bin=fake_opencode(self.root,'print(json.dumps({"type":"error","sessionID":"s1","error":{"type":"provider.no-route","message":"Variant unavailable"}}));sys.exit(1)\n')
        cl_bin=fake_claude(self.root,'print(json.dumps({"type":"result","is_error":False,"structured_output":{"a":"should_not_run"}}))\n')
        bins={'opencode':oc_bin,'claude-code':cl_bin}
        with patch.object(model_choice,'binary',side_effect=lambda m:bins[model_choice.backend(m)]):
            call=self.root/'call-bug';call.mkdir()
            o=self._owner('opencode-go/deepseek-v4.1-flash','high',oc_bin,allow_failover=True)
            with self.assertRaisesRegex(RuntimeError,'Variant unavailable'):
                await request_json(o,call,self.instructions,'ctx')
            self.assertFalse((self.root/'claude-calls.txt').exists())
            self.assertIsNone(model_choice.active_limit('opencode-go/deepseek-v4.1-flash'))

    async def test_pinned_no_failover_and_both_limited_raise_limit_error(self):
        oc_bin=fake_opencode(self.root,'print(json.dumps({"type":"error","sessionID":"s1","error":{"type":"provider.rate-limit","status":429,"message":"Too many requests"}}));sys.exit(1)\n')
        cl_bin=fake_claude(self.root,'print(json.dumps({"type":"result","is_error":True,"result":"You have hit your 5-hour usage limit"}));sys.exit(1)\n')
        bins={'opencode':oc_bin,'claude-code':cl_bin}
        with patch.object(model_choice,'binary',side_effect=lambda m:bins[model_choice.backend(m)]):
            call1=self.root/'call-pinned';call1.mkdir()
            o_pinned=self._owner('opencode-go/deepseek-v4.1-flash','low',oc_bin,allow_failover=False)
            with self.assertRaises(ProviderLimitError):
                await request_json(o_pinned,call1,self.instructions,'ctx')
            self.assertFalse((self.root/'claude-calls.txt').exists())
            call2=self.root/'call-both';call2.mkdir()
            o_both=self._owner('opencode-go/deepseek-v4.1-flash','high',oc_bin,allow_failover=True)
            with self.assertRaisesRegex(ProviderLimitError,'All priority providers hit limits'):
                await request_json(o_both,call2,self.instructions,'ctx')
            self.assertTrue((self.root/'claude-calls.txt').exists())


if __name__=='__main__':
    unittest.main()
