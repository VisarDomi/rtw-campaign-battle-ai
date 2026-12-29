import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from eb_ai.transport.claude_transport import child_environment,command,MAX_SCHEMA_ARGUMENT,InvalidModelAnswer
from eb_ai.battle.codex_general import CodexGeneral
from eb_ai.transport.codex_transport import request_json
from eb_ai.transport.model_choice import CAMPAIGN_MODEL,CAMPAIGN_EFFORT,backend


def fake_cli(root,body):
    path=root/'claude';path.write_text('#!'+sys.executable+'\nimport json,os,sys\nprompt=sys.stdin.read()\n'+body);path.chmod(0o755)
    return str(path)


def owner(root,binary,timeout=10):
    schema=root/'schema.json';schema.write_text(json.dumps({'type':'object','properties':{'a':{'type':'string'}},'required':['a'],'additionalProperties':False}))
    return SimpleNamespace(backend='claude-code',bin=binary,model='claude-haiku-5-5',effort='low',schema=schema,timeout=timeout,proc=None)


class ClaudeTransportTests(unittest.IsolatedAsyncioTestCase):
    def test_campaign_selection_follows_priority_default(self):
        from eb_ai.transport.model_choice import BATTLE_MODEL,BATTLE_EFFORT,PROVIDER_PRIORITY
        self.assertEqual((CAMPAIGN_MODEL,CAMPAIGN_EFFORT),PROVIDER_PRIORITY[0])
        self.assertEqual((BATTLE_MODEL,BATTLE_EFFORT),PROVIDER_PRIORITY[0])
        self.assertEqual(backend('claude-haiku-5-5'),'claude-code')
        self.assertEqual(backend('opencode-go/deepseek-v4.1-flash'),'opencode')
        self.assertEqual(backend('gpt-6-luna'),'codex')

    def test_parent_session_binding_is_not_inherited(self):
        env=child_environment({'PATH':'/bin','HOME':'/h','CLAUDECODE':'1','CLAUDE_EFFORT':'xhigh','CLAUDE_CODE_SESSION_ID':'s',
            'CLAUDE_CODE_MESSAGING_TOKEN':'t','CLAUDE_PID':'1','MAX_THINKING_TOKENS':'0','CLAUDE_CONFIG_DIR':'/c','CLAUDE_CODE_OAUTH_TOKEN':'o'})
        self.assertEqual(env,{'PATH':'/bin','HOME':'/h','CLAUDE_CONFIG_DIR':'/c','CLAUDE_CODE_OAUTH_TOKEN':'o'})

    def test_campaign_and_battle_decisions_keep_the_prompt_cache(self):
        from eb_ai.campaign.general import CampaignGeneral
        from eb_ai.battle.codex_general import CodexGeneral
        self.assertTrue(CampaignGeneral.prompt_cache)
        self.assertTrue(getattr(CodexGeneral,'prompt_cache',True))
        self.assertEqual(child_environment({'PATH':'/bin'},prompt_cache=False),{'PATH':'/bin','DISABLE_PROMPT_CACHING':'1'})
        self.assertEqual(child_environment({'PATH':'/bin','DISABLE_PROMPT_CACHING':'1'},prompt_cache=True),{'PATH':'/bin'})
        self.assertEqual(child_environment({'PATH':'/bin','DISABLE_PROMPT_CACHING':'1'}),{'PATH':'/bin'})

    def test_command_has_no_tools_settings_or_persistence(self):
        args=command(SimpleNamespace(bin='claude',model='claude-haiku-5-5',effort='low'),Path('/i.txt'),'{}')
        joined=' '.join(args)
        for flag in ('--tools ','--strict-mcp-config','--setting-sources ','--no-session-persistence','--disable-slash-commands','--effort low','--json-schema {}','--system-prompt-file /i.txt'):
            self.assertIn(flag,joined)
        self.assertEqual(args[args.index('--tools')+1],'');self.assertEqual(args[args.index('--setting-sources')+1],'')

    def test_general_selects_claude_binary_for_claude_models(self):
        with tempfile.TemporaryDirectory() as directory,patch('eb_ai.battle.codex_general.shutil.which',side_effect=lambda name:'/bin/'+name):
            self.assertEqual(CodexGeneral(model='claude-haiku-5-5',directory=Path(directory)).bin,'/bin/claude')
            self.assertEqual(CodexGeneral(model='gpt-6-luna',directory=Path(directory)).bin,'/bin/codex')

    async def test_structured_output_becomes_plan_and_usage(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);instructions=root/'instructions.txt';instructions.write_text('rules')
            binary=fake_cli(root,'assert "CLAUDECODE" not in os.environ and prompt=="ctx"\n'
                'print(json.dumps({"type":"result","subtype":"success","is_error":False,"num_turns":2,"duration_ms":5,"total_cost_usd":0.001,'
                '"structured_output":{"a":"b"},"permission_denials":[],"usage":{"input_tokens":3,"output_tokens":4,"output_tokens_details":{"thinking_tokens":1}}}))\n')
            o=owner(root,binary)
            with patch.dict(os.environ,{'CLAUDECODE':'1'}):text,usage=await request_json(o,root,instructions,'ctx')
            self.assertEqual(json.loads(text),{'a':'b'});self.assertEqual(json.loads((root/'plan.json').read_text()),{'a':'b'})
            self.assertEqual((usage['input_tokens'],usage['output_tokens'],usage['thinking_tokens'],usage['turns']),(3,4,1,2))
            self.assertTrue(o.last_request_cleanup_confirmed)

    async def test_relative_call_directory_still_finds_instructions(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);call=root/'call';call.mkdir();(call/'instructions.txt').write_text('rules')
            binary=fake_cli(root,'i=sys.argv[sys.argv.index("--system-prompt-file")+1]\nassert os.path.isabs(i) and open(i).read()=="rules"\n'
                'print(json.dumps({"type":"result","is_error":False,"structured_output":{"a":"b"}}))\n')
            previous=os.getcwd();os.chdir(root)
            try:text,_=await request_json(owner(root,binary),Path('call'),Path('call/instructions.txt'),'ctx')
            finally:os.chdir(previous)
            self.assertEqual(json.loads(text),{'a':'b'})

    async def test_errors_and_tool_attempts_are_refused(self):
        for result,code,message in (({'type':'result','is_error':True,'result':'rate limited'},1,'rate limited'),
                                    ({'type':'result','is_error':False,'structured_output':{'a':'b'},'permission_denials':[{'tool':'Bash'}]},0,'attempted a tool'),
                                    ({'type':'result','is_error':False,'result':'{}'},0,'no structured output')):
            with tempfile.TemporaryDirectory() as directory:
                root=Path(directory);instructions=root/'instructions.txt';instructions.write_text('rules')
                binary=fake_cli(root,'print('+repr(json.dumps(result))+');sys.exit('+str(code)+')\n')
                with self.assertRaisesRegex(RuntimeError,message):await request_json(owner(root,binary),root,instructions,'ctx')
                self.assertFalse((root/'plan.json').exists())

    async def test_schema_retry_exhaustion_gets_one_fresh_request_then_an_invalid_answer(self):
        retry=json.dumps({'type':'user','message':{'content':[{'type':'tool_result','is_error':True,'content':'orders: must have at most 12 items'}]}})
        failed=json.dumps({'type':'result','subtype':'error_max_structured_output_retries','is_error':True})
        success=json.dumps({'type':'result','subtype':'success','is_error':False,'structured_output':{'a':'b'}})
        limit=json.dumps({'type':'rate_limit_event','rate_limit_info':{'status':'allowed'}})
        for outcomes,expected in (((failed,success),2),((failed,failed),None)):
            with tempfile.TemporaryDirectory() as directory:
                root=Path(directory);instructions=root/'instructions.txt';instructions.write_text('rules')
                binary=fake_cli(root,'n=len([p for p in os.listdir(".") if p.startswith("claude-events")])\n'
                    'print('+repr(retry)+');print('+repr(limit)+');print('+repr(outcomes)+'[n-1]);sys.exit(1 if n==1 or '+repr(outcomes[1])+'.count("error_max") else 0)\n')
                if expected:
                    text,usage=await request_json(owner(root,binary),root,instructions,'ctx')
                    self.assertEqual((json.loads(text),usage['attempts'],usage['rate_limit']),({'a':'b'},2,{'status':'allowed'}))
                else:
                    with self.assertRaises(InvalidModelAnswer) as error:await request_json(owner(root,binary),root,instructions,'ctx')
                    self.assertIsInstance(error.exception,ValueError);self.assertIn('at most 12 items',str(error.exception))
                self.assertTrue((root/'claude-events-2.jsonl').exists() and (root/'stderr-2.txt').exists())

    async def test_non_structured_tool_use_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);instructions=root/'instructions.txt';instructions.write_text('rules')
            use=json.dumps({'type':'assistant','message':{'content':[{'type':'tool_use','name':'Bash'}]}})
            binary=fake_cli(root,'print('+repr(use)+');print(json.dumps({"type":"result","is_error":False,"structured_output":{"a":"b"}}))\n')
            with self.assertRaisesRegex(RuntimeError,'attempted a tool: Bash'):await request_json(owner(root,binary),root,instructions,'ctx')

    async def test_oversized_schema_is_refused_before_spawning(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);o=owner(root,'/nonexistent');o.schema.write_text(json.dumps({'enum':['x'*MAX_SCHEMA_ARGUMENT]}))
            with self.assertRaisesRegex(RuntimeError,'safe command argument'):await request_json(o,root,root/'i.txt','ctx')
            self.assertFalse((root/'claude-events.jsonl').exists())

    async def test_timeout_reaps_the_owned_process_group(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);instructions=root/'instructions.txt';instructions.write_text('rules')
            binary=fake_cli(root,'import time;print("partial",file=sys.stderr,flush=True);time.sleep(30)\n')
            o=owner(root,binary,timeout=.5);spawned=[]
            create=asyncio.create_subprocess_exec
            async def tracked(*args,**kwargs):
                child=await create(*args,**kwargs);spawned.append(child);return child
            with patch('eb_ai.transport.codex_transport.asyncio.create_subprocess_exec',side_effect=tracked):
                with self.assertRaises(TimeoutError):await request_json(o,root,instructions,'ctx')
            self.assertTrue(o.last_request_cleanup_confirmed);self.assertIn('partial',(root/'stderr.txt').read_text())
            with self.assertRaises(ProcessLookupError):os.killpg(spawned[0].pid,0)


