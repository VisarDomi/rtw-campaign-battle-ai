import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from eb_ai.campaign.objectives import extract
from eb_ai.campaign.controller import CampaignController


TRAITS='''
; A misleading comment says these are Roman objectives.
Trait SakaVictoryConditions
    Level Saka_Victory
        Description saka_desc
        EffectsDescription saka_effects
Trait ArverniVictoryConditions
    Level Arverni_Victory
        Description arverni_desc
        EffectsDescription arverni_effects
Trigger Saka_assignment
    WhenToTest BecomesFactionLeader
    Condition FactionType pontus
    Affects SakaVictoryConditions 1 Chance 100
Trigger Arverni_assignment
    WhenToTest CharacterTurnStart
    Condition IsFactionLeader
    and FactionType scythia
    Affects ArverniVictoryConditions 1 Chance 100
'''
TEXT='''{saka_desc} Own the eastern cities.\\nOutlast your rivals.
{saka_effects} View remaining conditions.
¬-----------------
{arverni_desc} Unite Gaul.
{arverni_effects} Raid the required cities.
'''
SCRIPT='''monitor_event CharacterTurnStart FactionType pontus
and CharacterIsLocal
and I_SettlementOwner Chach = pontus
and I_NumberOfSettlements romans_brutii = 0
and I_CompareCounter victory = 0
console_command victory pontus
end_monitor
monitor_event CharacterTurnStart FactionType scythia
and CharacterIsLocal
and Trait ConqueredRome > 0
console_command victory scythia
end_monitor
'''


class CampaignObjectiveTests(unittest.TestCase):
    def test_engine_aliases_use_explicit_mod_assignments_and_actual_script(self):
        v=extract(TRAITS,TEXT,SCRIPT)
        self.assertEqual(v['pontus']['trait'],'SakaVictoryConditions')
        self.assertEqual(v['scythia']['trait'],'ArverniVictoryConditions')
        self.assertIn('\nOutlast your rivals.',v['pontus']['description'])
        self.assertEqual(v['pontus']['required_settlements'],['Chach'])
        self.assertEqual(v['pontus']['destroy_or_outlast'],['romans_brutii'])
        self.assertEqual(v['scythia']['required_leader_traits'],['ConqueredRome'])
        self.assertNotIn('CharacterIsLocal',v['pontus']['script_conditions'])
        self.assertNotIn('¬',v['pontus']['effects_description'])

    def test_conflicting_faction_assignment_is_refused(self):
        conflict=TRAITS+'\nTrigger bad\nWhenToTest BecomesFactionLeader\nCondition FactionType pontus\nAffects ArverniVictoryConditions 1 Chance 100\n'
        with self.assertRaisesRegex(ValueError,'Conflicting'):extract(conflict,TEXT,SCRIPT)

    def test_missing_localization_and_wrong_script_binding_are_refused(self):
        with self.assertRaisesRegex(ValueError,'Missing localized'):extract(TRAITS,TEXT.replace('{saka_desc}','{other}'),SCRIPT)
        with self.assertRaisesRegex(ValueError,'Ambiguous script'):extract(TRAITS,TEXT,SCRIPT.replace('victory pontus','victory scythia'))

    def test_frozen_objectives_cannot_silently_change(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);data=root/'data';data.mkdir()
            p=data/'campaign-objectives.json';p.write_text(json.dumps({'by_faction':extract(TRAITS,TEXT,SCRIPT)}))
            pin=hashlib.sha256(p.read_bytes()).hexdigest()
            client=SimpleNamespace(record={'model_data':str(root),'campaign_objectives_sha256':pin})
            c=CampaignController(client,root/'controller',turn_seconds=60)
            self.assertEqual(c.objectives['pontus']['trait'],'SakaVictoryConditions')
            p.write_text(p.read_text()+' ')
            with self.assertRaisesRegex(RuntimeError,'changed'):CampaignController(client,root/'other',turn_seconds=60)
