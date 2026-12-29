import tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch
from eb_ai.campaign.controller import CampaignController


class SiegeEquipmentTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_order_is_confirmed_by_the_siege_queue(self):
        reads=[{'ok':True,'target':77,'queue_count':0},{'ok':True,'target':77,'queue_count':0},{'ok':True,'target':77,'queue_count':1}]
        sent=[]
        async def request(context,action,**kw):
            sent.append((action,kw))
            if action=='siege_equipment':return reads.pop(0)
            if action=='queue_siege_equipment':return {'ok':True,'invoked':True}
            return {'ok':True}
        client=SimpleNamespace(record={},request=request)
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(client,Path(d)/'c',turn_seconds=60);controller.frames=AsyncMock()
            result=await controller.execute({'faction':4},{'kind':'siege_equipment','army_identity':5,'equipment':1,'target':77})
        self.assertTrue(result['ok']);self.assertEqual(result['queued'],'ladders')
        self.assertEqual(sent[1],('queue_siege_equipment',{'army_identity':5,'equipment':1,'require_ok':False}))

    async def test_an_army_that_left_the_siege_is_a_clean_refusal(self):
        async def request(context,action,**kw):
            return {'ok':True,'target':99,'queue_count':0}
        client=SimpleNamespace(record={},request=request)
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(client,Path(d)/'c',turn_seconds=60)
            result=await controller.execute({'faction':4},{'kind':'siege_equipment','army_identity':5,'equipment':0,'target':77})
        self.assertFalse(result['ok']);self.assertFalse(result['invoked'])


if __name__=='__main__':unittest.main()


class EncounterRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_button_not_yet_enabled_is_pressed_again(self):
        encounters=[{'ok':True,'choices':['siege_assault_button','siege_maintain_button']}]*2+[{'ok':True,'choices':[],'map_ready':True}]
        replies=[{'ok':False,'invoked':False,'reason':'exact enabled encounter option required'},{'ok':True,'invoked':True}]
        sent=[]
        async def request(context,action,**kw):
            sent.append((action,kw.get('choice')))
            return replies.pop(0)
        client=SimpleNamespace(record={},request=request)
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(client,Path(d)/'c',turn_seconds=60)
            async def rpc(context,action,**kw):return encounters.pop(0) if len(encounters)>1 else encounters[0]
            controller.rpc=rpc;controller.settle=AsyncMock()
            results=await controller.settle_encounter({'faction':7,'turn':3,'serial':9},preserve_queued_siege=True)
        self.assertEqual([s for s in sent if s[0]=='encounter_choice'],[('encounter_choice','siege_maintain_button')]*2)
        self.assertEqual(results,[{'choice':'siege_maintain_button','reply':{'ok':True,'invoked':True}}])


class ReportRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_report_that_stops_being_openable_is_read_again(self):
        report={'identity':11,'event_type':84,'can_open':True}
        encounters=[{'ok':True,'choices':[],'pending_test_report':report}]*2+[{'ok':True,'choices':[],'map_ready':True}]
        replies=[{'ok':False,'invoked':False,'reason':'report popup already shown'},{'ok':True,'invoked':True}]
        sent=[]
        async def request(context,action,**kw):
            sent.append(action)
            return replies.pop(0)
        client=SimpleNamespace(record={},request=request)
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(client,Path(d)/'c',turn_seconds=60)
            async def rpc(context,action,**kw):return encounters.pop(0) if len(encounters)>1 else encounters[0]
            controller.rpc=rpc;controller.settle=AsyncMock()
            results=await controller.settle_encounter({'faction':0,'turn':2,'serial':42})
            self.assertTrue((Path(d)/'c'/'report-refusals.json').exists())
        self.assertEqual(sent,['open_test_report']*2)
        self.assertEqual(results,[{'opened_report':report,'reply':{'ok':True,'invoked':True}}])
        self.assertEqual(controller.report_refusals[0]['reason'],'report popup already shown')

    async def test_a_report_refused_after_invocation_stays_fatal(self):
        report={'identity':11,'event_type':84,'can_open':True}
        async def request(context,action,**kw):return {'ok':False,'invoked':True,'reason':'x'}
        client=SimpleNamespace(record={},request=request)
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(client,Path(d)/'c',turn_seconds=60)
            async def rpc(context,action,**kw):return {'ok':True,'choices':[],'pending_test_report':report}
            controller.rpc=rpc;controller.settle=AsyncMock()
            with self.assertRaises(RuntimeError):await controller.settle_encounter({'faction':0,'turn':2,'serial':42})
