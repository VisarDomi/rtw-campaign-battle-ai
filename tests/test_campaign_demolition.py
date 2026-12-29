from copy import deepcopy
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from eb_ai.campaign.demolition import execute,offer_actions


class DemolitionAdmissionTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self, *, changed_quote=False, wrong_refund=False):
        quote = {'id':0,'identity':100,'type':'Barracks_G','level':0,'health_raw':100,
                 'native_can_demolish':True,'native_refund':500,'native_ref_sha256':'a'*64}
        city = {'id':0,'identity':50,'name':'Buridava','buildings':[
            {'type':'Barracks_G','level':0,'health_raw':100},
            {'type':'core','level':1,'health_raw':100}]}
        packet = {'city_identity':50,'execution_admitted':True,'options':[deepcopy(quote)]}
        if changed_quote:packet['options'][0]['native_refund'] += 1
        after = deepcopy(city);after['buildings'].pop(0)
        snapshots = iter([{'cities':[city],'money':2000},
                          {'cities':[after],'money':2499 if wrong_refund else 2500}])
        async def rpc(context, kind, **arguments):
            if kind == 'cities':return next(snapshots)
            if kind == 'demolition_options':return packet
            if kind == 'armies':return {'armies':[{'units':[{'identity':123,'campaign_soldiers':40}]}]}
            if kind == 'select_city':return {'ok':True}
            raise AssertionError(kind)
        request = AsyncMock(return_value={'ok':True,'invoked':True})
        controller = SimpleNamespace(rpc=rpc, client=SimpleNamespace(request=request),
                                     await_interactive_map=AsyncMock())
        action = {'city_identity':50,'quote':quote}
        return controller, action, city, packet

    async def test_changed_refund_is_refused_before_native_command(self):
        controller, action, _, __ = self.fixture(changed_quote=True)
        result = await execute(controller, {}, action)
        self.assertFalse(result['invoked'])
        controller.client.request.assert_not_awaited()

    async def test_exact_removal_refund_and_troops_are_required(self):
        controller, action, _, __ = self.fixture()
        result = await execute(controller, {}, action)
        self.assertTrue(result['demolition_completed'])
        self.assertEqual(result['native_refund_verified'],500)
        controller.client.request.assert_awaited_once()

    async def test_removing_a_prerequisite_accounts_for_cancelled_queue_refunds(self):
        controller, action, city, _ = self.fixture()
        city['queues']={'recruitment':[{'unit':'eastern missile','kind':0,'original_quote_cost':569,'soldiers':120,'quoted_total_turns':1}]}
        # Rebuild the snapshot iterator with the queue present and the exact cancelled refund paid after.
        after=deepcopy(city);after['buildings'].pop(0);after['queues']={'recruitment':[]}
        snapshots=iter([{'cities':[city],'money':546},{'cities':[after],'money':1615}])
        async def rpc(context,kind,**arguments):
            if kind=='cities':return next(snapshots)
            if kind=='demolition_options':return {'city_identity':50,'execution_admitted':True,'options':[deepcopy(action['quote'])]}
            if kind=='armies':return {'armies':[{'units':[{'identity':123,'campaign_soldiers':40}]}]}
            if kind=='select_city':return {'ok':True}
            raise AssertionError(kind)
        controller.rpc=rpc
        result=await execute(controller, {}, action)
        self.assertTrue(result['demolition_completed'])
        self.assertEqual(result['native_refund_verified'],500)
        self.assertEqual(result['cancelled_queue_refund'],569)
        self.assertEqual(result['cancelled_queues'][0]['item']['unit'],'eastern missile')

    async def test_demolished_buildings_own_queued_upgrade_is_discarded_without_refund(self):
        controller, action, city, _ = self.fixture()
        city['queues']={'construction':[{'type':'Barracks_G','operation_raw':0,'target_level':1,
                                          'original_quote_cost':540,'quoted_total_turns':4}]}
        after=deepcopy(city);after['buildings'].pop(0);after['queues']={'construction':[]}
        snapshots=iter([{'cities':[city],'money':2000},{'cities':[after],'money':2500}])
        async def rpc(context,kind,**arguments):
            if kind=='cities':return next(snapshots)
            if kind=='demolition_options':return {'city_identity':50,'execution_admitted':True,'options':[deepcopy(action['quote'])]}
            if kind=='armies':return {'armies':[{'units':[{'identity':123,'campaign_soldiers':40}]}]}
            if kind=='select_city':return {'ok':True}
            raise AssertionError(kind)
        controller.rpc=rpc
        result=await execute(controller, {}, action)
        self.assertTrue(result['demolition_completed'])
        self.assertEqual(result['cancelled_queue_refund'],0)
        entry=result['cancelled_queues'][0]
        self.assertEqual((entry['queue'],entry['quoted_cost'],entry['refund']),('construction',540,0))
        self.assertIn('without a cash refund',entry['note'])

    async def test_invalidated_prerequisite_construction_queue_entry_is_discarded_without_refund(self):
        controller, action, city, _ = self.fixture()
        city['queues']={'construction':[{'type':'smith','operation_raw':1,'target_level':0,
                                          'original_quote_cost':4800,'quoted_total_turns':6}]}
        after=deepcopy(city);after['buildings'].pop(0);after['queues']={'construction':[]}
        snapshots=iter([{'cities':[city],'money':2000},{'cities':[after],'money':2500}])
        async def rpc(context,kind,**arguments):
            if kind=='cities':return next(snapshots)
            if kind=='demolition_options':return {'city_identity':50,'execution_admitted':True,'options':[deepcopy(action['quote'])]}
            if kind=='armies':return {'armies':[{'units':[{'identity':123,'campaign_soldiers':40}]}]}
            if kind=='select_city':return {'ok':True}
            raise AssertionError(kind)
        controller.rpc=rpc
        result=await execute(controller, {}, action)
        self.assertTrue(result['demolition_completed'])
        self.assertEqual(result['cancelled_queue_refund'],0)
        entry=result['cancelled_queues'][0]
        self.assertEqual((entry['queue'],entry['item']['type'],entry['quoted_cost'],entry['refund']),('construction','smith',4800,0))
        self.assertIn('0x5d74fc',entry['note'])

    async def test_unexpected_queue_change_is_not_hidden(self):
        controller, action, city, _ = self.fixture()
        city['queues']={'recruitment':[{'unit':'eastern missile','kind':0,'original_quote_cost':569,'soldiers':120,'quoted_total_turns':1}]}
        after=deepcopy(city);after['buildings'].pop(0);after['queues']={'recruitment':[]}
        snapshots=iter([{'cities':[city],'money':546},{'cities':[after],'money':1046}])  # only demolition refund, missing queue refund
        async def rpc(context,kind,**arguments):
            if kind=='cities':return next(snapshots)
            if kind=='demolition_options':return {'city_identity':50,'execution_admitted':True,'options':[deepcopy(action['quote'])]}
            if kind=='armies':return {'armies':[{'units':[{'identity':123,'campaign_soldiers':40}]}]}
            if kind=='select_city':return {'ok':True}
            raise AssertionError(kind)
        controller.rpc=rpc
        with self.assertRaisesRegex(RuntimeError,'exact native refund'):
            await execute(controller, {}, action)

    async def test_wrong_observed_refund_is_not_replayed(self):
        controller, action, _, __ = self.fixture(wrong_refund=True)
        with self.assertRaisesRegex(RuntimeError, 'exact native refund'):
            await execute(controller, {}, action)
        controller.client.request.assert_awaited_once()

    def test_unqualified_upper_tiers_are_not_offered(self):
        _, __, city, packet = self.fixture()
        packet['options'][0]['level'] = 1
        offered = []
        offer_actions(city,packet,lambda *args,**kwargs:offered.append(args))
        self.assertEqual(offered,[])


class DisbandRebaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_unit_moved_by_an_earlier_order_is_disbanded_from_its_current_army(self):
        from eb_ai.campaign.controller import CampaignController
        before=[{'identity':1,'units':[{'identity':12,'type':'cavalry','campaign_soldiers':40}]},
                {'identity':2,'units':[{'identity':10,'type':'spearmen','campaign_soldiers':120},
                                       {'identity':11,'type':'archers','campaign_soldiers':80}]}]
        after=[{'identity':2,'units':[{'identity':11,'type':'archers','campaign_soldiers':80}]},
               {'identity':1,'units':[{'identity':12,'type':'cavalry','campaign_soldiers':40}]}]
        calls=[];seen=0
        async def rpc(context,kind,**kw):
            nonlocal seen
            calls.append((kind,kw))
            if kind=='armies':
                seen+=1
                return {'armies':before if seen==1 else after}
            if kind=='disband_options':
                if kw['army_identity']==1:return {'roster_sha256':'old-roster','options':[]}
                return {'roster_sha256':'new-roster','options':[{'identity':10,'enabled':True}]}
            if kind=='characters':return {'characters':[]}
            raise AssertionError(kind)
        async def request(context,action,**kw):
            calls.append((action,kw));return {'ok':True,'invoked':True}
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(SimpleNamespace(record={},request=request,native_disband_supported=True),Path(d),turn_seconds=60)
            controller.rpc=rpc
            action={'army_identity':1,'unit_identity':10,'unit_type':'spearmen'}
            result=await controller.execute_disband({'faction':1,'turn':2,'serial':3},action)
        self.assertTrue(result['ok']);self.assertEqual(result['removed_unit'],'spearmen');self.assertEqual(result['rebased_army_identity'],2)
        call=next(c for c in calls if c[0]=='disband_unit_native')
        self.assertEqual((call[1]['army_identity'],call[1]['identity'],call[1]['roster_sha256']),(2,10,'new-roster'))

    async def test_a_unit_gone_from_all_armies_is_refused_without_native_call(self):
        from eb_ai.campaign.controller import CampaignController
        async def rpc(context,kind,**kw):
            if kind=='armies':return {'armies':[{'identity':1,'units':[]}]}
            if kind=='disband_options':return {'roster_sha256':'r','options':[]}
            raise AssertionError(kind)
        request=AsyncMock()
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(SimpleNamespace(record={},request=request,native_disband_supported=True),Path(d),turn_seconds=60)
            controller.rpc=rpc
            result=await controller.execute_disband({'faction':1,'turn':2,'serial':3},{'army_identity':1,'unit_identity':10,'unit_type':'spearmen'})
        self.assertFalse(result['ok']);self.assertFalse(result['invoked']);request.assert_not_awaited()

