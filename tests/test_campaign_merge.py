import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,patch
from eb_ai.campaign.controller import CampaignController
from eb_ai.campaign.general import CampaignPlan


class FriendlyMergeTests(unittest.IsolatedAsyncioTestCase):
    def fixtures(self,*,merged=False,lost=False,stopped=False,beside=()):
        actor={'id':2,'identity':100,'army_identity':200,'x':97,'y':188,'movement':80,'route_points':0,'queued_route_segments':0}
        target={'id':3,'identity':101,'army_identity':201,'x':89,'y':191}
        first={'identity':200,'units':[{'identity':500,'campaign_soldiers':80}]}
        second={'identity':201,'units':[{'identity':501,'campaign_soldiers':120}]}
        client=SimpleNamespace(record={},request=AsyncMock(return_value={'ok':True,'invoked':True}))
        calls=0
        async def rpc(context,kind,**arguments):
            nonlocal calls
            if kind=='characters':
                current=actor if not calls else {**actor,'x':91,'y':190,'movement':9.944,'moving':False,'queued_route_segments':1}
                if stopped and calls:current={**actor,'x':93,'y':189,'movement':40.0,'moving':False,'order_idle':True}
                return {'characters':[current,target]}
            if kind=='armies':
                calls+=1
                if calls==1:return {'armies':[first,second]}
                if merged:return {'armies':[{'identity':300,'units':first['units']+second['units']}]}
                return {'armies':[first,{**second,'units':[{'identity':501,'campaign_soldiers':119}]} if lost else second]}
            if kind=='ui_state':return {'end_turn_ready':True}
            if kind=='nearby_targets':return {'targets':list(beside)}
            return {'ok':True}
        action={'kind':'join','identity':100,'target_identity':101,'army_identity':200,'target_army_identity':201}
        return client,rpc,action

    async def test_partial_native_approach_is_pending_and_not_reported_as_a_merge(self):
        client,rpc,action=self.fixtures()
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(client,Path(directory),turn_seconds=60);controller.rpc=AsyncMock(side_effect=rpc)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):result=await controller.execute_join({'faction':11},action)
        self.assertTrue(result['action_pending']);self.assertFalse(result['merge_completed'])
        self.assertNotIn('merged_units',result);self.assertTrue(result['troop_census_conserved'])
        client.request.assert_awaited_once()

    async def test_actual_combined_roster_can_replace_the_army_container(self):
        client,rpc,action=self.fixtures(merged=True)
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(client,Path(directory),turn_seconds=60);controller.rpc=AsyncMock(side_effect=rpc);controller.settle_encounter=AsyncMock(return_value=[])
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):result=await controller.execute_join({'faction':11},action)
        self.assertTrue(result['merge_completed']);self.assertEqual(result['merged_units'],2)
        controller.settle_encounter.assert_awaited_once_with({'faction':11},wait_for_map=True)

    async def test_second_join_of_already_merged_armies_is_a_noop_success(self):
        actor={'id':2,'identity':100,'army_identity':200,'x':1,'y':2,'leading_units':3}
        target={'id':3,'identity':101,'army_identity':200,'x':1,'y':2,'leading_units':0}
        armies=[{'identity':200,'units':[{'identity':500,'campaign_soldiers':80},{'identity':501,'campaign_soldiers':120}]}]
        client=SimpleNamespace(record={},request=AsyncMock())
        async def rpc(context,kind,**arguments):
            if kind=='characters':return {'characters':[actor,target]}
            if kind=='armies':return {'armies':armies}
            raise AssertionError(kind)
        action={'kind':'join','identity':100,'target_identity':101,'army_identity':200,'target_army_identity':201}
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(client,Path(directory),turn_seconds=60);controller.rpc=AsyncMock(side_effect=rpc)
            result=await controller.execute_join({'faction':11},action)
        self.assertTrue(result['ok']);self.assertFalse(result['invoked']);self.assertTrue(result['already_merged'])
        self.assertTrue(result['merge_completed']);self.assertEqual(result['merged_units'],2)
        client.request.assert_not_awaited()

    async def test_a_join_chain_rebases_to_live_armies_and_the_current_army_leader(self):
        # Earlier merge put Krateros (100) as a sub-general (leading_units 0) in Kalos's army 200; now a
        # planned join rebased onto Kalos's army must merge the current combined army into Antonios's army 201.
        krateros={'id':2,'identity':100,'army_identity':200,'x':1,'y':2,'leading_units':0,'kind':5}
        kalos={'id':4,'identity':102,'army_identity':200,'x':1,'y':2,'leading_units':3,'kind':5}
        antonios={'id':3,'identity':101,'army_identity':201,'x':2,'y':2,'leading_units':4,'kind':5}
        first={'identity':200,'units':[{'identity':500,'campaign_soldiers':80},{'identity':501,'campaign_soldiers':120}]}
        second={'identity':201,'units':[{'identity':502,'campaign_soldiers':90}]}
        merged={'identity':400,'units':first['units']+second['units']}
        calls=0
        async def rpc(context,kind,**arguments):
            nonlocal calls
            if kind=='characters':
                cs=[krateros,kalos,antonios]
                if calls:cs=[{**kalos,'x':2,'y':2,'leading_units':7},{**krateros,'x':2,'y':2},{**antonios,'x':2,'y':2,'leading_units':0}]
                return {'characters':cs}
            if kind=='armies':
                calls+=1
                return {'armies':[first,second] if calls==1 else [merged]}
            if kind=='ui_state':return {'end_turn_ready':True}
            return {'ok':True}
        client=SimpleNamespace(record={},request=AsyncMock(return_value={'ok':True,'invoked':True}))
        action={'kind':'join','identity':100,'target_identity':101,'army_identity':999,'target_army_identity':998}
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(client,Path(directory),turn_seconds=60);controller.rpc=AsyncMock(side_effect=rpc)
            controller.settle_encounter=AsyncMock(return_value=[])
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):result=await controller.execute_join({'faction':11},action)
        self.assertTrue(result['merge_completed']);self.assertEqual(result['merged_units'],3)
        call=client.request.await_args
        self.assertEqual((call.kwargs['character'],call.kwargs['identity']),(4,102))
        self.assertEqual((call.kwargs['target'],call.kwargs['target_identity']),(3,101))
        self.assertEqual(result['rebased_join']['actor_leader_id'],4)
        self.assertEqual(result['rebased_join']['armies'],[200,201])

    async def test_an_approach_that_stops_beside_another_faction_is_a_verified_replan_not_a_failure(self):
        city={'kind':'city','faction':16,'id':12,'name':'Damaskos','x':94,'y':189}
        client,rpc,action=self.fixtures(stopped=True,beside=[city])
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(client,Path(directory),turn_seconds=60);controller.rpc=AsyncMock(side_effect=rpc)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):result=await controller.execute_join({'faction':11},action)
        self.assertTrue(result['replan_required']);self.assertFalse(result['ok']);self.assertTrue(result['invoked'])
        self.assertEqual(result['movement_status'],'native-merge-approach-stopped');self.assertTrue(result['troop_census_conserved'])
        self.assertEqual(result['stop_cause']['cause'],'zone-of-control')

    async def test_an_approach_that_stops_for_no_known_cause_stops_the_run(self):
        from eb_ai.campaign.anomaly import UnexplainedStop
        client,rpc,action=self.fixtures(stopped=True)
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(client,Path(directory),turn_seconds=60);controller.rpc=AsyncMock(side_effect=rpc)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
                with self.assertRaises(UnexplainedStop) as raised:await controller.execute_join({'faction':11},action)
        self.assertEqual(raised.exception.evidence['army']['now']['movement'],40.0)

    async def test_an_exchange_panel_after_an_order_stops_the_run(self):
        from eb_ai.campaign.anomaly import UnexplainedStop
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={}),Path(directory),turn_seconds=60)
            controller._execute=AsyncMock(return_value={'ok':True,'invoked':True,'encounters':[{'closed_exchange_panel':True}]})
            with self.assertRaises(UnexplainedStop):await controller.execute({'faction':0},{'kind':'garrison','id':'garrison-1'})
            controller._execute=AsyncMock(return_value={'ok':True,'invoked':True,'encounters':[]})
            self.assertTrue((await controller.execute({'faction':0},{'kind':'garrison','id':'garrison-1'}))['ok'])

    async def test_exchange_panel_after_a_zero_path_order_is_a_known_replan(self):
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={}),Path(directory),turn_seconds=60)
            controller._execute=AsyncMock(return_value={'ok':True,'invoked':True,'prepared_action':{'path_count':0,'order_field':0,'movement':93.6},
                'encounters':[{'closed_exchange_panel':True}]})
            result=await controller.execute({'faction':5},{'kind':'garrison','identity':1,'city_identity':2,'name':'Hasdrubal'})
        self.assertFalse(result['ok']);self.assertTrue(result['replan_required']);self.assertTrue(result['exchange_panel_closed'])
        self.assertIn('path_count 0',result['reason'])

    async def test_exchange_panel_after_compound_order_from_enemy_zoc_is_a_known_replan(self):
        from eb_ai.campaign.anomaly import UnexplainedStop
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={}),Path(directory),turn_seconds=60)
            controller._execute=AsyncMock(return_value={'ok':True,'invoked':True,
                'prepared_action':{'vtable':'029bbbc0','type':0,'path_count':7,'order_field':63.3465,'movement':72.8,'in_enemy_zoc':True},
                'encounters':[{'closed_exchange_panel':True}]})
            result=await controller.execute({'faction':6},{'kind':'garrison','identity':959025732,'city_identity':967414116,'name':'Lvcivs'})
            self.assertFalse(result['ok']);self.assertTrue(result['replan_required']);self.assertTrue(result['exchange_panel_closed'])
            self.assertIn('zone of control',result['reason'])
            join_res=await controller.execute({'faction':6},{'kind':'join','identity':1,'target_identity':2,'name':'Lvcivs'})
            self.assertFalse(join_res['ok']);self.assertTrue(join_res['replan_required']);self.assertTrue(join_res['exchange_panel_closed'])
            controller._execute=AsyncMock(return_value={'ok':True,'invoked':True,
                'prepared_action':{'vtable':'029bbbc0','type':0,'path_count':7,'order_field':63.3465,'movement':72.8,'in_enemy_zoc':False},
                'encounters':[{'closed_exchange_panel':True}]})
            with self.assertRaises(UnexplainedStop):
                await controller.execute({'faction':6},{'kind':'garrison','identity':959025732,'city_identity':967414116,'name':'Lvcivs'})

    async def test_a_battle_on_the_way_is_settled_and_replans(self):
        client,rpc,action=self.fixtures(lost=True)
        async def blocked(context,kind,**arguments):
            if kind=='ui_state':return {'end_turn_ready':False}
            return await rpc(context,kind,**arguments)
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(client,Path(directory),turn_seconds=60);controller.rpc=AsyncMock(side_effect=blocked)
            controller.settle_encounter=AsyncMock(return_value=[{'choice':'prebattle_auto_resolve_button'}])
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):result=await controller.execute_join({'faction':11},action)
        self.assertTrue(result['replan_required']);self.assertEqual(result['movement_status'],'native-merge-approach-interrupted')
        controller.settle_encounter.assert_awaited_once_with({'faction':11},wait_for_map=True)

    async def test_stale_join_after_earlier_route_changing_orders_is_refused_without_native_call(self):
        actor={'id':2,'identity':100,'army_identity':200,'x':89,'y':146,'movement':25.8,'moving':False,
               'leading_units':7,'queued_route_segments':2,'queued_route_destination':{'x':84,'y':148}}
        target={'id':3,'identity':101,'army_identity':201,'x':91,'y':147,'leading_units':1,'moving':False}
        armies=[{'identity':200,'units':[{'identity':500,'campaign_soldiers':80},{'identity':502,'campaign_soldiers':40}]},
                {'identity':201,'units':[{'identity':501,'campaign_soldiers':120}]}]
        client=SimpleNamespace(record={},request=AsyncMock())
        async def rpc(context,kind,**arguments):
            if kind=='characters':return {'characters':[actor,target]}
            if kind=='armies':return {'armies':armies}
            raise AssertionError(kind)
        action={'kind':'join','identity':100,'target_identity':101,'army_identity':200,'target_army_identity':201,
                'from_x':89,'from_y':146,'queued_route_segments':1,'queued_route_destination':{'x':94,'y':146},
                'target_x':91,'target_y':147}
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(client,Path(directory),turn_seconds=60);controller.rpc=AsyncMock(side_effect=rpc)
            result=await controller.execute_join({'faction':6},action)
        self.assertFalse(result['ok']);self.assertFalse(result['invoked']);client.request.assert_not_awaited()
        self.assertIn('stale after earlier orders',result['reason']);self.assertIn('route changed',result['reason'])

    async def test_the_animation_speed_up_is_suspended_for_the_merge_and_restored(self):
        client,rpc,action=self.fixtures(merged=True)
        client.animation_speed_up_toggle_supported=True;client.failure=None
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(client,Path(directory),turn_seconds=60);controller.rpc=AsyncMock(side_effect=rpc);controller.settle_encounter=AsyncMock(return_value=[])
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):result=await controller.execute_join({'faction':11},action)
        self.assertTrue(result['merge_completed'])
        calls=[(c.args[1],c.kwargs.get('enabled')) for c in client.request.await_args_list]
        self.assertEqual(calls,[('animation_speed_up',False),('join_army',None),('animation_speed_up',True)])

    async def test_a_fast_join_that_opens_the_exchange_panel_closes_it_and_replans(self):
        client,rpc,action=self.fixtures()
        client.close_exchange_supported=True
        async def with_panel(context,kind,**arguments):
            if kind=='ui_state':return {'end_turn_ready':False,'roots':[{'name':'exchange_scroll'}]}
            return await rpc(context,kind,**arguments)
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(client,Path(directory),turn_seconds=60);controller.fast_joins=True
            controller.rpc=AsyncMock(side_effect=with_panel)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):result=await controller.execute_join({'faction':11},action)
        self.assertTrue(result['replan_required']);self.assertEqual(result['movement_status'],'native-merge-exchange-panel')
        self.assertNotIn('select_character',[c.args[1] for c in controller.rpc.await_args_list])
        self.assertIn('close_exchange_panel',[c.args[1] for c in client.request.await_args_list])

    async def test_pending_classification_does_not_weaken_the_soldier_census_gate(self):
        client,rpc,action=self.fixtures(lost=True)
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(client,Path(directory),turn_seconds=60);controller.rpc=AsyncMock(side_effect=rpc)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()),self.assertRaisesRegex(RuntimeError,'troop census'):
                await controller.execute_join({'faction':11},action)

    async def test_pending_merge_reobserves_before_a_cached_attack_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            client=SimpleNamespace(record={'unit':'owned','invocation':'exact'})
            controller=CampaignController(client,Path(directory),turn_seconds=60)
            controller.settle_encounter=AsyncMock(return_value=[]);controller.await_interactive_map=AsyncMock(return_value={})
            # The attack is by the army still on its way to join: it waits; the build and end_turn still run.
            actions={'join':{'kind':'join','identity':100,'army_identity':200,'target_identity':101,'target_army_identity':201},
                     'attack':{'kind':'attack','identity':100,'army_identity':200,'target':{'identity':900}},
                     'build':{'kind':'build','city_identity':7},'end_turn':{'kind':'end_turn'}}
            controller.catalog=AsyncMock(return_value=({'money':1000},actions))
            controller.decide=AsyncMock(side_effect=[CampaignPlan(intent='group first',note='wait',actions=['join','attack','build','end_turn'])])
            controller.execute=AsyncMock(side_effect=[{'ok':True,'invoked':True,'action_pending':True},{'ok':True,'invoked':True},
                                                      {'ok':True,'invoked':True,'actor_balance_after':1000}])
            with patch('eb_ai.campaign.controller.CampaignGeneral',return_value=SimpleNamespace(close=AsyncMock())):
                result=await controller.run_turn({'faction':11,'turn':0,'serial':11,'managed':True})
            self.assertEqual(result['phase'],'orders-completed')
            self.assertEqual([c.args[1]['kind'] for c in controller.execute.await_args_list],['join','build','end_turn'])
            self.assertEqual(controller.catalog.await_count,1)
            self.assertIn('on its way to join',[o for o in result['outcomes'] if o.get('action_id')=='attack'][0]['result']['reason'])
