import tempfile
import asyncio
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,patch
from eb_ai.campaign.controller import CampaignController
from eb_ai.campaign.transport import roster,execute,offer_actions


async def cooperative_sleep(_delay,_sleep=asyncio.sleep):
    await _sleep(0)


class CargoObservationTests(unittest.IsolatedAsyncioTestCase):
    async def test_embarked_army_is_located_in_its_fleet_and_has_no_land_orders(self):
        def unit(identifier):return {'identity':identifier,'type':'test troop','campaign_soldiers':120}
        armies=[{'id':0,'identity':100,'units':[unit(1000)]},
            {'id':1,'identity':200,'transport_fleet_identity':100,'units':[unit(2000),unit(2001)]}]
        actors=[{'id':0,'identity':10,'army_identity':100,'name':'Admiral','kind':3,'x':3,'y':3,
                 'movement':80,'leading_units':1,'move_candidates':[{'x':4,'y':3,'owner':None}]},
                {'id':1,'identity':20,'army_identity':200,'name':'Embarked general','kind':5,'x':3,'y':3,
                 'movement':80,'leading_units':2,'move_candidates':[{'x':3,'y':4,'owner':None}]}]
        with tempfile.TemporaryDirectory() as directory:
            client=SimpleNamespace(record={},vision_supported=True,naval_movement_supported=True,disband_supported=True)
            controller=CampaignController(client,Path(directory),turn_seconds=60)
            packets={'cities':{'money':0,'cities':[]},'armies':{'armies':armies},'characters':{'characters':actors},
                'vision':{'width':10,'height':10},'structures':{},
                'nearby_targets':{'targets':[],'observation':'native perceived fixture'}}
            def rpc(context,action,**kwargs):
                if action=='disband_options':
                    self.fail('Neither cargo nor its loaded carrying fleet may be offered for disbanding')
                return packets[action]
            controller.rpc=AsyncMock(side_effect=rpc)
            state,actions=await controller.catalog({'faction':17,'turn':1,'name':'scythia'},[],'',set())
            self.assertEqual(state['armies'][1]['location'],{'kind':'embarked','fleet_army_id':0,
                'admiral_character_id':0,'x':3,'y':3})
            self.assertEqual([c['character_id'] for c in state['character_march_catalog']],[0])
            self.assertNotIn('march-character-1',actions)
            self.assertTrue(all(a.get('identity')!=20 for a in actions.values()))
            self.assertEqual(sum(len(a['units']) for a in state['armies']),3)
            self.assertNotIn('transport_fleet_identity',state['armies'][1])


