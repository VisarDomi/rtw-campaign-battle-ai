"""Tests verifying prompt-cache stability across factions, turns, and transports."""
import json
import tempfile
import unittest
from pathlib import Path

from eb_ai.campaign.general import CampaignGeneral, static_wire_schema
from eb_ai.campaign.view import STATIC_PREFIX_KEYS, model_view
from eb_ai.transport.opencode_transport import write_config


class PromptCacheTests(unittest.TestCase):
    def test_static_wire_schema_has_no_per_turn_action_enum(self):
        schema = static_wire_schema()
        action_prop = schema['$defs']['OfferedOrder']['properties']['action_id']
        self.assertNotIn('enum', action_prop)
        self.assertEqual(action_prop['type'], 'string')

    def test_model_view_keeps_static_prefix_byte_identical_across_turns(self):
        shared_static = {
            'mode': 'full-turn',
            'faction': 0,
            'faction_name': 'Arche Seleukeia',
            'faction_description': 'The Seleucid Empire.',
            'faction_rulebook': 'ARCHE BRIEF: build government then barracks.\n' + 'X' * 120,
            'long_term_victory': {'required_settlements_not_owned': ['Pella', 'Alexandria']},
            'building_effect_reference': {'levels': [{'type': 'barracks', 'level': 0, 'name': 'Local', 'cost': 800, 'construction': 2}]},
            'unit_type_reference': {
                'z_unit': {'category': 'infantry', 'base_costs': {'cost': 300, 'upkeep': 100}},
                'a_unit': {'category': 'cavalry', 'base_costs': {'cost': 600, 'upkeep': 200}},
            },
        }
        repeated_long = 'Repeated dynamic action scope text that exceeds sixty characters easily for notes.'
        turn1 = {
            **shared_static,
            'turn': 1,
            'money': 5000,
            'actions': [
                {'id': 'build-1', 'description': 'build market in Antiocheia', 'city': 'Antiocheia', 'cost': 1000, 'turns': 2, 'scope': repeated_long},
                {'id': 'build-2', 'description': 'build port in Antiocheia', 'city': 'Antiocheia', 'cost': 1200, 'turns': 2, 'scope': repeated_long},
                {'id': 'build-3', 'description': 'build road in Antiocheia', 'city': 'Antiocheia', 'cost': 800, 'turns': 1, 'scope': repeated_long},
                {'id': 'end_turn', 'description': 'Complete this faction turn'},
            ],
        }
        turn2 = {
            **shared_static,
            'turn': 2,
            'money': 4200,
            'unit_type_reference': {
                'z_unit': {'category': 'infantry', 'base_costs': {'cost': 300, 'upkeep': 100}},
                'a_unit': {'category': 'cavalry', 'base_costs': {'cost': 600, 'upkeep': 200}},
            },
            'actions': [
                {'id': 'recruit-9', 'description': 'recruit hoplitai in Susa', 'city': 'Susa', 'cost': 400, 'soldiers': 120, 'scope': repeated_long},
                {'id': 'end_turn', 'description': 'Complete this faction turn'},
            ],
        }
        v1, _ = model_view(turn1)
        v2, _ = model_view(turn2)
        # Keys of static prefix come strictly before dynamic keys (including notes/turn/money/actions)
        k1 = list(v1.keys())
        k2 = list(v2.keys())
        present_static = [k for k in STATIC_PREFIX_KEYS if k in v1]
        self.assertEqual(k1[:len(present_static)], present_static)
        self.assertEqual(k2[:len(present_static)], present_static)
        # Serialized JSON prefix up to the first dynamic key must be 100% byte-identical
        j1 = json.dumps(v1, separators=(',', ':'), ensure_ascii=False)
        j2 = json.dumps(v2, separators=(',', ':'), ensure_ascii=False)
        prefix1 = json.dumps({k: v1[k] for k in present_static}, separators=(',', ':'), ensure_ascii=False)[:-1]
        self.assertTrue(j1.startswith(prefix1))
        self.assertTrue(j2.startswith(prefix1))

    def test_system_reference_block_excludes_turn_varying_victory_progress(self):
        from eb_ai.campaign.general import SYSTEM_REFERENCE_KEYS,system_reference_block
        self.assertNotIn('long_term_victory',SYSTEM_REFERENCE_KEYS)
        base={'mode':'full-turn','faction':0,'faction_name':'Arche Seleukeia','faction_description':'desc',
              'faction_rulebook':'brief','building_effect_reference':{'levels':[]},
              'unit_type_reference':{'u1':'spear'}}
        v1={**base,'long_term_victory':{'required_settlements_not_owned':['Pella','Alexandria']}}
        v2={**base,'long_term_victory':{'required_settlements_not_owned':['Alexandria']}}
        b1=system_reference_block(dict(v1));b2=system_reference_block(dict(v2))
        self.assertEqual(b1,b2)
        self.assertIn('FACTION REFERENCE (static for Arche Seleukeia):',b1)
        self.assertNotIn('long_term_victory',b1)
        # The changing objective stays in the user view.
        copy=dict(v1);system_reference_block(copy)
        self.assertIn('long_term_victory',copy)

    def test_battle_prompt_matches_campaign_or_battlefield_session_mode(self):
        from eb_ai.campaign.general import battle_prompt_text
        autoresolve=battle_prompt_text(False);battle=battle_prompt_text(True)
        self.assertIn('ordinary autoresolve',autoresolve)
        self.assertNotIn('battle map',autoresolve.split('Battles:')[0])
        self.assertIn('two battle commanders',battle)
        self.assertIn('fought on the battle map',battle)
        self.assertNotIn('ordinary autoresolve',battle)
        for text in (autoresolve,battle):
            self.assertIn('battle_objectives',text);self.assertIn('standing_orders',text)

    def test_opencode_system_prompt_is_byte_identical_across_calls_with_static_schema(self):
        schema_str = json.dumps(static_wire_schema(), separators=(',', ':'))
        with tempfile.TemporaryDirectory() as td:
            c1 = Path(td) / 'c1'; c1.mkdir()
            c2 = Path(td) / 'c2'; c2.mkdir()
            i1 = c1 / 'instructions.txt'; i1.write_text('Static EB rules shared across all 20 factions.')
            i2 = c2 / 'instructions.txt'; i2.write_text('Static EB rules shared across all 20 factions.')
            write_config(c1, i1, schema_str, 'opencode-go/deepseek-v4.1-flash')
            write_config(c2, i2, schema_str, 'opencode-go/deepseek-v4.1-flash')
            self.assertEqual((c1 / 'system.txt').read_text(), (c2 / 'system.txt').read_text())

    def test_opencode_concurrency_gate_defaults_to_four(self):
        import asyncio
        from eb_ai.transport.opencode_transport import _concurrency_gate

        async def check():
            gate = _concurrency_gate()
            self.assertEqual(gate._value, 4)

        asyncio.run(check())

    def test_opencode_schema_placed_before_faction_reference_and_static_work_dir(self):
        from eb_ai.transport.opencode_transport import static_work_dir, write_config

        schema_str = json.dumps(static_wire_schema(), separators=(',', ':'))
        with tempfile.TemporaryDirectory() as td:
            c1 = Path(td) / 'c1'; c1.mkdir()
            c2 = Path(td) / 'c2'; c2.mkdir()
            i1 = c1 / 'instructions.txt'
            i2 = c2 / 'instructions.txt'
            shared = 'Core EB 1.2 rules shared by all 20 factions.'
            i1.write_text(shared + '\n\nFACTION REFERENCE (static for Arche):\n{"a":1}\n')
            i2.write_text(shared + '\n\nFACTION REFERENCE (static for Roma):\n{"b":2}\n')
            write_config(c1, i1, schema_str, 'opencode-go/deepseek-v4.1-flash')
            write_config(c2, i2, schema_str, 'opencode-go/deepseek-v4.1-flash')
            s1 = (c1 / 'system.txt').read_text()
            s2 = (c2 / 'system.txt').read_text()
            # Schema must come BEFORE per-faction FACTION REFERENCE so both factions share Part A + Schema!
            marker = '\n\nFACTION REFERENCE ('
            p1, _ = s1.split(marker, 1)
            p2, _ = s2.split(marker, 1)
            self.assertEqual(p1, p2)
            self.assertIn(schema_str, p1)
            self.assertTrue(static_work_dir().is_dir())

    def test_monotonic_unit_and_building_refs_append_without_shifting_prefix(self):
        import asyncio
        from types import SimpleNamespace
        from eb_ai.campaign.controller import CampaignController

        async def check():
            units_by_turn = [
                [{'index': 0, 'type': 'zebra_spears', 'campaign_soldiers': 120},
                 {'index': 1, 'type': 'middle_archers', 'campaign_soldiers': 80}],
                [{'index': 0, 'type': 'zebra_spears', 'campaign_soldiers': 120},
                 {'index': 1, 'type': 'alpha_cavalry', 'campaign_soldiers': 60}],
            ]
            turn_idx = [0]
            async def req(ctx, action, **kw):
                if action == 'cities': return {'ok': True, 'money': 1000, 'cities': []}
                if action == 'armies': return {'ok': True, 'armies': [{'identity': 1, 'units': units_by_turn[turn_idx[0]]}]}
                if action == 'characters': return {'ok': True, 'characters': []}
                if action == 'nearby_targets': return {'ok': True, 'targets': [], 'observation': 'test'}
                return {'ok': True}
            client = SimpleNamespace(record={}, request=req)
            with tempfile.TemporaryDirectory() as td:
                ctrl = CampaignController(client, Path(td) / 'c', turn_seconds=60)
                ctrl.unit_definitions = {
                    'middle_archers': {'category': 'infantry', 'base_costs': {'cost': 200, 'upkeep': 80}},
                    'zebra_spears': {'category': 'infantry', 'base_costs': {'cost': 300, 'upkeep': 100}},
                    'alpha_cavalry': {'category': 'cavalry', 'base_costs': {'cost': 600, 'upkeep': 200}},
                }
                s0, _ = await ctrl.catalog({'faction': 17, 'turn': 0}, [], '', set())
                turn_idx[0] = 1
                s1, _ = await ctrl.catalog({'faction': 17, 'turn': 1}, [], '', set())
            k0 = list(s0['unit_type_reference'].keys())
            k1 = list(s1['unit_type_reference'].keys())
            self.assertEqual(k0, ['middle_archers', 'zebra_spears'])
            # Newly seen 'alpha_cavalry' must be APPENDED after existing keys, never inserted ahead!
            self.assertEqual(k1, ['middle_archers', 'zebra_spears', 'alpha_cavalry'])
            # model_view() + system_reference_block() must preserve that insertion order so u1/u2 never shift!
            from eb_ai.campaign.general import system_reference_block
            v0, _ = model_view({**s0, 'actions': [{'id': 'end_turn', 'description': 'Complete this faction turn'}]})
            v1, _ = model_view({**s1, 'actions': [{'id': 'end_turn', 'description': 'Complete this faction turn'}]})
            self.assertEqual(list(v0['unit_type_reference'].keys()), ['u1', 'u2'])
            self.assertEqual(list(v1['unit_type_reference'].keys()), ['u1', 'u2', 'u3'])
            self.assertTrue(v0['unit_type_reference']['u1'].startswith('middle_archers | '))
            self.assertTrue(v1['unit_type_reference']['u1'].startswith('middle_archers | '))
            self.assertTrue(v1['unit_type_reference']['u3'].startswith('alpha_cavalry | '))
            b0 = system_reference_block(dict(v0))
            b1 = system_reference_block(dict(v1))
            # Everything before the closing '}}' of b0 must be an exact prefix of b1.
            self.assertTrue(b1.startswith(b0[:-2]))

        asyncio.run(check())


if __name__ == '__main__':
    unittest.main()