if __name__=='__main__':
    unittest.main()


class UsageScheduleTests(unittest.TestCase):
    def test_schedule_follows_five_hour_remaining_and_window_reset(self):
        import eb_ai.transport.model_choice as choice
        self.assertFalse(choice.SCHEDULE_ENABLED)
        with tempfile.TemporaryDirectory() as directory,patch.object(choice,'USAGE_FILE',Path(directory)/'usage.json'),patch.object(choice,'LIMITS_FILE',Path(directory)/'provider-limits.json'):
            choice.record_usage({'unifiedWindows':{'five_hour':{'utilization':0.1,'resetsAt':1000}}},now=100)
            self.assertEqual(choice.scheduled_campaign_model(now=100)[:2],(choice.CAMPAIGN_MODEL,choice.CAMPAIGN_EFFORT))
        with tempfile.TemporaryDirectory() as directory,patch.object(choice,'USAGE_FILE',Path(directory)/'usage.json'),patch.object(choice,'LIMITS_FILE',Path(directory)/'provider-limits.json'),patch.object(choice,'SCHEDULE_ENABLED',True):
            self.assertEqual(choice.scheduled_campaign_model(now=100)[:2],('claude-haiku-5-5','low'))
            for used,expected in ((0.5,'claude-opus-5-5'),(0.79,'claude-opus-5-5'),(0.85,'claude-sonnet-5-5'),(0.95,'claude-haiku-5-5')):
                choice.record_usage({'unifiedWindows':{'five_hour':{'utilization':used,'resetsAt':1000}}},now=100)
                self.assertEqual(choice.scheduled_campaign_model(now=100)[0],expected)
            self.assertEqual(choice.scheduled_campaign_model(now=1000)[:2],('claude-opus-5-5','xhigh'))
            self.assertEqual(choice.request_timeout('claude-opus-5-5','xhigh'),600);self.assertEqual(choice.TURN_BOUNDS['claude-haiku-5-5'],180)
            self.assertEqual(choice.side_models('claude-haiku-5-5:low,claude-opus-5-5:xhigh'),[('claude-haiku-5-5','low'),('claude-opus-5-5','xhigh')])
