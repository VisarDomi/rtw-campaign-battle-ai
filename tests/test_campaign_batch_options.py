"""Unit tests for peek-v90/v91 batched catalog reads and inline encounter roots."""
import asyncio
import hashlib
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from eb_ai.campaign.ahead import PEEK_READS
from eb_ai.campaign.controller import CampaignController


class BatchOptionsTests(unittest.IsolatedAsyncioTestCase):
    def test_peek_reads_admit_batched_stage1_reads(self):
        self.assertIn('all_city_extras', PEEK_READS)
        self.assertIn('all_disband_options', PEEK_READS)

    async def test_catalog_uses_stage1_batch_v2_without_stage2_rpcs(self):
        unit_ids = [10, 11]
        roster_sha = hashlib.sha256(struct.pack('<II', *unit_ids)).hexdigest()
        calls = []

        async def fake_request(context, action, **kw):
            calls.append((action, kw))
            if action == 'cities':
                return {'ok': True, 'money': 5000, 'cities': [{
                    'id': 0, 'identity': 100, 'name': 'Antiocheia', 'x': 50, 'y': 50,
                    'garrison_units': 2, 'auto_construction': False, 'auto_recruitment': False,
                    'tax_level_raw': 1, 'buildings': [{'type': 'barracks', 'level': 0, 'health_raw': 100}],
                }]}
            if action == 'armies':
                return {'ok': True, 'armies': [
                    {'id': 0, 'identity': 200, 'garrison_city_identity': 100, 'units': [
                        {'identity': 10, 'type': 'hoplitai', 'campaign_soldiers': 120, 'movement_points': 40},
                        {'identity': 11, 'type': 'hoplitai', 'campaign_soldiers': 120, 'movement_points': 40},
                    ]},
                    {'id': 1, 'identity': 201, 'commander_identity': 300, 'siege_target': 900, 'units': [
                        {'identity': 12, 'type': 'hoplitai', 'campaign_soldiers': 120, 'movement_points': 40},
                    ]},
                ]}
            if action == 'characters':
                return {'ok': True, 'characters': [
                    {'id': 0, 'identity': 300, 'named_record_identity': 400, 'name': 'Antiochos',
                     'kind': 5, 'x': 52, 'y': 50, 'movement': 40, 'leading_units': 1,
                     'army_identity': 201, 'move_candidates': []},
                ]}
            if action == 'nearby_targets':
                return {'ok': True, 'observation': 'own-faction', 'targets': [
                    {'kind': 'city', 'faction': 5, 'id': 0, 'identity': 900, 'name': 'Damaskos', 'x': 53, 'y': 50, 'units': 3, 'walls': 'stone'},
                ]}
            if action == 'vision':
                return {'ok': True, 'width': 64, 'height': 64, 'visible_tiles': 100, 'runs': [], 'observation': {'width': 64, 'height': 64}}
            if action == 'structures':
                return {'ok': True, 'forts': [], 'watchtowers': []}
            if action == 'diplomacy':
                return {'ok': True, 'relations': []}
            if action in ('assassination_targets', 'sabotage_targets'):
                return {'ok': True, 'targets': []}
            if action == 'leader_traits':
                return {'ok': True, 'traits': []}
            if action == 'native_city_options':
                return {'ok': True, 'money': 5000, 'cities': [{
                    'city': 0, 'identity': 100, 'build_automatic': False, 'recruit_automatic': False,
                    'build_queue': 0, 'recruit_queue': 0, 'build': [], 'recruit': [],
                }]}
            if action == 'all_city_extras':
                return {
                    'ok': True, 'money': 5000,
                    'cities': [{
                        'city': 0, 'identity': 100,
                        'retrain': {'ok': True, 'money': 5000, 'city': 0, 'queue_count': 0, 'options': []},
                        'garrison': {'ok': True, 'army_identity': 200, 'unit_count': 2, 'roster_sha256': roster_sha, 'targets': [{'x': 51, 'y': 50}]},
                        'demolition': {'ok': True, 'city': 0, 'city_identity': 100, 'execution_admitted': True, 'options': []},
                    }],
                    'infrastructure': [{
                        'ok': True, 'character_identity': 300, 'army_identity': 201, 'x': 52, 'y': 50,
                        'at_current_position': True,
                        'options': [{'kind': 'fort', 'cost': 500, 'validation': 0, 'enabled': True},
                                    {'kind': 'watchtower', 'cost': 200, 'validation': 0, 'enabled': True}],
                    }],
                    'sieges': [{
                        'ok': True, 'army_identity': 201, 'siege': 700, 'target': 900, 'army': 201,
                        'build_points': 10, 'built': [0, 0, 0, 0], 'built_total': [0, 0, 0, 0],
                        'turns_besieged': 1, 'queue_count': 0, 'queue': [],
                        'options': [{'type': 0, 'available': 1, 'cost': 10, 'value': 100}],
                    }],
                }
            if action == 'all_disband_options':
                return {'ok': True, 'armies': [
                    {'ok': True, 'army_identity': 200, 'roster_sha256': roster_sha, 'options': [
                        {'index': 0, 'identity': 10, 'unit': 'hoplitai', 'soldiers': 120, 'validation': 0, 'enabled': True},
                        {'index': 1, 'identity': 11, 'unit': 'hoplitai', 'soldiers': 120, 'validation': 0, 'enabled': True},
                    ]},
                    {'ok': True, 'army_identity': 201, 'roster_sha256': 'b' * 64, 'options': []},
                ]}
            if action == 'transport_inventory':
                return {'ok': True, 'fleets': [], 'embarked': []}
            raise AssertionError(f'Unexpected RPC: {action} {kw}')

        client = type('FakeClient', (), {
            'request': staticmethod(fake_request),
            'vision_supported': True,
            'native_city_options_supported': True,
            'batch_options_supported': True,
            'all_city_extras_v2': True,
            'encounter_roots_supported': True,
            'disband_supported': True,
            'garrison_supported': True,
            'demolition_supported': True,
            'infrastructure_supported': True,
            'siege_equipment_supported': True,
            'army_transport_supported': True,
            'tax_supported': True,
            'diplomacy_supported': True,
            'assassination_supported': True,
            'sabotage_supported': True,
            'leader_traits_supported': True,
            'bribery_supported': False,
            'campaign_state': {},
            'record': {},
            'failure': None,
        })()
        with tempfile.TemporaryDirectory() as td:
            ctrl = CampaignController(client, Path(td), turn_seconds=60)
            state, actions = await ctrl.catalog({'faction': 0, 'turn': 1, 'serial': 1, 'name': 'romans_julii'}, [], '', set())

        action_names = [a for a, _ in calls]
        # Stage-2 per-entity RPCs must NEVER fire when Stage-1 batch v2 covered everything
        for forbidden in ('retraining_options', 'garrison_move_options', 'demolition_options',
                          'disband_options', 'infrastructure_options', 'siege_equipment'):
            self.assertNotIn(forbidden, action_names)
        # characters read must pass include_moves=0 when vision+batch are active
        char_calls = [kw for a, kw in calls if a == 'characters']
        self.assertEqual(char_calls, [{'include_moves': 0}])
        # Duplicate disbands per (army, unit) deduplicated to 1
        disbands = [a for a in actions.values() if a['kind'] == 'disband']
        self.assertEqual(len(disbands), 1)
        # Watchtower and siege equipment offered from Stage-1 batch
        self.assertTrue(any(a['kind'] == 'infrastructure' and a['infrastructure_kind'] == 'watchtower' for a in actions.values()))
        self.assertTrue(any(a['kind'] == 'siege_equipment' for a in actions.values()))

    async def test_complete_pending_turn_reuses_inline_encounter_roots(self):
        seen = []

        class FakeClient:
            failure = None
            frame_waits = True
            record = {}
            context = {'faction': 0, 'turn': 1, 'serial': 1}
            model_diplomacy_supported = True

            async def request_or_advance(self, context, action, require_ok=False):
                seen.append(action)
                if len(seen) == 1:
                    return {'ok': True, 'choices': [], 'pending': False, 'test_notification': None, 'roots': []}
                self.context = {'faction': 1, 'turn': 1, 'serial': 2}
                return None

        with tempfile.TemporaryDirectory() as td:
            ctrl = CampaignController(FakeClient(), Path(td), turn_seconds=60)
            out = await ctrl.complete_pending_turn({'faction': 0, 'turn': 1, 'serial': 1})
        self.assertEqual(seen, ['encounter', 'encounter'])
        self.assertEqual(out['actual_advance']['serial'], 2)


if __name__ == '__main__':
    unittest.main()
