import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from eb_ai.campaign.client import READ_ACTIONS
from eb_ai.campaign.controller import CampaignController
from eb_ai.campaign.general import CampaignPlan, validate_actions
from eb_ai.campaign import bribery as campaign_bribery


class ReadActionsAndBatchingTests(unittest.IsolatedAsyncioTestCase):
    def test_read_only_diplomacy_and_bribe_actions_skip_mutation_receipts(self):
        for action in ('human_diplomacy_requests', 'bribe_agent_quote', 'diplomacy_model_status',
                       'diplomacy_state', 'diplomacy_policy_status', 'close_diplomacy', 'close_exchange_panel'):
            self.assertIn(action, READ_ACTIONS)

    async def test_bribe_quotes_run_concurrently(self):
        in_flight = 0
        max_in_flight = 0

        async def req(context, action, **kw):
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            return {'ok': True, 'eligible': True, 'affordable': True, 'cost': 500}

        controller = SimpleNamespace(client=SimpleNamespace(request=req))
        chars = [{'id': 1, 'identity': 10, 'named_record_identity': 100, 'kind': 2, 'movement': 80, 'x': 5, 'y': 5, 'name': 'Envoy'}]
        targets = [
            {'kind': 'agent', 'agent_kind': 0, 'x': 6, 'y': 5, 'faction': 3, 'id': 1, 'identity': 20},
            {'kind': 'agent', 'agent_kind': 1, 'x': 5, 'y': 6, 'faction': 3, 'id': 2, 'identity': 21},
        ]
        offered = []
        await campaign_bribery.offer_actions(controller, {'faction': 0, 'turn': 1, 'serial': 1}, chars, targets, lambda *a, **kw: offered.append((a, kw)))
        self.assertEqual(len(offered), 2)
        self.assertEqual(max_in_flight, 2)

    async def test_ancillary_transfers_are_batchable_without_reading_cities(self):
        controller = object.__new__(CampaignController)
        controller.client = SimpleNamespace(native_city_options_supported=True, native_tax_supported=True)
        controller.static_cities = AsyncMock(side_effect=AssertionError('cities should not be read for pure ancillary batch'))
        controller.static_characters = AsyncMock(return_value=[{'id': 1, 'identity': 10}, {'id': 2, 'identity': 20}])
        executed = []

        async def fake_execute(context, action):
            executed.append(action['ancillary'])
            return {'ok': True, 'invoked': True}

        controller.execute = fake_execute
        a1 = {'kind': 'ancillary', 'from': 1, 'from_identity': 10, 'to': 2, 'to_identity': 20, 'ancillary': 'mentor'}
        a2 = {'kind': 'ancillary', 'from': 1, 'from_identity': 10, 'to': 2, 'to_identity': 20, 'ancillary': 'scout'}
        self.assertTrue(controller.batchable(a1))
        tasks = await controller.start_static_batch({'faction': 0, 'turn': 1, 'serial': 1}, [('an1', a1), ('an2', a2)])
        self.assertEqual(set(tasks), {'an1', 'an2'})
        await asyncio.gather(*tasks.values())
        self.assertEqual(executed, ['mentor', 'scout'])
        controller.static_characters.assert_awaited_once()

    async def test_ancillary_transfer_resolves_shifted_indices_by_identity(self):
        controller = object.__new__(CampaignController)
        controller._static_cities = None
        controller._static_characters = None
        sent = []

        async def fake_request(context, action, **kw):
            sent.append((action, kw))
            return {'ok': True, 'invoked': True}

        controller.client = SimpleNamespace(request=fake_request)
        controller.char_read = AsyncMock(return_value={
            'characters': [{'id': 2, 'identity': 100}, {'id': 16, 'identity': 200}],
        })
        ctx = {'faction': 5, 'turn': 12, 'serial': 7}
        # Stale pre-join indices (from=3, to=17) must be mapped to current (from=2, to=16) via identity.
        res1 = await controller._execute(ctx, {'kind': 'ancillary', 'from': 3, 'from_identity': 100, 'to': 17, 'to_identity': 200, 'ancillary': 'merchant'})
        res2 = await controller._execute(ctx, {'kind': 'ancillary', 'from': 3, 'from_identity': 100, 'to': 17, 'to_identity': 200, 'ancillary': 'tutor'})
        self.assertTrue(res1['ok'] and res2['ok'])
        # Second transfer reuses cached static_characters (only one char_read).
        controller.char_read.assert_awaited_once()
        self.assertEqual([(kw['from'], kw['to'], kw['ancillary']) for _, kw in sent], [(2, 16, 'merchant'), (2, 16, 'tutor')])
        # Missing character returns clean replan without bridge RPC.
        res3 = await controller._execute(ctx, {'kind': 'ancillary', 'from': 3, 'from_identity': 999, 'to': 17, 'to_identity': 200, 'ancillary': 'tutor'})
        self.assertFalse(res3['ok'])
        self.assertIn('identity changed', res3['reason'])
        self.assertEqual(len(sent), 2)


