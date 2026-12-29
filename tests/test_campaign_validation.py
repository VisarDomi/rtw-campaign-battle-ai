import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from eb_ai.campaign.validation import end_human_turn


class HumanTurnValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_pending_mandatory_report_does_not_spend_end_season_attempts(self):
        client=self.client();checks=[];ends=[]
        async def request(context,action,**kwargs):
            if action=='ui_state':
                checks.append(action)
                return {'ok':True,'end_turn_ready':True,'pending_test_report':{'identity':10} if len(checks)<4 else None}
            ends.append(action);self.assertGreaterEqual(len(checks),5)
            client.campaign_state={'faction':9,'turn':8,'serial':2,'test_human_ends':1}
            return {'ok':True,'invoked':True,'test_human_end_limit':1}
        client.request=request
        with tempfile.TemporaryDirectory() as name:
            await end_human_turn(client,human=0,turn=8,expected_count=1,limit=1,
                receipt_path=Path(name)/'failed.json',timeout=1,interval=.001)
        self.assertEqual(ends,['test_end_turn'])

    def client(self):
        return SimpleNamespace(record={'scope':'development','campaign_factions':'all-npc','test_human_turns':1},
            failure=None,campaign_state={'faction':0,'turn':8,'serial':1,'test_human_ends':0})

    async def test_invoked_but_unadvanced_turn_is_never_reissued(self):
        client=self.client();calls=[]
        async def request(state,action,**kwargs):
            calls.append(action)
            if action=='ui_state':return {'ok':True,'end_turn_ready':True}
            return {'ok':True,'invoked':True,'test_human_end_limit':1}
        client.request=request
        with tempfile.TemporaryDirectory() as name:
            path=Path(name)/'failed.json'
            with self.assertRaises(TimeoutError):
                await end_human_turn(client,human=0,turn=8,expected_count=1,limit=1,receipt_path=path,timeout=.08,interval=.01)
            retained=json.loads(path.read_text());self.assertTrue(retained['invoked']);self.assertFalse(retained['replay_allowed'])
        self.assertEqual(calls.count('test_end_turn'),1)

    async def test_turn_acceptance_requires_native_actual_advance(self):
        client=self.client();calls=[]
        async def request(state,action,**kwargs):
            calls.append(action)
            if action=='ui_state':return {'ok':True,'end_turn_ready':len(calls)>1}
            client.campaign_state={'faction':9,'turn':8,'serial':2,'test_human_ends':1}
            return {'ok':True,'invoked':True,'test_human_end_limit':1}
        client.request=request
        with tempfile.TemporaryDirectory() as name:
            result=await end_human_turn(client,human=0,turn=8,expected_count=1,limit=1,receipt_path=Path(name)/'failed.json',timeout=1,interval=.001)
        self.assertEqual(result['actual_advance']['faction'],9)
        self.assertEqual(calls[:3],['ui_state']*3);self.assertEqual(calls.count('test_end_turn'),1)

    async def test_explicit_native_event_gate_refusal_can_be_followed_by_a_fresh_attempt(self):
        client=self.client();attempts=[]
        async def request(state,action,**kwargs):
            if action=='ui_state':return {'ok':True,'end_turn_ready':True}
            attempts.append(action)
            if len(attempts)==1:return {'ok':True,'invoked':True,'test_human_end_limit':1,'end_turn_blocked':True}
            client.campaign_state={'faction':9,'turn':8,'serial':2,'test_human_ends':1}
            return {'ok':True,'invoked':True,'test_human_end_limit':1,'end_turn_blocked':False}
        client.request=request
        with tempfile.TemporaryDirectory() as name:
            result=await end_human_turn(client,human=0,turn=8,expected_count=1,limit=1,
                receipt_path=Path(name)/'failed.json',timeout=1,interval=.001)
        self.assertEqual(len(result['attempts']),2)
        self.assertTrue(result['attempts'][0]['end_turn_blocked'])
        self.assertEqual(result['actual_advance']['test_human_ends'],1)


if __name__=='__main__':unittest.main()