class DemolitionPlanRuleTests(unittest.TestCase):
    def test_one_demolition_per_settlement_per_plan(self):
        from eb_ai.campaign.general import CampaignPlan,validate_actions
        from eb_ai.campaign.controller import compile_plan_orders
        offered=[{'id':'demolish-a','city':'Maryab','cost':0},{'id':'demolish-b','city':'Maryab','cost':0},
                 {'id':'demolish-c','city':'Sana','cost':0},{'id':'end_turn','cost':0}]
        state={'actions':offered,'money':0}
        actions={'demolish-a':{'kind':'demolish','city_identity':1},'demolish-b':{'kind':'demolish','city_identity':1},
                 'demolish-c':{'kind':'demolish','city_identity':2},'end_turn':{'kind':'end_turn'}}
        same=CampaignPlan(intent='',note='',actions=['demolish-a','demolish-b','end_turn'])
        validate_actions(same,state)
        self.assertEqual(same.actions,['demolish-a','end_turn'])
        self.assertTrue(any('one demolition per settlement' in d for d in same.dropped))
        raw=CampaignPlan(intent='',note='',actions=['demolish-a','demolish-b','end_turn'])
        with self.assertRaisesRegex(ValueError,'one demolition per settlement'):compile_plan_orders(raw,actions,set())
        self.assertEqual([k for k,_ in compile_plan_orders(same,actions,set())],['demolish-a','end_turn'])
        different=CampaignPlan(intent='',note='',actions=['demolish-a','demolish-c','end_turn'])
        validate_actions(different,state)
        self.assertEqual([k for k,_ in compile_plan_orders(different,actions,set())],['demolish-a','demolish-c','end_turn'])