class DiplomacyOfferAndForceRatioTests(unittest.IsolatedAsyncioTestCase):
    def test_validate_actions_drops_duplicate_diplomacy_to_same_faction(self):
        ctx = {
            'money': 5000,
            'actions': [
                {'id': 'diplomacy-1111111111111111', 'description': 'Open talks 1', 'cost': 0, 'target_faction': 4},
                {'id': 'diplomacy-2222222222222222', 'description': 'Open talks 2', 'cost': 0, 'target_faction': 4},
                {'id': 'end_turn', 'description': 'End turn', 'cost': 0},
            ],
        }
        plan = CampaignPlan(intent='talks', note='check', actions=['diplomacy-1111111111111111', 'diplomacy-2222222222222222', 'end_turn'])
        validate_actions(plan, ctx)
        self.assertEqual(plan.actions, ['diplomacy-1111111111111111', 'end_turn'])
        self.assertTrue(any('at most one talk per faction' in d for d in plan.dropped))

    async def test_catalog_deduplicates_diplomacy_enriches_context_and_adds_force_ratio(self):
        controller = object.__new__(CampaignController)
        controller.client = SimpleNamespace(
            model_diplomacy_supported=True, campaign_state={'human_faction': 0},
            disband_supported=False, siege_equipment_supported=False, infrastructure_supported=False,
            army_transport_supported=False, bribery_supported=False, spy_supported=False,
            join_supported=False, naval_movement_supported=False, garrison_supported=False,
            demolition_supported=False, heir_supported=False, vision_supported=False,
            batch_options_supported=False, diplomacy_supported=True, leader_traits_supported=False,
            assassination_supported=False, sabotage_supported=False,
        )
        controller.factions = {1: {'name': 'greek_cities'}, 4: {'name': 'macedon'}}
        controller.labels = {'GREEK_CITIES': 'Koinon Hellenon', 'MACEDON': 'Makedonia'}
        controller.objectives = {'greek_cities': {'destroy_or_outlast': ['macedon'], 'required_settlements': [], 'trait': 'GreekCitiesVictoryConditions'}}
        controller.private_diplomatic_history = [{'id': 't1', 'owner': 1, 'proposer': 1, 'target_faction': 4, 'turn': 10, 'outcome': 'walk_away'}]
        controller.diplomatic_records = []
        controller.army_leaders = {}
        controller.last_characters = []
        controller.unit_definitions = {}
        controller.ancillary_reference = None
        controller.building_reference = None
        controller.building_definitions = {}
        controller.building_effects = {}
        controller.identities = {}
        controller.demolition_quotes = {}
        controller.taxed = {}
        controller.rivers = frozenset()
        controller.native_money = None
        controller.catalog_timings = []
        controller.faction_unit_refs = {}
        controller.faction_building_refs = {}
        controller.descriptions = {}
        controller.turn_start_movement = {}

        cities = {'money': 5000, 'cities': []}
        armies = {'armies': [{'id': 1, 'identity': 501, 'commander_identity': 101, 'units': [
            {'identity': 1, 'type': 'hoplite', 'campaign_soldiers': 160, 'movement_points': 80},
            {'identity': 2, 'type': 'hoplite', 'campaign_soldiers': 160, 'movement_points': 80},
        ]}]}
        characters = {'characters': [
            {'id': 0, 'identity': 101, 'named_record_identity': 201, 'kind': 5, 'name': 'Gen A', 'x': 10, 'y': 10, 'movement': 80, 'leading_units': 2, 'army_identity': 501, 'move_candidates': []},
            {'id': 1, 'identity': 102, 'named_record_identity': 202, 'kind': 2, 'name': 'Dip Far', 'x': 17, 'y': 10, 'movement': 80, 'leading_units': 0, 'move_candidates': []},
            {'id': 2, 'identity': 103, 'named_record_identity': 203, 'kind': 2, 'name': 'Dip Near', 'x': 12, 'y': 10, 'movement': 80, 'leading_units': 0, 'move_candidates': []},
        ]}
        targets = {'observation': 'own', 'targets': [
            {'kind': 'city', 'id': 1, 'identity': 901, 'name': 'Korinthos', 'faction': 4, 'x': 11, 'y': 10, 'units': 1,
             'walls': 'none', 'military_intel': {'unit_slots': 1, 'known_units': [{'type': 'militia', 'soldiers': 100}]}},
        ]}
        diplomacy = {'relations': [{'faction': 4, 'state': 'neutral', 'trade_rights': True}]}
        first = (cities, armies, characters, targets, None, None, diplomacy, None, None, None, None, None, None, {})
        state, _ = await controller.catalog({'faction': 1, 'turn': 12, 'serial': 1, 'name': 'greek_cities'}, [], '', set(), first=first)

        diplo_offers = [a for a in state['actions'] if a['id'].startswith('diplomacy-')]
        self.assertEqual(len(diplo_offers), 1)
        desc = diplo_offers[0]['description']
        self.assertIn('Dip Near', desc)
        self.assertIn('Makedonia', desc)
        self.assertIn('trade active', desc)
        self.assertIn('victory target: destroy/outlast', desc)
        self.assertIn('last talk T10 walk_away', desc)

        attack_offers = [a for a in state['actions'] if a['id'].startswith('attack-')]
        self.assertEqual(len(attack_offers), 1)
        self.assertEqual(attack_offers[0]['own_units'], 2)
        self.assertEqual(attack_offers[0]['own_men'], 320)
        self.assertEqual(attack_offers[0]['target_men'], 100)
        self.assertAlmostEqual(attack_offers[0]['force_ratio'], 3.2)


