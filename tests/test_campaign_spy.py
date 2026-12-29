import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,patch

from eb_ai.campaign.controller import CampaignController,pending_agent_travel


class SpyExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_recent_results_keep_the_event_name_and_exclude_hidden_diagnostics_and_other_factions(self):
        with tempfile.TemporaryDirectory() as directory:
            client=SimpleNamespace(record={},agent_results=[
                {'owner':17,'mission':'bribe','actor_record_identity':123,'actor_name':'Original diplomat',
                 'native_result':0,'private_native_chance':5,'private_native_roll':91,'serial':1},
                {'owner':20,'mission':'bribe','actor_name':'Foreign diplomat','native_result':1}])
            controller=CampaignController(client,Path(directory),turn_seconds=60)
            packets={'cities':{'money':0,'cities':[]},'armies':{'armies':[]},'characters':{'characters':[]},
                'nearby_targets':{'targets':[],'observation':'native perceived fixture'}}
            controller.rpc=AsyncMock(side_effect=lambda context,action,**kwargs:packets[action])
            report,_=await controller.catalog({'faction':17,'turn':1,'name':'scythia'},[],'',set())
            self.assertEqual(report['recent_agent_results'],[{'owner':17,'mission':'bribe',
                'actor_name':'Original diplomat','native_result':0}])

    async def test_sabotage_catalog_requires_capability_and_no_existing_agent_route(self):
        actor={'id':0,'identity':100,'named_record_identity':101,'kind':1,'name':'Own assassin',
            'x':1,'y':1,'movement':100,'leading_units':0,'move_candidates':[]}
        target={'kind':'city','id':2,'identity':200,'faction':20,'name':'Perceived city','x':2,'y':2}
        with tempfile.TemporaryDirectory() as name:
            client=SimpleNamespace(record={},sabotage_supported=True)
            controller=CampaignController(client,Path(name),turn_seconds=60)
            packets={'cities':{'money':0,'cities':[]},'armies':{'armies':[]},'characters':{'characters':[actor]},
                'nearby_targets':{'targets':[],'observation':'native perceived fixture'},'sabotage_targets':{'targets':[target]}}
            controller.rpc=AsyncMock(side_effect=lambda context,action,**kwargs:packets[action])
            for capability,route,expected in [(True,0,1),(False,0,0),(True,1,0)]:
                client.sabotage_supported=capability;actor['queued_route_segments']=route
                _,actions=await controller.catalog({'faction':17,'turn':1,'name':'scythia'},[],'',set())
                offered=[a for a in actions.values() if a['kind']=='sabotage']
                self.assertEqual(len(offered),expected)
                if offered:self.assertEqual(offered[0]['target'],target)

    def setUp(self):
        self.directory=tempfile.TemporaryDirectory();self.addCleanup(self.directory.cleanup)
        self.actor={'id':4,'identity':100,'named_record_identity':101}
        self.target={'id':2,'identity':200,'kind':'city','faction':20}
        self.client=SimpleNamespace(record={},agent_results=[],agent_changed=asyncio.Event(),
            failed=asyncio.Event(),failure=None)
        self.controller=CampaignController(self.client,Path(self.directory.name)/'controller',turn_seconds=60)
        self.action={'kind':'spy','identity':100,'actor_record_identity':101,'target':self.target}
        self.context={'faction':17,'turn':24,'serial':2}

    async def test_native_success_is_matched_to_the_owned_actor(self):
        async def request(context,action,**arguments):
            self.client.agent_results.extend([
                {'mission':'spy','owner':1,'actor_record_identity':101,'native_result':0},
                {'mission':'spy','owner':17,'actor_record_identity':101,'native_result':2}])
            self.client.agent_changed.set();return {'ok':True,'invoked':True}
        self.client.request=AsyncMock(side_effect=request)
        self.controller.rpc=AsyncMock(side_effect=[{'characters':[self.actor]},
            {'targets':[self.target]},{},{'characters':[self.actor]},{'targets':[self.target]},{'roots':[]}])
        with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
            result=await self.controller.execute(self.context,self.action)
        self.assertTrue(result['mission_succeeded']);self.assertTrue(result['actor_survived'])
        self.assertEqual(result['native_result']['owner'],17)
        self.client.request.assert_awaited_once()

    async def test_native_failure_with_agent_death_is_a_completed_mission(self):
        async def request(context,action,**arguments):
            self.client.agent_results.append({'mission':'spy','owner':17,'actor_record_identity':101,'native_result':0})
            return {'ok':True,'invoked':True}
        self.client.request=AsyncMock(side_effect=request)
        self.controller.rpc=AsyncMock(side_effect=[{'characters':[self.actor]},
            {'targets':[self.target]},{},{'characters':[]},{'targets':[self.target]},{'roots':[]}])
        with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
            result=await self.controller.execute(self.context,self.action)
        self.assertTrue(result['ok']);self.assertFalse(result['mission_succeeded']);self.assertFalse(result['actor_survived'])
        self.client.request.assert_awaited_once()

    async def test_lost_target_is_refused_before_actor_selection_or_mission(self):
        self.client.request=AsyncMock();self.controller.rpc=AsyncMock(side_effect=[
            {'characters':[self.actor]},{'targets':[]}])
        result=await self.controller.execute(self.context,self.action)
        self.assertFalse(result['invoked']);self.client.request.assert_not_awaited()

    async def test_city_besieged_after_planning_is_refused_before_selecting_or_moving_spy(self):
        self.client.request=AsyncMock();self.controller.rpc=AsyncMock(side_effect=[
            {'characters':[self.actor]},{'targets':[{**self.target,'under_siege':True}]}])
        result=await self.controller.execute(self.context,self.action)
        self.assertFalse(result['invoked']);self.client.request.assert_not_awaited()

    async def test_assassination_uses_its_own_mission_result_and_handles_native_death(self):
        target={**self.target,'kind':4};self.action.update(kind='assassinate',target=target)
        async def request(context,action,**arguments):
            self.assertEqual(action,'assassinate_character')
            self.client.agent_results.extend([
                {'mission':'spy','owner':17,'actor_record_identity':101,'native_result':2},
                {'mission':'assassinate','owner':17,'actor_record_identity':101,'native_result':0,'actor_fate':0}])
            return {'ok':True,'invoked':True}
        self.client.request=AsyncMock(side_effect=request)
        self.controller.rpc=AsyncMock(side_effect=[{'characters':[self.actor]},
            {'targets':[target]},{},{'characters':[]},{'targets':[]},{'roots':[]}])
        with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
            result=await self.controller.execute(self.context,self.action)
        self.assertTrue(result['ok']);self.assertFalse(result['mission_succeeded']);self.assertFalse(result['actor_survived'])
        self.assertEqual(result['native_result']['mission'],'assassinate')
        self.client.request.assert_awaited_once()

    async def test_partial_mission_travel_returns_pending_without_replay_or_success_claim(self):
        before={**self.actor,'x':0,'y':0,'movement':80,'route_points':0,'moving':False}
        after={**before,'x':3,'y':2,'movement':4,'route_points':5}
        self.client.request=AsyncMock(return_value={'ok':True,'invoked':True})
        self.controller.rpc=AsyncMock(side_effect=[{'characters':[before]},{'targets':[self.target]},
            {},{'characters':[after]},{'end_turn_ready':True},{'characters':[after]},{'end_turn_ready':True}])
        with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
            result=await self.controller.execute(self.context,self.action)
        self.assertTrue(result['mission_pending']);self.assertEqual(result['mission_status'],'travel-pending')
        self.assertNotIn('mission_succeeded',result);self.assertNotIn('native_result',result)
        self.client.request.assert_awaited_once()

    async def test_sabotage_matches_only_its_own_native_result(self):
        self.action['kind']='sabotage'
        async def request(context,action,**arguments):
            self.assertEqual(action,'sabotage_city')
            self.client.agent_results.extend([
                {'mission':'assassinate','owner':17,'actor_record_identity':101,'native_result':0},
                {'mission':'sabotage','owner':17,'actor_record_identity':101,'native_result':2,'actor_fate':3}])
            return {'ok':True,'invoked':True}
        self.client.request=AsyncMock(side_effect=request)
        self.controller.rpc=AsyncMock(side_effect=[{'characters':[self.actor]},
            {'targets':[self.target]},{},{'characters':[self.actor]},{'targets':[]},{'roots':[]}])
        with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
            result=await self.controller.execute(self.context,self.action)
        self.assertTrue(result['mission_succeeded']);self.assertTrue(result['actor_survived'])
        self.assertEqual(result['native_result']['mission'],'sabotage')
        self.client.request.assert_awaited_once()

    def test_stationary_route_requires_actual_progress_and_native_map_readiness(self):
        before={'identity':1,'x':0,'y':0,'movement':80}
        after={**before,'x':1,'route_points':4,'moving':False}
        self.assertTrue(pending_agent_travel(before,after,{'end_turn_ready':True}))
        for changes in ({'identity':2},{'route_points':0},{'moving':True}):
            self.assertFalse(pending_agent_travel(before,{**after,**changes},{'end_turn_ready':True}))
        self.assertFalse(pending_agent_travel(before,after,{'end_turn_ready':False}))
        self.assertFalse(pending_agent_travel({**before,'route_points':4},{**after,'x':0},{'end_turn_ready':True}))

    def test_a_fresh_multiseason_queue_can_be_pending_before_any_affordable_first_step(self):
        before={'identity':1,'x':0,'y':0,'movement':1,'route_points':0,'queued_route_segments':0}
        after={**before,'queued_route_segments':2,'moving':False}
        self.assertTrue(pending_agent_travel(before,after,{'end_turn_ready':True}))


if __name__=='__main__':unittest.main()
