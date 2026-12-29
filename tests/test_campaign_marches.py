import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,patch

from eb_ai.campaign.general import CampaignPlan,GarrisonMarch,CharacterMarch,CampaignWirePlan,validate_actions,wire_schema
from eb_ai.campaign.controller import CampaignController,compile_plan_orders,garrison_march_available,land_linked


class MarchPlanTests(unittest.TestCase):
    def test_each_request_grammar_only_allows_its_exact_current_action_ids(self):
        old=wire_schema({'actions':[{'id':'move-old'},{'id':'end_turn'}]})
        new=wire_schema({'actions':[{'id':'move-new'},{'id':'end_turn'}]})
        self.assertEqual(old['$defs']['OfferedOrder']['properties']['action_id']['enum'],['move-old','end_turn'])
        self.assertEqual(new['$defs']['OfferedOrder']['properties']['action_id']['enum'],['move-new','end_turn'])
        for actions in ([],[{'id':'end_turn'},{'id':'end_turn'}]):
            with self.assertRaises(ValueError):wire_schema({'actions':actions})

    def setUp(self):
        self.context={'money':-100,'actions':[{'id':'end_turn'}],
            'garrison_march_catalog':[{'city_id':2,'unit_count':3,'movable_unit_indices':[0,2],
                'targets':[{'x':8,'y':9}]}]}

    def march(self,**changes):
        return GarrisonMarch(**({'city_id':2,'unit_indices':[0,2],'target_x':8,'target_y':9,
                                 'allow_empty_city':False}|changes))

    def plan(self,marches,actions=None):
        return CampaignPlan(intent='Deploy an army while retaining a garrison',note='',
            actions=[] if actions is None else actions,garrison_marches=marches)

    def test_march_only_partial_composition_is_legal_even_in_debt(self):
        validate_actions(self.plan([self.march()]),self.context)

    def test_unoffered_city_target_units_and_duplicate_orders_are_refused(self):
        for changes in ({'city_id':3},{'target_y':10},{'unit_indices':[0,0]},
                        {'unit_indices':[1]},{'unit_indices':[-1]},{'unit_indices':[3]}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                validate_actions(self.plan([self.march(**changes)]),self.context)
        # A repeated garrison march for the same city is dropped with feedback; the first still runs.
        twice=self.plan([self.march(),self.march()]);validate_actions(twice,self.context)
        self.assertEqual(len(twice.garrison_marches),1);self.assertTrue(twice.dropped)

    def test_empty_city_needs_explicit_intent_and_budget_counts_both_order_types(self):
        self.context['garrison_march_catalog'][0]['movable_unit_indices']=[0,1,2]
        with self.assertRaisesRegex(ValueError,'Emptying'):
            validate_actions(self.plan([self.march(unit_indices=[0,1,2])]),self.context)
        validate_actions(self.plan([self.march(unit_indices=[0,1,2],allow_empty_city=True)],['end_turn']),self.context)
        with self.assertRaises(ValueError):validate_actions(self.plan([]),self.context)

    def test_indices_and_coordinates_are_strict_integers(self):
        for changes in ({'unit_indices':[True]},{'unit_indices':[1.5]},{'target_x':8.0},{'allow_empty_city':1}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):self.march(**changes)


class BesiegedGarrisonTests(unittest.TestCase):
    def test_besieged_cities_do_not_offer_or_accept_garrison_group_moves(self):
        self.assertFalse(garrison_march_available({'name':'Taras','under_siege':True,'siege_count':1}))
        self.assertFalse(garrison_march_available({'name':'Taras','under_siege':False,'siege_count':2}))
        self.assertTrue(garrison_march_available({'name':'Taras','under_siege':False,'siege_count':0}))
        self.assertTrue(garrison_march_available({'name':'Taras'}))
        self.assertFalse(garrison_march_available(None))

    def test_land_linked_detects_water_between_same_turn_land_targets(self):
        # 16x8 chart: land strip on row3, open sea elsewhere; origin (2,3) -> goal (10,3) across a water gap at x=6..7.
        w,h=16,8
        cells=bytearray([1]* (w*h))
        for x in range(w):cells[3*w+x]=2
        for x in range(6,8):cells[3*w+x]=1
        self.assertFalse(land_linked(cells,w,h,(2,3),(10,3),radius=12))
        self.assertTrue(land_linked(cells,w,h,(2,3),(5,3),radius=12))
        # all-land direct line is accepted; unexplored (0) counts passable
        self.assertTrue(land_linked(bytearray([2]*(w*h)),w,h,(2,3),(10,3)))
        self.assertTrue(land_linked(bytearray([0]*(w*h)),w,h,(2,3),(10,3)))
        self.assertTrue(land_linked(None,None,None,(2,3),(10,3)))


class CharacterMarchTests(unittest.TestCase):
    def setUp(self):
        self.context={'money':0,'actions':[{'id':'end_turn'}],
            'character_march_bounds':{'width':384,'height':234},
            'character_march_catalog':[{'character_id':7,'x':20,'y':20}]}

    def plan(self,*marches):
        return CampaignPlan(intent='Scout toward a known settlement',note='',actions=[],character_marches=list(marches))

    def test_longer_destination_uses_current_mobile_actor_and_native_pathfinding_bound(self):
        validate_actions(self.plan(CharacterMarch(character_id=7,target_x=52,target_y=21)),self.context)

    def test_missing_actor_duplicate_stationary_offmap_and_overlong_destinations_are_refused(self):
        good=CharacterMarch(character_id=7,target_x=40,target_y=21)
        for march in [CharacterMarch(character_id=8,target_x=40,target_y=21),
                      CharacterMarch(character_id=7,target_x=20,target_y=20),
                      CharacterMarch(character_id=7,target_x=-1,target_y=20),
                      CharacterMarch(character_id=7,target_x=53,target_y=20)]:
            with self.subTest(march=march),self.assertRaises(ValueError):validate_actions(self.plan(march),self.context)
        # A second travel of the same character is dropped with feedback; the first still runs.
        twice=self.plan(good,good);validate_actions(twice,self.context)
        self.assertEqual(len(twice.character_marches),1);self.assertTrue(twice.dropped)
        # A bad garrison march is dropped with feedback while valid actions/marches of the same plan run.
        from eb_ai.campaign.general import validate_actions as validate
        context={'money':1000,'actions':[{'id':'tax','policy':'tax','city_id':0},{'id':'end_turn'}],
                 'garrison_march_catalog':[{'city_id':2,'city':'Test','unit_count':3,'movable_unit_indices':[0,2],
                     'targets':[{'x':8,'y':9}]}]}
        bad=CampaignPlan(intent='i',note='',
            actions=['tax','end_turn'],
            garrison_marches=[GarrisonMarch(city_id=2,unit_indices=[1],target_x=8,target_y=9,allow_empty_city=False),
                              GarrisonMarch(city_id=2,unit_indices=[0,2],target_x=8,target_y=9,allow_empty_city=False)],
            order_sequence=[{'kind':'action','action_id':'tax'},
                            {'kind':'garrison_march','city_id':2,'unit_indices':[1],'target_x':8,'target_y':9,'allow_empty_city':False},
                            {'kind':'garrison_march','city_id':2,'unit_indices':[0,2],'target_x':8,'target_y':9,'allow_empty_city':False},
                            {'kind':'action','action_id':'end_turn'}])
        validate(bad,context)
        self.assertEqual(len(bad.garrison_marches),1);self.assertEqual(bad.garrison_marches[0].unit_indices,[0,2])
        self.assertEqual([o.get('action_id') or o['unit_indices'] for o in bad.order_sequence],['tax',[0,2],'end_turn'])
        self.assertTrue(any('Garrison' not in d and 'movable' in d for d in bad.dropped))
        # An invented action id is dropped with feedback; the rest of the plan still runs.
        invented=CampaignPlan(intent='i',note='',actions=['tax','heir_placeholder','end_turn'],
            order_sequence=[{'kind':'action','action_id':'tax'},{'kind':'action','action_id':'heir_placeholder'},
                            {'kind':'action','action_id':'end_turn'}])
        validate(invented,context)
        self.assertEqual(invented.actions,['tax','end_turn'])
        self.assertEqual([o['action_id'] for o in invented.order_sequence],['tax','end_turn'])
        self.assertTrue(any('heir_placeholder' in d for d in invented.dropped))

    def test_travel_uses_shared_order_budget_and_strict_coordinates(self):
        for value in (True,2.5):
            with self.assertRaises(ValueError):CharacterMarch(character_id=7,target_x=value,target_y=21)
        plan=self.plan(CharacterMarch(character_id=7,target_x=40,target_y=21));plan.actions=['end_turn']*20
        with self.assertRaisesRegex(ValueError,'total orders'):validate_actions(plan,self.context)


class UnifiedOrderTests(unittest.TestCase):
    def test_plain_action_string_is_a_compact_offered_order(self):
        plan=CampaignWirePlan(intent='i',note='n',orders=['tax','end_turn']).resolved()
        self.assertEqual(plan.actions,['tax','end_turn'])
        self.assertEqual(plan.order_sequence,[{'kind':'action','action_id':'tax'},{'kind':'action','action_id':'end_turn'}])
        context={'money':0,'actions':[{'id':'tax'},{'id':'end_turn'}]}
        validate_actions(plan,context)
        duplicate=CampaignWirePlan(intent='i',note='n',orders=['tax','tax','end_turn']).resolved()
        self.assertEqual(duplicate.actions,['tax','end_turn'])

    def test_duplicate_heir_choice_is_dropped_with_feedback(self):
        from eb_ai.campaign.general import CampaignPlan,validate_actions
        offered=[{'id':'heir-a'},{'id':'heir-b'},{'id':'end_turn'}]
        plan=CampaignPlan(intent='i',note='',actions=['heir-a','heir-b','end_turn'])
        validate_actions(plan,{'money':0,'actions':offered})
        self.assertEqual(plan.actions,['heir-a','end_turn'])
        self.assertTrue(any('extra heir choice' in d for d in plan.dropped))

    def test_schema_bound_counts_actions_and_marches_together(self):
        action={'kind':'action','action_id':'end_turn'}
        march={'kind':'character_march','character_id':7,'target_x':30,'target_y':20}
        orders=[f'a{i}' for i in range(24)]+['end_turn']
        plan=CampaignWirePlan(intent='',note='',orders=orders).resolved()
        self.assertEqual(len(plan.actions),20);self.assertEqual(plan.actions[-1],'end_turn')
        self.assertTrue(plan.dropped)
        with self.assertRaises(ValueError):CampaignWirePlan(intent='',note='',orders=[])

    def test_execution_preserves_cross_kind_order_and_end_turn_is_globally_last(self):
        plan=CampaignWirePlan(intent='',note='',orders=[{'kind':'action','action_id':'tax'},
            {'kind':'character_march','character_id':7,'target_x':30,'target_y':20},
            {'kind':'action','action_id':'end_turn'}]).resolved()
        context={'money':0,'actions':[{'id':'tax'},{'id':'end_turn'}],
            'character_march_bounds':{'width':384,'height':234},
            'character_march_catalog':[{'character_id':7,'x':20,'y':20}]}
        validate_actions(plan,context)
        actions={'tax':{'kind':'tax','city_identity':123},'end_turn':{'kind':'end_turn'},'march-character-7':{'kind':'move','identity':101,'from_x':20,'from_y':20}}
        compiled=compile_plan_orders(plan,actions,set())
        self.assertEqual([a['kind'] for _,a in compiled],['tax','move','end_turn'])
        with self.assertRaisesRegex(ValueError,'unchanged'):compile_plan_orders(plan,actions,{compiled[1][0]})
        with self.assertRaises(ValueError) as repeated:compile_plan_orders(plan,actions,{compiled[1][0]})
        self.assertEqual(repeated.exception.key,compiled[1][0])
        self.assertIn('"character_id":7',str(repeated.exception));self.assertIn('Omit it',str(repeated.exception))
        # With a list to collect them, a repeat is skipped and the rest of the plan still compiles.
        skipped=[];rest=compile_plan_orders(plan,actions,{compiled[1][0]},skipped)
        self.assertEqual([a['kind'] for _,a in rest],['tax','end_turn']);self.assertEqual(skipped[0].key,compiled[1][0])
        plan.order_sequence=[plan.order_sequence[-1],*plan.order_sequence[:-1]]
        with self.assertRaisesRegex(ValueError,'across all orders'):validate_actions(plan,context)


class MarchExecutionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory();self.addCleanup(self.directory.cleanup)
        self.client=SimpleNamespace(record={},request=AsyncMock())
        self.controller=CampaignController(self.client,Path(self.directory.name)/'controller',turn_seconds=60)
        self.city={'id':2,'identity':100}
        self.army={'identity':200,'garrison_city_identity':100,'units':[
            {'identity':10,'campaign_soldiers':120},{'identity':11,'campaign_soldiers':120}]}
        self.action={'kind':'garrison_move','city_identity':100,'army_identity':200,
            'unit_identities':[10,11],'roster_sha256':'a'*64,'unit_mask':1,'x':8,'y':9,'allow_empty_city':False}
        self.controller.await_interactive_map=AsyncMock()

    async def test_a_clean_no_op_is_returned_not_raised(self):
        self.controller.rpc=AsyncMock(side_effect=[{'cities':[self.city]},{'armies':[self.army]},{}])
        polls=[]
        async def request(context,action,**kw):
            polls.append(action)
            return {'open_garrison':{'ok':True,'invoked':True},'garrison_selection':{'ok':True},'move_garrison':{'ok':True,'invoked':True},
                    'armies':{'ok':True,'armies':[self.army]},'characters':{'ok':True,'characters':[]},
                    'encounter':{'ok':True,'map_ready':True,'movement_queue_count':0,'choices':[]}}[action]
        self.client.request.side_effect=request
        with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
            result=await self.controller.execute({},self.action)
        self.assertFalse(result['ok']);self.assertEqual(result['movement_status'],'no-effect')
        # An idle map with the garrison unchanged ends the wait after GARRISON_IDLE_READS polls, not after 60 s.
        from eb_ai.campaign.controller import GARRISON_IDLE_READS
        self.assertEqual(polls.count('encounter'),GARRISON_IDLE_READS)

    async def test_the_native_group_move_needs_no_selection_or_card_view(self):
        self.client.native_garrison_move_supported=True
        moved={'identity':300,'units':[{'identity':10,'campaign_soldiers':120}]}
        kept={**self.army,'units':[{'identity':11,'campaign_soldiers':120}]}
        self.controller.rpc=AsyncMock(side_effect=[{'cities':[self.city]},{'armies':[self.army]}])
        sent=[]
        async def request(context,action,**kw):
            sent.append(action)
            if action=='move_garrison_native':return {'ok':True,'invoked':True}
            if action=='armies':return {'ok':True,'armies':[kept,moved]}
            if action=='characters':return {'ok':True,'characters':[{'army_identity':300,'x':8,'y':9}]}
            if action=='encounter':return {'ok':True,'map_ready':True,'movement_queue_count':0,'choices':[],'pending':False,'battle_count':0}
            raise AssertionError(action)
        self.client.request.side_effect=request
        with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
            result=await self.controller.execute({},self.action)
        self.assertTrue(result['ok']);self.assertEqual(result['destination'],{'x':8,'y':9})
        self.assertEqual(sent[0],'move_garrison_native')
        self.assertFalse({'select_city','open_garrison','garrison_selection','move_garrison'}&set(sent))

    async def test_a_garrison_sortie_prebattle_scroll_is_settled_before_success(self):
        self.client.native_garrison_move_supported=True;self.client.batch_options_supported=True
        moved={'identity':300,'units':[{'identity':10,'campaign_soldiers':120}]}
        kept={**self.army,'units':[{'identity':11,'campaign_soldiers':120}]}
        self.controller.rpc=AsyncMock(side_effect=[{'cities':[self.city]},{'armies':[self.army]}])
        self.controller.settle_encounter=AsyncMock(return_value=[{'choice':'prebattle_auto_resolve_button'}])
        polls=[0]
        async def request(context,action,**kw):
            if action=='move_garrison_native':return {'ok':True,'invoked':True}
            if action=='armies':return {'ok':True,'armies':[kept,moved]}
            if action=='characters':return {'ok':True,'characters':[{'army_identity':300,'x':8,'y':9}]}
            if action=='encounter':
                polls[0]+=1
                if polls[0]==1:return {'ok':True,'pending':True,'map_ready':False,'battle_count':1,'choices':['prebattle_auto_resolve_button','prebattle_fight_button']}
                return {'ok':True,'map_ready':True,'movement_queue_count':0,'choices':[],'pending':False,'battle_count':0}
            raise AssertionError(action)
        self.client.request.side_effect=request
        with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
            result=await self.controller.execute({},self.action)
        self.assertTrue(result['ok'])
        self.assertEqual(result['encounters'],[{'choice':'prebattle_auto_resolve_button'}])
        self.controller.settle_encounter.assert_awaited_once()

    async def test_river_target_is_refused_before_any_request(self):
        self.controller.rivers={(8,9)};self.controller.rpc=AsyncMock()
        result=await self.controller.execute({},self.action)
        self.assertFalse(result['invoked']);self.assertIn('river',result['reason'])
        self.controller.rpc.assert_not_awaited();self.client.request.assert_not_awaited()

    async def test_changed_roster_is_refused_before_any_view_or_movement_mutation(self):
        self.controller.rpc=AsyncMock(side_effect=[{'cities':[self.city]},
            {'armies':[dict(self.army,units=[{'identity':12,'campaign_soldiers':120}])]}])
        result=await self.controller.execute({},self.action)
        self.assertFalse(result['invoked']);self.client.request.assert_not_awaited()

    async def test_uncertain_native_effect_is_not_replayed(self):
        self.controller.rpc=AsyncMock(side_effect=[{'cities':[self.city]},{'armies':[self.army]},{}])
        self.client.request.side_effect=[{'ok':True,'invoked':True},{'ok':True},
            {'ok':False,'invoked':True}]
        with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()),self.assertRaisesRegex(RuntimeError,'reconciliation'):
            await self.controller.execute({},self.action)
        self.assertEqual(sum(c.args[1]=='move_garrison' for c in self.client.request.await_args_list),1)

    async def test_unavailable_view_returns_a_clean_refusal_without_moving_troops(self):
        self.controller.rpc=AsyncMock(side_effect=[{'cities':[self.city]},{'armies':[self.army]},{}])
        self.client.request.side_effect=[{'ok':True,'invoked':True},{'ok':False,'invoked':False}]
        with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()),patch('eb_ai.campaign.controller.time.monotonic',side_effect=[0,6]):
            result=await self.controller.execute({},self.action)
        self.assertFalse(result['invoked'])
        self.assertFalse(any(c.args[1]=='move_garrison' for c in self.client.request.await_args_list))

    async def test_exact_group_arrival_and_full_census_are_required(self):
        moved={'identity':201,'units':[{'identity':10,'campaign_soldiers':120}]}
        retained={'identity':200,'garrison_city_identity':100,'units':[{'identity':11,'campaign_soldiers':120}]}
        self.controller.rpc=AsyncMock(side_effect=[{'cities':[self.city]},{'armies':[self.army]},{}])
        # The first army read races the departing army and is refused; it is retried.
        self.client.request.side_effect=[{'ok':True,'invoked':True},{'ok':True},{'ok':True,'invoked':True},
            {'ok':False,'invoked':False,'reason':'complete owned army/garrison layout could not be read exactly'},
            {'ok':True,'armies':[moved,retained]},{'ok':True,'characters':[{'army_identity':201,'x':8,'y':9}]},
            {'ok':True,'map_ready':True,'movement_queue_count':0,'choices':[],'pending':False,'battle_count':0}]
        with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
            result=await self.controller.execute({},self.action)
        self.assertTrue(result['troop_census_conserved']);self.assertEqual(result['confirmed_units'],1)
        request=next(c for c in self.client.request.await_args_list if c.args[1]=='move_garrison')
        self.assertEqual(request.kwargs['unit_mask'],1);self.assertEqual(request.kwargs['roster_sha256'],'a'*64)


if __name__=='__main__':unittest.main()