class CityPoliciesAndJoinPlanTests(unittest.IsolatedAsyncioTestCase):
    def test_city_policies_auto_repair_upgrade_core_and_auto_heir_no_pingpong(self):
        from eb_ai.campaign.city_policies import CityPolicies, policy_orders
        state = {
            'cities': [
                {'id': 1, 'name': 'A', 'queues': {'construction': []}, 'economy': {'public_order_percent': 100}, 'tax': {'current_level': 1}},
                {'id': 2, 'name': 'B', 'queues': {'construction': []}, 'economy': {'public_order_percent': 100}, 'tax': {'current_level': 1}},
            ],
            'characters': [
                {'id': 1, 'name': 'OldHeir', 'role': 'named_general', 'faction_heir': True, 'rating': {'vigorous': 'average', 'sharp': 'inferior', 'charismatic': 'average'}, 'age_estimate': 40},
                {'id': 2, 'name': 'BestGen', 'role': 'named_general', 'faction_heir': False, 'rating': {'vigorous': 'superior', 'sharp': 'superior', 'charismatic': 'average'}, 'age_estimate': 25},
                {'id': 3, 'name': 'TiedGen', 'role': 'named_general', 'faction_heir': False, 'rating': {'vigorous': 'superior', 'sharp': 'superior', 'charismatic': 'average'}, 'age_estimate': 22},
            ],
        }
        offered = {
            'repair-1': {'kind': 'repair', 'city_name': 'A', 'quote': {'type': 'barracks', 'cost': 300}},
            'build-core-B': {'kind': 'build', 'city_name': 'B', 'quote': {'type': 'core_building', 'cost': 1200}},
            'build-mkt-B': {'kind': 'build', 'city_name': 'B', 'quote': {'type': 'market', 'cost': 800}},
            'heir-2': {'kind': 'heir', 'name': 'BestGen'},
            'heir-3': {'kind': 'heir', 'name': 'TiedGen'},
        }
        policy = CityPolicies(build_priorities=['market'], build_budget_per_turn=2000, keep_reserve=500,
                              auto_repair=True, auto_upgrade_core=True, auto_heir=True)
        out = [k for k, _ in policy_orders(policy, state, offered, set(), 5000)]
        self.assertEqual(out, ['repair-1', 'build-core-B', 'heir-3'])
        # Once TiedGen is heir, BestGen does NOT beat on first 3 grades -> no ping-pong
        state['characters'][0]['faction_heir'] = False
        state['characters'][2]['faction_heir'] = True
        out2 = [k for k, _ in policy_orders(policy, state, offered, {'A', 'B'}, 5000)]
        self.assertEqual(out2, [])

    def test_join_plan_errors_drops_over_capacity_reciprocal_and_garrisoned_joins(self):
        from eb_ai.campaign.controller import join_plan_errors
        state = {
            'armies': [
                {'commander': {'name': 'A'}, 'units': [{}] * 9},
                {'commander': {'name': 'B'}, 'units': [{}] * 8},
                {'commander': {'name': 'C'}, 'units': [{}] * 6},
                {'commander': {'name': 'D'}, 'units': [{}] * 4},
            ],
        }
        orders = [
            ('j1', {'kind': 'join', 'identity': 1, 'name': 'A', 'target_identity': 2, 'target_name': 'B'}),
            ('j_recip', {'kind': 'join', 'identity': 2, 'name': 'B', 'target_identity': 1, 'target_name': 'A'}),
            ('j_over', {'kind': 'join', 'identity': 3, 'name': 'C', 'target_identity': 2, 'target_name': 'B'}),
            ('g1', {'kind': 'garrison', 'identity': 4, 'name': 'D'}),
            ('j_garr', {'kind': 'join', 'identity': 4, 'name': 'D', 'target_identity': 3, 'target_name': 'C'}),
        ]
        errs = join_plan_errors(state, orders)
        self.assertNotIn('j1', errs)
        self.assertIn('j_recip', errs); self.assertIn('already merged', errs['j_recip'])
        self.assertIn('j_over', errs); self.assertIn('20-unit', errs['j_over'])
        self.assertIn('j_garr', errs); self.assertIn('entered a settlement', errs['j_garr'])

    def test_join_plan_errors_drops_later_garrison_or_move_for_merged_away_army(self):
        from eb_ai.campaign.controller import join_plan_errors
        state = {'armies': [
            {'commander': {'name': 'Captain A'}, 'units': [{}] * 3},
            {'commander': {'name': 'General B'}, 'units': [{}] * 5},
        ]}
        orders = [
            ('j1', {'kind': 'join', 'identity': 1, 'name': 'Captain A', 'target_identity': 2, 'target_name': 'General B'}),
            ('g_stale', {'kind': 'garrison', 'identity': 1, 'name': 'Captain A'}),
            ('m_stale', {'kind': 'move', 'identity': 1, 'name': 'Captain A'}),
            ('g_ok', {'kind': 'garrison', 'identity': 2, 'name': 'General B'}),
        ]
        errs = join_plan_errors(state, orders)
        self.assertIn('g_stale', errs); self.assertIn('merged into General B', errs['g_stale'])
        self.assertIn('m_stale', errs); self.assertIn('merged into General B', errs['m_stale'])
        self.assertNotIn('g_ok', errs)

    async def test_long_march_occupied_tile_snaps_to_adjacent_free_tile(self):
        controller = object.__new__(CampaignController)
        controller.unselected_orders = True
        controller.rivers = frozenset()
        controller.joined_this_turn = {}
        controller.marched_this_turn = {}
        controller._static_cities = None
        sent = []

        async def fake_request(context, action, **kw):
            sent.append((action, kw.get('x'), kw.get('y')))
            if len(sent) == 1:
                return {'ok': False, 'invoked': False, 'reason': 'destination is occupied; use a contextual order'}
            return {'ok': True, 'invoked': True, 'reason': 'moved'}

        controller.client = SimpleNamespace(batch_options_supported=False, request=fake_request)
        controller.char_read = AsyncMock(side_effect=[
            {'characters': [{'id': 0, 'identity': 10, 'name': 'Gen', 'x': 10, 'y': 10, 'movement': 80, 'moving': False}]},
            {'characters': [{'id': 0, 'identity': 10, 'name': 'Gen', 'x': 18, 'y': 10, 'movement': 40, 'moving': False}]},
        ])
        controller.await_transition = AsyncMock()
        controller.settle_encounter = AsyncMock(return_value=[])
        res = await controller._execute({'faction': 0, 'turn': 1, 'serial': 1},
            {'kind': 'move', 'identity': 10, 'name': 'Gen', 'from_x': 10, 'from_y': 10, 'x': 25, 'y': 10})
        self.assertTrue(res['ok'])
        self.assertEqual(res['snapped_occupied_target'], [25, 10])
        self.assertEqual(res['snapped_to'], [24, 10])
        self.assertEqual(sent, [('move_character', 25, 10), ('move_character', 24, 10)])

    async def test_long_march_occupied_tile_skips_snap_when_no_nearby_path(self):
        controller = object.__new__(CampaignController)
        controller.unselected_orders = True
        controller.rivers = frozenset()
        controller.joined_this_turn = {}
        controller.marched_this_turn = {}
        controller._static_cities = None
        sent = []

        async def fake_request(context, action, **kw):
            sent.append((action, kw.get('x'), kw.get('y')))
            return {'ok': False, 'invoked': False, 'reason': 'destination is occupied; use a contextual order; no nearby tile has a native path either (another landmass, or blocked)'}

        controller.client = SimpleNamespace(batch_options_supported=False, request=fake_request)
        controller.char_read = AsyncMock(return_value={
            'characters': [{'id': 0, 'identity': 10, 'name': 'Gen', 'x': 10, 'y': 10, 'movement': 80, 'moving': False}],
        })
        res = await controller._execute({'faction': 0, 'turn': 1, 'serial': 1},
            {'kind': 'move', 'identity': 10, 'name': 'Gen', 'from_x': 10, 'from_y': 10, 'x': 25, 'y': 10})
        self.assertFalse(res['ok'])
        self.assertEqual(sent, [('move_character', 25, 10)])

    def test_validate_actions_drops_second_temple_in_same_settlement(self):
        from eb_ai.campaign.general import CampaignPlan, validate_actions
        context = {
            'money': 10000,
            'actions': [
                {'id': 'build-1', 'description': 'build temple_of_fun in Gergovia', 'city': 'Gergovia', 'cost': 1200},
                {'id': 'build-2', 'description': 'build temple_of_forge in Gergovia', 'city': 'Gergovia', 'cost': 1200},
                {'id': 'build-3', 'description': 'build temple_of_forge in Viennos', 'city': 'Viennos', 'cost': 1200},
                {'id': 'end_turn', 'description': 'End turn', 'cost': 0},
            ],
        }
        plan = CampaignPlan(intent='temples', note='', actions=['build-1', 'build-2', 'build-3', 'end_turn'])
        validate_actions(plan, context)
        self.assertEqual(plan.actions, ['build-1', 'build-3', 'end_turn'])
        self.assertTrue(any('extra temple build-2' in d for d in plan.dropped))

    async def test_disband_batch_waves_parallel_armies_and_reuses_census_snapshot(self):
        controller = object.__new__(CampaignController)
        controller._pending_writes = []
        # Two armies: A(id=1) has units 10, 11; B(id=2) has unit 20.
        # 3 disbands: u10 (army 1), u20 (army 2), u11 (army 1) -> wave 1: u10+u20 in parallel, wave 2: u11.
        live = [
            {'identity': 1, 'units': [{'identity': 10, 'type': 'spears', 'campaign_soldiers': 120},
                                      {'identity': 11, 'type': 'archers', 'campaign_soldiers': 80},
                                      {'identity': 12, 'type': 'general', 'campaign_soldiers': 30}]},
            {'identity': 2, 'units': [{'identity': 20, 'type': 'militia', 'campaign_soldiers': 100},
                                      {'identity': 21, 'type': 'cav', 'campaign_soldiers': 40}]},
        ]
        rpc_calls = []

        async def fake_rpc(context, kind, **kw):
            rpc_calls.append((kind, kw))
            if kind == 'armies':
                return {'armies': [{'identity': a['identity'], 'units': list(a['units'])} for a in live]}
            if kind == 'disband_options':
                a = next(x for x in live if x['identity'] == kw['army_identity'])
                return {'roster_sha256': f"sha-{a['identity']}-{len(a['units'])}",
                        'options': [{'identity': u['identity'], 'enabled': True} for u in a['units']]}
            raise AssertionError(kind)

        async def fake_request(context, action, **kw):
            assert action == 'disband_unit_native'
            a = next(x for x in live if x['identity'] == kw['army_identity'])
            a['units'] = [u for u in a['units'] if u['identity'] != kw['identity']]
            return {'ok': True, 'invoked': True}

        controller.rpc = fake_rpc
        controller.client = SimpleNamespace(native_disband_supported=True, request=fake_request)
        orders = [
            ('d1', {'kind': 'disband', 'army_identity': 1, 'unit_identity': 10, 'unit_type': 'spears'}),
            ('d2', {'kind': 'disband', 'army_identity': 2, 'unit_identity': 20, 'unit_type': 'militia'}),
            ('d3', {'kind': 'disband', 'army_identity': 1, 'unit_identity': 11, 'unit_type': 'archers'}),
            ('end_turn', {'kind': 'end_turn'}),
        ]
        slots = controller.start_disband_batch({'faction': 0, 'turn': 1, 'serial': 1}, orders)
        self.assertEqual(set(slots), {'d1', 'd2', 'd3'})
        r1 = await slots['d1']
        r2 = await slots['d2']
        r3 = await slots['d3']
        self.assertTrue(r1['ok'] and r2['ok'] and r3['ok'])
        self.assertEqual((r1['removed_unit'], r2['removed_unit'], r3['removed_unit']), ('spears', 'militia', 'archers'))
        # Only 3 armies reads total (1 initial + 1 after wave 1 + 1 after wave 2), instead of 6 for serial!
        self.assertEqual(sum(1 for k, _ in rpc_calls if k == 'armies'), 3)

    async def test_disband_batch_raises_on_census_mismatch(self):
        controller = object.__new__(CampaignController)
        controller._pending_writes = []
        calls = 0

        async def fake_rpc(context, kind, **kw):
            nonlocal calls
            if kind == 'armies':
                calls += 1
                if calls == 1:
                    return {'armies': [
                        {'identity': 1, 'units': [{'identity': 10, 'type': 'spears', 'campaign_soldiers': 120},
                                                  {'identity': 12, 'type': 'general', 'campaign_soldiers': 30}]},
                        {'identity': 2, 'units': [{'identity': 20, 'type': 'militia', 'campaign_soldiers': 100}]},
                    ]}
                # Corrupt census: unit 12 lost soldiers unexpectedly!
                return {'armies': [{'identity': 1, 'units': [{'identity': 12, 'type': 'general', 'campaign_soldiers': 29}]}]}
            if kind == 'disband_options':
                return {'roster_sha256': 'sha', 'options': [{'identity': 10, 'enabled': True}, {'identity': 20, 'enabled': True}]}
            raise AssertionError(kind)

        controller.rpc = fake_rpc
        controller.client = SimpleNamespace(native_disband_supported=True, request=AsyncMock(return_value={'ok': True, 'invoked': True}))
        orders = [
            ('d1', {'kind': 'disband', 'army_identity': 1, 'unit_identity': 10, 'unit_type': 'spears'}),
            ('d2', {'kind': 'disband', 'army_identity': 2, 'unit_identity': 20, 'unit_type': 'militia'}),
        ]
        with self.assertRaisesRegex(RuntimeError, 'Disband changed more'):
            await controller.execute_disband_batch({'faction': 0, 'turn': 1, 'serial': 1}, orders)

    async def test_close_enemy_panel_accepts_already_closed_and_stops_if_still_open(self):
        from eb_ai.campaign.anomaly import UnexplainedStop
        controller = object.__new__(CampaignController)
        controller.frame_pace = AsyncMock()
        # Case 1: refused with invoked=False, ui_state confirms panel already closed -> returns False
        controller.client = SimpleNamespace(request=AsyncMock(return_value={'ok': False, 'invoked': False, 'reason': 'exact current foreign settlement information panel required'}))
        controller.rpc = AsyncMock(return_value={'roots': [{'name': 'strat_ui'}]})
        self.assertFalse(await controller.close_enemy_panel({'faction': 6, 'turn': 4, 'serial': 27}))
        # Case 2: refused with invoked=False, ui_state shows panel STILL open -> UnexplainedStop with evidence
        controller.rpc = AsyncMock(return_value={'roots': [{'name': 'enemy_settlement_info_scroll', 'identity': 123}]})
        with self.assertRaises(UnexplainedStop) as raised:
            await controller.close_enemy_panel({'faction': 6, 'turn': 4, 'serial': 27})
        self.assertEqual(raised.exception.evidence['roots'][0]['identity'], 123)

    def test_wooden_pallisade_siege_requires_ram_not_ladders(self):
        from eb_ai.campaign.advisor import siege_findings
        state = {
            'visible_contacts': [{'kind': 'city', 'name': 'Persepolis', 'walls': 'wooden_pallisade'}],
            'armies': [{'commander': {'name': 'Andromachos'}, 'siege': {
                'settlement': 'Persepolis', 'build_points_per_turn': 48,
                'built': {'ram': 0, 'ladders': 1, 'siege tower': 0, 'sapping point': 0},
            }}],
        }
        offered = [
            {'id': 'siege_equipment-ram', 'description': 'Build ram for the siege of Persepolis with Andromachos'},
            {'id': 'attack-1', 'description': 'Attack Persepolis with Andromachos', 'siege_equipment_built': {'ladders': 1}},
        ]
        found = siege_findings(state, offered)
        self.assertEqual(len(found), 1)
        self.assertIn('build a ram before assaulting', found[0]['finding'])
        self.assertEqual(found[0]['actions'], ['siege_equipment-ram'])
        # Once a ram is built, it becomes priority 1 assault-ready
        state['armies'][0]['siege']['built']['ram'] = 1
        offered[1]['siege_equipment_built'] = {'ram': 1}
        found2 = siege_findings(state, offered)
        self.assertEqual(found2[0]['priority'], 1)
        self.assertIn('ram built', found2[0]['finding'])

    def test_validate_actions_enforces_settlement_population_floor_and_queue_caps(self):
        from eb_ai.campaign.general import CampaignPlan, validate_actions
        context = {
            'money': 20000,
            'cities': [
                {'name': 'SmallTown', 'population': 623, 'recruit_queue': 0, 'build_queue': 5},
                {'name': 'FullQueue', 'population': 5000, 'recruit_queue': 8, 'build_queue': 0},
            ],
            'actions': [
                {'id': 'recruit-1', 'description': 'recruit slingers in SmallTown', 'city': 'SmallTown', 'cost': 450, 'soldiers': 120},
                {'id': 'recruit-2', 'description': 'recruit spears in SmallTown', 'city': 'SmallTown', 'cost': 450, 'soldiers': 120},
                {'id': 'recruit-3', 'description': 'recruit cav in FullQueue', 'city': 'FullQueue', 'cost': 500, 'soldiers': 60},
                {'id': 'recruit-4', 'description': 'recruit archers in FullQueue', 'city': 'FullQueue', 'cost': 500, 'soldiers': 60},
                {'id': 'build-1', 'description': 'build road in SmallTown', 'city': 'SmallTown', 'cost': 500},
                {'id': 'build-2', 'description': 'build farm in SmallTown', 'city': 'SmallTown', 'cost': 500},
                {'id': 'end_turn', 'description': 'End turn', 'cost': 0},
            ],
        }
        plan = CampaignPlan(
            intent='recruit and build', note='',
            actions=['recruit-1', 'recruit-2', 'recruit-3', 'recruit-4', 'build-1', 'build-2', 'end_turn'],
        )
        validate_actions(plan, context)
        self.assertEqual(plan.actions, ['recruit-1', 'recruit-3', 'build-1', 'end_turn'])
        self.assertTrue(any('400 floor' in d for d in plan.dropped))
        self.assertTrue(any('recruitment queue full 9/9' in d for d in plan.dropped))
        self.assertTrue(any('construction queue full 6/6' in d for d in plan.dropped))

    async def test_complete_pending_turn_resets_idle_deadline_after_long_encounter(self):
        import time as _time
        from unittest.mock import patch
        controller = object.__new__(CampaignController)
        fake_now = [1000.0]
        calls = [0]

        async def fake_request_or_advance(context, action, require_ok=False):
            calls[0] += 1
            if calls[0] == 1:
                return {'ok': True, 'choices': ['prebattle_fight_button'], 'pending': True, 'roots': []}
            return None  # advanced to next faction!

        async def fake_settle_encounter(context, allow_turn_advance=False):
            fake_now[0] += 600.0  # 10-minute fought battle inside end-turn resolution!
            return [{'choice': 'prebattle_fight_button', 'battle': {'entered': True}}]

        controller.client = SimpleNamespace(failure=None, context={'serial': 1}, request_or_advance=fake_request_or_advance, model_diplomacy_supported=False)
        controller.settle_encounter = fake_settle_encounter
        controller.frame_pace = AsyncMock()
        with patch('eb_ai.campaign.controller.time.monotonic', side_effect=lambda: fake_now[0]):
            res = await controller.complete_pending_turn({'faction': 0, 'turn': 42, 'serial': 1})
        self.assertEqual(len(res['handled']), 1)
        self.assertEqual(res['handled'][0]['choice'], 'prebattle_fight_button')

    def test_validate_actions_enforces_population_floor_and_queue_across_recruit_and_retrain(self):
        from eb_ai.campaign.general import CampaignPlan, validate_actions
        # Exact Kirtan pop=721 sequence caught live in v26 f5 t49:
        # recruit 200 -> 521, retrain 72 -> 449, retrain 22 -> 427, retrain 61 (366<400 drop),
        # retrain 36 (391<400 drop), retrain 6 -> 421 (keep!), retrain 32 (389<400 drop).
        context = {
            'money': 20000,
            'cities': [{'name': 'Kirtan', 'population': 721, 'recruit_queue': 0, 'build_queue': 0}],
            'actions': [
                {'id': 'recruit-1', 'description': 'recruit jav in Kirtan', 'city': 'Kirtan', 'cost': 987, 'soldiers': 200},
                {'id': 'retrain-1', 'description': 'retrain jav in Kirtan', 'city': 'Kirtan', 'cost': 355, 'soldiers': 72},
                {'id': 'retrain-2', 'description': 'retrain jav in Kirtan', 'city': 'Kirtan', 'cost': 109, 'soldiers': 22},
                {'id': 'retrain-3', 'description': 'retrain jav in Kirtan', 'city': 'Kirtan', 'cost': 301, 'soldiers': 61},
                {'id': 'retrain-4', 'description': 'retrain jav in Kirtan', 'city': 'Kirtan', 'cost': 178, 'soldiers': 36},
                {'id': 'retrain-5', 'description': 'retrain jav in Kirtan', 'city': 'Kirtan', 'cost': 30, 'soldiers': 6},
                {'id': 'retrain-6', 'description': 'retrain jav in Kirtan', 'city': 'Kirtan', 'cost': 158, 'soldiers': 32},
                {'id': 'end_turn', 'description': 'End turn', 'cost': 0},
            ],
        }
        plan = CampaignPlan(
            intent='recruit and retrain Kirtan', note='',
            actions=['recruit-1', 'retrain-1', 'retrain-2', 'retrain-3', 'retrain-4', 'retrain-5', 'retrain-6', 'end_turn'],
        )
        validate_actions(plan, context)
        self.assertEqual(plan.actions, ['recruit-1', 'retrain-1', 'retrain-2', 'retrain-5', 'end_turn'])
        self.assertEqual(sum(1 for d in plan.dropped if '400 floor' in d), 3)

    async def test_native_recruitment_refreshes_quote_once_when_cost_changes_mid_turn(self):
        controller = object.__new__(CampaignController)
        controller._static_cities = ((3, 23, 49), [{'id': 0, 'identity': 967493556, 'auto_construction': False, 'auto_recruitment': False}])
        controller._static_characters = None
        controller.native_money = 1200
        sent = []

        async def fake_request(context, command, require_ok=False, **kwargs):
            sent.append((command, kwargs))
            if len(sent) == 1:
                return {'ok': False, 'invoked': False, 'actor_balance': 1200,
                        'reason': 'recruitment quote changed: arabian missile arab slingers now cost 429 men 120 (quoted cost 479 men 120)'}
            return {'ok': True, 'invoked': True, 'reason': 'native paid recruitment queued'}

        controller.client = SimpleNamespace(native_city_options_supported=True, request=fake_request)
        controller.native_city_options = AsyncMock(return_value={
            967493556: {'recruit': [{'unit': 'arabian missile arab slingers', 'kind': 0, 'soldiers': 120, 'cost': 429, 'enabled': True}]}
        })
        action = {
            'kind': 'recruit', 'city_identity': 967493556,
            'quote': {'unit': 'arabian missile arab slingers', 'kind': 0, 'soldiers': 120, 'cost': 479},
        }
        res = await controller._execute({'faction': 3, 'turn': 49, 'serial': 23}, action)
        self.assertTrue(res['ok'])
        self.assertEqual(res['quote_refreshed'], {'from': 479, 'to': 429})
        self.assertEqual([c[1]['cost'] for c in sent], [479, 429])

    async def test_move_character_prechecks_charted_water_and_unreachable_landmass_without_bridge_call(self):
        # 20x10 map: left island x=0..6, sea x=7..13 (cell=1), right island x=14..19
        w, h = 20, 10
        cells = bytearray([2] * (w * h))
        for y in range(h):
            for x in range(7, 14):
                cells[y * w + x] = 1
        controller = object.__new__(CampaignController)
        controller._static_cities = None
        controller._static_characters = None
        controller.unselected_orders = True
        controller.joined_this_turn = {}
        controller.marched_this_turn = {}
        controller._last_terrain = (1, 56, bytes(cells), w, h, {})
        bridge_calls = []

        async def fake_request(context, command, **kwargs):
            bridge_calls.append(command)
            return {'ok': True, 'invoked': True}

        controller.client = SimpleNamespace(batch_options_supported=False, request=fake_request)
        controller.char_read = AsyncMock(return_value={'characters': [
            {'id': 0, 'identity': 100, 'kind': 5, 'name': 'Gen', 'x': 2, 'y': 5, 'movement': 80.0, 'leading_units': 1, 'army_identity': 200},
        ]})
        action = {'kind': 'move', 'identity': 100, 'from_x': 2, 'from_y': 5, 'x': 17, 'y': 5}
        res = await controller._execute({'faction': 1, 'turn': 56, 'serial': 1}, action)
        self.assertFalse(res['ok'])
        self.assertFalse(res['invoked'])
        self.assertIn('another landmass', res['reason'])
        self.assertEqual(bridge_calls, [])  # zero bridge calls wasted!

    def test_validate_actions_reads_real_state_economy_population_and_queues(self):
        from eb_ai.campaign.general import CampaignPlan, validate_actions
        # Real state-0.json puts population under city['economy']['population'] and queues under city['queues'].
        context = {
            'money': 20000,
            'cities': [
                {'name': 'Kirtan', 'economy': {'population': 727}, 'queues': {'recruitment': [{}], 'construction': [{}, {}, {}, {}, {}, {}]}},
            ],
            'actions': [
                {'id': 'recruit-1', 'description': 'recruit a in Kirtan', 'city': 'Kirtan', 'cost': 400, 'soldiers': 240},
                {'id': 'recruit-2', 'description': 'recruit b in Kirtan', 'city': 'Kirtan', 'cost': 400, 'soldiers': 240},
                {'id': 'build-1', 'description': 'build farm in Kirtan', 'city': 'Kirtan', 'cost': 500},
                {'id': 'end_turn', 'description': 'End turn', 'cost': 0},
            ],
        }
        plan = CampaignPlan(intent='test real city shape', note='', actions=['recruit-1', 'recruit-2', 'build-1', 'end_turn'])
        validate_actions(plan, context)
        self.assertEqual(plan.actions, ['recruit-1', 'end_turn'])
        self.assertTrue(any('400 floor' in d for d in plan.dropped))
        self.assertTrue(any('construction queue full 6/6' in d for d in plan.dropped))

    def test_cached_campaign_artifact_reuses_and_invalidates_on_input_or_code_change(self):
        import hashlib, tempfile
        from pathlib import Path
        from eb_ai.runtime.session import _cached_campaign_artifact, _write_pinned_artifact
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / 'cache'
            inp = root / 'data.txt'; inp.write_text('v1')
            code = root / 'parser.py'; code.write_text('def parse(): return 1\n')
            calls = []
            def build():
                calls.append(len(calls) + 1)
                return {'n': len(calls), 'in': inp.read_text()}
            b1 = _cached_campaign_artifact(cache, 'sample', [inp], [code], build)
            b2 = _cached_campaign_artifact(cache, 'sample', [inp], [code], build)
            self.assertEqual(b1, b2)
            self.assertEqual(len(calls), 1)
            # Input change invalidates cache
            inp.write_text('v2')
            b3 = _cached_campaign_artifact(cache, 'sample', [inp], [code], build)
            self.assertNotEqual(b1, b3)
            self.assertEqual(len(calls), 2)
            # Code change invalidates cache
            code.write_text('def parse(): return 2\n')
            b4 = _cached_campaign_artifact(cache, 'sample', [inp], [code], build)
            self.assertEqual(len(calls), 3)
            # Pinned artifact write sets 0444 and returns exact SHA-256
            out = root / 'pinned/sample.json'
            pin = _write_pinned_artifact(out, b4)
            self.assertEqual(out.read_bytes(), b4)
            self.assertEqual(pin, hashlib.sha256(b4).hexdigest())

    def test_land_linked_cache_keys_include_radius(self):
        from eb_ai.campaign.controller_helpers import land_linked
        # 40x10 land grid with a small obstacle blocking the straight line from (2,5) to (30,5)
        w, h = 40, 10
        cells = bytearray([2] * (w * h))
        cells[5 * w + 10] = 3  # forces open_line=False -> uses land_reach
        cache = {}
        # First query at smaller radius=24 does not reach x=30
        self.assertFalse(land_linked(cells, w, h, (2, 5), (30, 5), cache, radius=24))
        # Second query at radius=36 must NOT reuse the cached radius=24 window
        self.assertTrue(land_linked(cells, w, h, (2, 5), (30, 5), cache, radius=36))


if __name__ == '__main__':
    unittest.main()