class TransportEndpointTests(unittest.IsolatedAsyncioTestCase):
    def fixtures(self):
        ship={'id':0,'identity':100,'units':[{'identity':1000,'campaign_soldiers':40}]}
        army={'id':1,'identity':200,'units':[{'identity':2000,'campaign_soldiers':120}]}
        actors=[{'id':0,'identity':10,'army_identity':100,'kind':3,'x':3,'y':3},
                {'id':1,'identity':20,'army_identity':200,'kind':5,'x':3,'y':4,'movement':80}]
        action={'kind':'embark','identity':20,'army_identity':200,'fleet_identity':10,
            'fleet_army_identity':100,'roster_sha256':roster(army)}
        return ship,army,actors,action

    async def test_boarding_requires_the_actual_cargo_and_complete_unchanged_troops(self):
        from unittest.mock import AsyncMock
        for missing_troops in (False,True):
            ship,army,actors,action=self.fixtures();state={'embarked':False,'selected':False}
            async def request(context,kind,**kwargs):
                state['embarked']=True;return {'ok':True,'invoked':True}
            async def rpc(context,kind,**arguments):
                if kind=='characters':return {'characters':actors}
                if kind=='select_character':state['selected']=True;return {'ok':True}
                if kind=='transport_inventory':return {'fleets':[{'fleet_identity':100,'cargo_identity':300 if state['embarked'] else 0,'cargo_units':[{'identity':2000}]}]}
                current=army if not state['embarked'] else {**army,'identity':300,'transport_fleet_identity':100}
                if missing_troops and state['embarked']:current={**current,'units':[]}
                return {'armies':[ship,current]}
            client=SimpleNamespace(failure=None,request=AsyncMock(side_effect=request))
            controller=SimpleNamespace(client=client,rpc=rpc)
            with self.subTest(missing_troops=missing_troops),patch('eb_ai.campaign.transport.asyncio.sleep',new=cooperative_sleep):
                if missing_troops:
                    with self.assertRaisesRegex(RuntimeError,'soldier counts'):await asyncio.wait_for(execute(controller,{'faction':6},action),1)
                else:
                    result=await asyncio.wait_for(execute(controller,{'faction':6},action),1)
                    self.assertTrue(result['transport_endpoint_verified'])
                    self.assertTrue(result['owned_troop_census_conserved'])
                self.assertFalse(state['selected'],'transport must not select the character (exchange_scroll)')
                client.request.assert_awaited_once()
                self.assertEqual(client.request.call_args.kwargs['roster_sha256'],roster(army))

    async def test_exchange_panel_or_zero_path_approach_is_a_normal_replan_not_an_unexplained_stop(self):
        for case in ('exchange','zero_path'):
            ship,army,actors,action=self.fixtures()
            # actor 8 tiles away from the fleet (same as v15i turn 18 faction 5)
            actors[1]['x']=11;actors[1]['y']=4
            action['fleet_army_identity']=100
            requests=[]
            async def request(context,kind,**kwargs):
                requests.append((kind,kwargs));return {'ok':True,'invoked':True,'reason':'native friendly-fleet approach issued; exact cargo/unit endpoint must be observed',
                    'prepared_action':{'path_count':0,'order_field':0,'movement':80,'prepared':1}}
            fleet={'fleet_identity':100,'identity':101,'character':0,'x':3,'y':4,'cargo_identity':0,'cargo_units':[],'landing_options':[],'ships':1}
            async def rpc(context,kind,**arguments):
                if kind=='characters':return {'characters':actors}
                if kind=='armies':return {'armies':[ship,army]}
                if kind=='transport_inventory':return {'fleets':[fleet]}
                if kind=='ui_state':
                    roots=[{'name':'exchange_scroll'}] if case=='exchange' and not any(r[0]=='close_exchange_panel' for r in requests) else [{'name':'strat_ui'}]
                    return {'ok':True,'end_turn_ready':True,'roots':roots}
                if kind=='nearby_targets':return {'targets':[]}
                return {'ok':True}
            client=SimpleNamespace(failure=None,request=AsyncMock(side_effect=request),close_exchange_supported=True)
            with patch('eb_ai.campaign.transport.asyncio.sleep',new=cooperative_sleep):
                result=await asyncio.wait_for(execute(SimpleNamespace(client=client,rpc=rpc),{'faction':6},action),2)
            self.assertFalse(result['ok']);self.assertTrue(result['invoked']);self.assertTrue(result['replan_required'])
            self.assertFalse(result['transport_endpoint_verified']);self.assertTrue(result['owned_troop_census_conserved'])
            self.assertEqual(result['exchange_panel_closed'],case=='exchange')
            self.assertIn('no boarding this turn',result['reason'])
            if case=='exchange':self.assertTrue(any(r[0]=='close_exchange_panel' for r in requests))
            self.assertEqual([r[0] for r in requests].count('embark_army'),1)

    async def test_an_unobserved_endpoint_never_replays_the_invoked_order(self):
        ship,army,actors,action=self.fixtures()
        async def rpc(context,kind,**arguments):
            if kind=='characters':return {'characters':actors}
            if kind=='armies':return {'armies':[ship,army]}
            if kind=='transport_inventory':return {'fleets':[]}
            return {'ok':True}
        client=SimpleNamespace(failure=None,request=AsyncMock(return_value={'ok':True,'invoked':True}))
        with patch('eb_ai.campaign.transport.asyncio.sleep',new=cooperative_sleep),self.assertRaises(TimeoutError):
            await asyncio.wait_for(execute(SimpleNamespace(client=client,rpc=rpc),{'faction':6},action),.02)
        client.request.assert_awaited_once()

    async def test_stale_roster_never_selects_or_invokes_a_transport_order(self):
        ship,army,actors,action=self.fixtures();action['roster_sha256']='0'*64
        client=SimpleNamespace(failure=None,request=AsyncMock())
        rpc=AsyncMock(side_effect=[{'characters':actors},{'armies':[ship,army]}])
        result=await execute(SimpleNamespace(client=client,rpc=rpc),{'faction':6},action)
        self.assertFalse(result['invoked']);self.assertEqual(rpc.await_count,2);client.request.assert_not_awaited()

    def test_transport_offers_bind_rosters_and_require_the_exact_owned_carrier(self):
        ship,army,actors,_=self.fixtures();army['transport_fleet_identity']=100
        fleet={'identity':10,'character':0,'fleet_identity':100,'cargo_identity':200,'landing_options':[{'x':3,'y':4}]}
        offered=[]
        offer_actions({'fleets':[fleet]},[ship,army],actors,lambda *args,**kwargs:offered.append((args,kwargs)))
        self.assertEqual(offered[0][0][0],'disembark');self.assertEqual(offered[0][0][2]['roster_sha256'],roster(army))
        self.assertEqual(offered[0][0][2]['fleet_character_id'],0)
        army['transport_fleet_identity']=999
        with self.assertRaisesRegex(RuntimeError,'disagree'):offer_actions({'fleets':[fleet]},[ship,army],actors,lambda *args,**kwargs:None)
