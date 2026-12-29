from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,patch

from eb_ai.campaign.controller import CampaignController,stopped_spy_approach
from eb_ai.campaign.general import CampaignPlan


class AgentOrderStateTests(unittest.IsolatedAsyncioTestCase):
    def actor(self, **changes):
        return {'x':180,'y':157,'order_idle':True,'moving':False,'route_points':0,
                'queued_route_segments':0,**changes}

    def test_short_idle_approach_is_not_a_native_mission_result(self):
        self.assertTrue(stopped_spy_approach(self.actor(),{'x':184,'y':157},{'end_turn_ready':True}))

    def test_unknown_busy_or_adjacent_agent_remains_unresolved(self):
        for changes in ({'order_idle':None},{'order_idle':False},{'moving':True},
                        {'route_points':1},{'queued_route_segments':1},{'x':183}):
            with self.subTest(changes=changes):
                self.assertFalse(stopped_spy_approach(self.actor(**changes),{'x':184,'y':157},{'end_turn_ready':True}))

    async def test_stopped_approach_discards_cached_strategy_until_reobservation(self):
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={'unit':'owned','invocation':'exact'}),Path(directory),turn_seconds=60)
            controller.settle_encounter=AsyncMock(return_value=[]);controller.await_interactive_map=AsyncMock(return_value={})
            actions={'spy':{'kind':'spy'},'attack':{'kind':'attack'},'end_turn':{'kind':'end_turn'}}
            controller.catalog=AsyncMock(return_value=({'money':1000},actions))
            controller.decide=AsyncMock(side_effect=[CampaignPlan(intent='Scout first',note='',actions=['spy','attack','end_turn']),
                CampaignPlan(intent='Reassess next season',note='No mission result occurred',actions=['end_turn'])])
            controller.execute=AsyncMock(side_effect=[{'ok':True,'invoked':True,'mission_status':'not-started','replan_required':True},
                {'ok':True,'invoked':True,'actor_balance_after':1000}])
            with patch('eb_ai.campaign.controller.CampaignGeneral',return_value=SimpleNamespace(close=AsyncMock())):
                result=await controller.run_turn({'faction':13,'turn':0,'serial':17,'managed':True})
            self.assertEqual(result['phase'],'orders-completed')
            self.assertEqual([c.args[1]['kind'] for c in controller.execute.await_args_list],['spy','end_turn'])
            self.assertEqual(controller.catalog.await_count,2)


class UnexecutedMissionOrderTests(unittest.IsolatedAsyncioTestCase):
    def setup(self,spy,targets):
        import asyncio
        sent=[]
        async def request(context,action,**kw):
            sent.append(action);return {'ok':True,'invoked':True,'reason':'stock spy travel/mission issued; await native result, no replay'}
        async def rpc(context,action,**kw):
            return {'characters':{'characters':[dict(spy)]},'nearby_targets':{'targets':targets},'ui_state':{'end_turn_ready':True,'roots':[]}}[action]
        client=SimpleNamespace(record={},request=request,agent_results=[],agent_changed=asyncio.Event(),failed=asyncio.Event(),failure=None)
        return sent,rpc,client

    async def run_spy(self,spy,targets,target):
        sent,rpc,client=self.setup(spy,targets)
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(client,Path(directory),turn_seconds=60);controller.rpc=rpc;controller.unselected_orders=True
            async def no_event(awaitable,timeout):
                awaitable.close();raise TimeoutError
            with patch('eb_ai.campaign.controller.asyncio.wait_for',new=no_event):
                try:return sent,await controller.execute({'faction':0,'turn':34,'serial':1},{'kind':'spy','identity':5,'actor_record_identity':9,'target':target})
                except Exception as error:return sent,error

    async def test_an_accepted_order_the_engine_never_runs_stops_the_run_with_evidence(self):
        from eb_ai.campaign.anomaly import UnexplainedStop
        spy={'id':0,'identity':5,'kind':0,'name':'Iason','x':234,'y':111,'movement':169.5,'moving':False,'route_points':0,
             'queued_route_segments':0,'order_idle':False,'native_order_type':25,'named_record_identity':9}
        target={'kind':'army','identity':77,'faction':20,'id':32,'x':235,'y':111}
        sent,outcome=await self.run_spy(spy,[target],target)
        self.assertIsInstance(outcome,UnexplainedStop)
        self.assertEqual(outcome.evidence['agent']['now']['native_order_type'],25)
        self.assertEqual(sent.count('spy_character'),1)

    async def test_a_stop_beside_another_faction_is_a_known_outcome(self):
        spy={'id':0,'identity':5,'kind':0,'name':'Gatalos','x':180,'y':157,'movement':94.7,'moving':False,'route_points':0,
             'queued_route_segments':0,'order_idle':True,'native_order_type':25,'named_record_identity':9}
        city={'kind':'city','identity':70,'faction':20,'id':2,'name':'Pantikapaion','x':184,'y':157}
        army={'kind':'army','identity':71,'faction':4,'id':8,'x':181,'y':158}
        sent,result=await self.run_spy(spy,[city,army],city)
        self.assertEqual(result['mission_status'],'not-started')
        self.assertEqual(result['stop_cause']['cause'],'zone-of-control')

    async def test_a_stop_with_movement_left_and_nothing_beside_stops_the_run(self):
        from eb_ai.campaign.anomaly import UnexplainedStop
        spy={'id':0,'identity':5,'kind':0,'name':'Gatalos','x':180,'y':157,'movement':94.7,'moving':False,'route_points':0,
             'queued_route_segments':0,'order_idle':True,'native_order_type':25,'named_record_identity':9}
        city={'kind':'city','identity':70,'faction':20,'id':2,'name':'Pantikapaion','x':184,'y':157}
        sent,outcome=await self.run_spy(spy,[city],city)
        self.assertIsInstance(outcome,UnexplainedStop)
        self.assertEqual(sent.count('spy_city'),1)
