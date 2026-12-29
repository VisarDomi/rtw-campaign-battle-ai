import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from eb_ai.battle.codex_general import CodexGeneral
from eb_ai.transport.codex_transport import request_json


class CommanderCancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_retains_partial_provider_output_and_reaps_before_retry(self):
        create=asyncio.create_subprocess_exec;children=[]
        async def decision(*args,**kwargs):
            child=await create(sys.executable,'-c',
                'import sys,time;print("partial event",flush=True);print("partial diagnostic",file=sys.stderr,flush=True);time.sleep(10)',**kwargs)
            children.append(child);return child
        with tempfile.TemporaryDirectory() as directory,patch('eb_ai.transport.codex_transport.asyncio.create_subprocess_exec',side_effect=decision):
            root=Path(directory);instructions=root/'instructions.txt';instructions.write_text('No native orders')
            owner=SimpleNamespace(bin='/unused-model',model='gpt-6-luna',effort='low',schema=root/'schema.json',timeout=.1,proc=None)
            with self.assertRaises(TimeoutError):await request_json(owner,root,instructions,'read-only context')
            self.assertTrue(owner.last_request_cleanup_confirmed)
            self.assertIn('partial event',(root/'events.jsonl').read_text());self.assertIn('partial diagnostic',(root/'stderr.txt').read_text())
            self.assertIsNotNone(children[0].returncode)
            with self.assertRaises(ProcessLookupError):os.killpg(children[0].pid,0)

    async def test_battle_end_cancellation_reaps_real_process_and_is_not_a_model_failure(self):
        create=asyncio.create_subprocess_exec;started=asyncio.Event();children=[]
        async def decision(*args,**kwargs):
            child=await create(sys.executable,'-c','import time;time.sleep(30)',**kwargs)
            children.append(child);started.set()
            await asyncio.sleep(.1) # cancel before the provider returns its child acknowledgement
            return child
        with tempfile.TemporaryDirectory() as directory,patch('eb_ai.battle.codex_general.shutil.which',return_value='/unused-model'),\
             patch('eb_ai.battle.codex_general._ensure_briefing'),patch('eb_ai.battle.codex_general._user_message',return_value='Battle time0'),\
             patch('eb_ai.battle.codex_general.system_prompt',return_value='Finite local cancellation test'),\
             patch('eb_ai.battle.codex_general.asyncio.create_subprocess_exec',side_effect=decision):
            general=CodexGeneral(directory=Path(directory));task=asyncio.create_task(general.plan(SimpleNamespace(ai_alliance=0,briefing=''),SimpleNamespace(t=0),None))
            try:
                await asyncio.wait_for(started.wait(),timeout=3);await asyncio.sleep(0)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):await task
                receipt=json.loads(next(Path(directory).glob('*/receipt.json')).read_text())
                self.assertEqual(receipt['phase'],'cancelled')
                self.assertIsNotNone(children[0].returncode)
                with self.assertRaises(ProcessLookupError):os.killpg(children[0].pid,0)
            finally:
                task.cancel();await asyncio.gather(task,return_exceptions=True);await general.close()
