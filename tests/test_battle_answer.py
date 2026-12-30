import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from rome_ai.plan import GroupOrder,Lookahead,Plan,UnitGroup
from eb_ai.battle.battle_answer import BattleAnswer,compact_schema,current_plan,merge

LOOK=[{'in_s':t,'expect':'nothing new'} for t in (2,5,10)]


def group(name,units,**extra):
    return GroupOrder.model_validate({'name':name,'unit_ids':units,'task':'halt','lookahead':LOOK,**extra})


def current():
    return Plan(intent='hold',note='',groups=[group('left',[1,2]),group('right',[3,4],task='move',target_point=[10,0],
        positions=[[0,0],[5,0]]),group('reserve',[5])],unit_groups=[UnitGroup(name='enemy horse',units=[90])])


class MergeTests(unittest.TestCase):
    def test_kept_groups_carry_on_and_written_groups_replace(self):
        answer=BattleAnswer(intent='shift',note='n',keep=['left','right'],groups=[group('right',[3,4],task='attack',target_unit=90)])
        plan,notes=merge(current(),answer)
        self.assertEqual([g.name for g in plan.groups],['left','right'])
        self.assertEqual(plan.groups[1].task,'attack')
        self.assertEqual(notes,[])
        self.assertEqual(plan.unit_groups[0].name,'enemy horse')

    def test_groups_neither_kept_nor_written_are_dismissed(self):
        plan,_=merge(current(),BattleAnswer(intent='i',note='n',keep=['left']))
        self.assertEqual([g.name for g in plan.groups],['left'])

    def test_a_reassigned_unit_leaves_its_kept_group_with_its_point(self):
        answer=BattleAnswer(intent='i',note='n',keep=['right','reserve'],groups=[group('screen',[3,5])])
        plan,_=merge(current(),answer)
        right=next(g for g in plan.groups if g.name=='right')
        self.assertEqual(right.unit_ids,[4])
        self.assertEqual(right.positions,[[5,0]])
        self.assertNotIn('reserve',[g.name for g in plan.groups])

    def test_unknown_kept_names_are_reported_not_fatal(self):
        plan,notes=merge(current(),BattleAnswer(intent='i',note='n',keep=['left','centre']))
        self.assertEqual([g.name for g in plan.groups],['left'])
        self.assertIn('centre',notes[0])

    def test_first_plan_has_no_current_groups(self):
        plan,notes=merge(None,BattleAnswer(intent='i',note='n',keep=['x'],groups=[group('all',[1])]))
        self.assertEqual([g.name for g in plan.groups],['all']);self.assertEqual(len(notes),1)


class SchemaTests(unittest.TestCase):
    def test_only_truly_required_fields_are_required(self):
        schema=compact_schema()
        self.assertEqual(set(schema['required']),{'intent'})
        order=schema['$defs']['GroupOrder']
        self.assertEqual(set(order['required']),{'name','unit_ids','task'})
        self.assertFalse(order['additionalProperties'])
        self.assertNotIn('lookahead',order['properties'])
        self.assertNotIn('Lookahead',schema.get('$defs',{}))
        self.assertNotIn('"default":',json.dumps(schema))

    def test_group_without_lookahead_is_valid(self):
        answer=BattleAnswer.model_validate_json('{"intent":"i","note":"n","groups":[{"name":"g","unit_ids":[1],"task":"halt"}]}')
        self.assertEqual(answer.groups[0].lookahead,[])
        plan,notes=merge(None,answer)
        self.assertEqual(plan.groups[0].name,'g');self.assertEqual(notes,[])

    def test_reflex_halt_alias_and_missing_note_are_accepted(self):
        from rome_ai.plan import Reflex
        answer=BattleAnswer.model_validate_json('{"intent":"i","groups":[{"name":"g","unit_ids":[1],"task":"halt",'
            '"reflexes":[{"event":{"type":"near","within_m":50},"order":{"type":"halt"}}]}]}')
        self.assertEqual(answer.note,'')
        self.assertEqual(answer.groups[0].reflexes[0].order.type,'halt')
        from rome_ai.reflexes import ReflexEngine
        plan,_=merge(None,answer)
        engine=ReflexEngine(None)
        group=engine._override(plan.groups[0],answer.groups[0].reflexes[0],None,[])
        self.assertEqual(group.task,'halt')

    def test_attack_from_reflex_order_type_is_treated_as_attack(self):
        from eb_ai.battle.battle_answer import normalize_answer_payload
        payload,notes=normalize_answer_payload({'intent':'i','note':'n','groups':[{'name':'g','unit_ids':[1],'task':'halt',
            'reflexes':[{'event':{'type':'engaged'},'order':{'type':'attack_from','attack_from':'rear'}},
                        {'event':{'type':'near','within_m':30},'order':{'type':'teleport'}}]}]})
        self.assertEqual(payload['groups'][0]['reflexes'][0]['order']['type'],'attack')
        self.assertEqual(payload['groups'][0]['reflexes'][0]['order']['attack_from'],'rear')
        self.assertEqual(len(payload['groups'][0]['reflexes']),1)
        self.assertEqual(len(notes),2)
        answer=BattleAnswer.model_validate(payload)
        self.assertEqual(answer.groups[0].reflexes[0].order.type,'attack')
        self.assertEqual(answer.groups[0].reflexes[0].order.attack_from,'rear')

    def test_reflex_event_and_order_aliases_are_normalized(self):
        from eb_ai.battle.battle_answer import normalize_answer_payload
        payload,notes=normalize_answer_payload({'intent':'i','note':'n','groups':[{'name':'g','unit_ids':[1],'task':'halt',
            'reflexes':[{'event':{'type':'enemy_routed'},'order':{'type':'pursue'}},
                        {'event':{'type':'ally_routed'},'order':{'type':'retreat'}},
                        {'event':{'type':'routed: enemy general'},'order':{'type':'guard'}}]}]})
        refs=payload['groups'][0]['reflexes']
        self.assertEqual([(r['event']['type'],r['event'].get('side'),r['order']['type']) for r in refs],
            [('routed','enemy','attack'),('routed','ally','withdraw'),('routed','enemy','hold')])
        self.assertGreaterEqual(len(notes),6)
        answer=BattleAnswer.model_validate(payload)
        self.assertEqual(len(answer.groups[0].reflexes),3)

    def test_invalid_group_attack_from_becomes_front(self):
        from eb_ai.battle.battle_answer import normalize_answer_payload
        payload,notes=normalize_answer_payload({'intent':'i','groups':[{'name':'g','unit_ids':[1],'task':'attack',
            'target_unit':2,'attack_from':'flank'}]})
        self.assertEqual(payload['groups'][0]['attack_from'],'front')
        self.assertEqual(len(notes),1)
        answer=BattleAnswer.model_validate(payload)
        self.assertEqual(answer.groups[0].attack_from,'front')

    def test_lookahead_prose_is_dropped_and_non_null_reflexes_promoted(self):
        from eb_ai.battle.battle_answer import normalize_answer_payload
        payload,notes=normalize_answer_payload({'intent':'i','groups':[{'name':'g','unit_ids':[1],'task':'halt',
            'lookahead':[{'in_s':t,'expect':'x'} for t in (2,5,10,10,10)]}]})
        self.assertNotIn('lookahead',payload['groups'][0])
        self.assertTrue(any('dropped unused lookahead' in n for n in notes))
        answer=BattleAnswer.model_validate(payload)
        self.assertEqual(answer.groups[0].lookahead,[])

    def test_group_hold_task_becomes_halt(self):
        from eb_ai.battle.battle_answer import normalize_answer_payload
        payload,notes=normalize_answer_payload({'intent':'i','groups':[{'name':'g','unit_ids':[1],'task':'hold'}]})
        self.assertEqual(payload['groups'][0]['task'],'halt')
        self.assertEqual(len(notes),1)
        answer=BattleAnswer.model_validate(payload)
        self.assertEqual(answer.groups[0].task,'halt')

    def test_target_kind_group_name_and_bad_reflex_are_repaired(self):
        from eb_ai.battle.battle_answer import normalize_answer_payload
        payload,notes=normalize_answer_payload({'intent':'i','groups':[{'name':'g','unit_ids':[1],'task':'halt',
            'reflexes':[
              {'event':{'type':'near','within_m':50},'enemy_target':{'kind':'enemy_cavalry'},'order':{'type':'fall_back','distance_m':60}},
              {'event':{'type':'nonsense'},'order':{'type':'halt'}},
              {'event':{'type':'near','within_m':30},'enemy_target':{'kind':'groups','groups':'enemy horse'},'order':{'type':'hold'}},
            ]}]})
        # first and third reflexes are repaired, second is dropped
        self.assertEqual(len(payload['groups'][0]['reflexes']),2)
        self.assertEqual(payload['groups'][0]['reflexes'][0]['enemy_target'],{'kind':'groups','groups':['enemy_cavalry']})
        self.assertEqual(payload['groups'][0]['reflexes'][1]['enemy_target'],{'kind':'groups','groups':['enemy horse']})
        self.assertGreaterEqual(len(notes),3)
        answer=BattleAnswer.model_validate(payload)
        self.assertEqual(len(answer.groups[0].reflexes),2)
        self.assertEqual(answer.groups[0].reflexes[0].enemy_target.groups,['enemy_cavalry'])

    def test_invalid_optional_numeric_field_is_removed_not_fatal(self):
        from eb_ai.battle.battle_answer import normalize_answer_payload
        payload,notes=normalize_answer_payload({'intent':'i','groups':[{'name':'g','unit_ids':[1],'task':'attack','target_unit':2,
            'keep_range_m':']','engage_within_m':40}]})
        self.assertNotIn('keep_range_m',payload['groups'][0])
        self.assertEqual(payload['groups'][0]['engage_within_m'],40)
        self.assertTrue(any('keep_range_m' in n for n in notes))
        answer=BattleAnswer.model_validate(payload)
        self.assertIsNone(answer.groups[0].keep_range_m)
        self.assertEqual(answer.groups[0].engage_within_m,40)

    def test_verbose_fields_are_shortened_and_lookahead_reflexes_promoted_deduped(self):
        from eb_ai.battle.battle_answer import normalize_answer_payload
        reflex={'event':{'type':'near','within_m':50},'order':{'type':'fall_back','distance_m':80}}
        payload,notes=normalize_answer_payload({'intent':'i'*300,'note':'n'*200,'groups':[{'name':'g','unit_ids':[1],'task':'attack','target_unit':2,'reflexes':[reflex],
            'lookahead':[{'in_s':2,'expect':'dup','reflex':reflex},{'in_s':5,'expect':'keep','reflex':{'event':{'type':'near','within_m':30},'order':{'type':'halt'}}}]}]})
        self.assertEqual((len(payload['intent']),len(payload['note'])),(180,140))
        self.assertNotIn('lookahead',payload['groups'][0])
        self.assertEqual(len(payload['groups'][0]['reflexes']),2)
        self.assertEqual(payload['groups'][0]['reflexes'][1]['order']['type'],'halt')
        self.assertTrue(any('duplicating a reflex' in n for n in notes))
        self.assertTrue(any('promoted 1 reflex' in n for n in notes))

    def test_missing_intent_and_scalar_unit_ids_are_repaired(self):
        from eb_ai.battle.battle_answer import normalize_answer_payload
        payload,notes=normalize_answer_payload({'groups':[{'name':'center spears','unit_ids':131,'task':'halt'}],'note':None})
        self.assertEqual(payload['intent'],'')
        self.assertEqual(payload['note'],'')
        self.assertEqual(payload['groups'][0]['unit_ids'],[131])
        self.assertGreaterEqual(len(notes),2)
        answer=BattleAnswer.model_validate(payload)
        self.assertEqual(answer.groups[0].unit_ids,[131])

    def test_duplicate_unit_ids_across_groups_keep_last_group_and_drop_empty(self):
        from eb_ai.battle.battle_answer import normalize_answer_payload
        payload,notes=normalize_answer_payload({'intent':'i','note':'n','groups':[
            {'name':'column','unit_ids':[65,68,69],'task':'attack','target_unit':74},
            {'name':'town_push','unit_ids':[65,68,69,70],'task':'move','target_point':[32,28]},
            {'name':'extra','unit_ids':[70,71],'task':'halt'},
        ]})
        self.assertEqual([(g['name'],g['unit_ids']) for g in payload['groups']],
                         [('town_push',[65,68,69]),('extra',[70,71])])
        self.assertTrue(any('duplicate unit_ids' in n for n in notes))
        self.assertTrue(any('dropped empty group' in n for n in notes))
        answer=BattleAnswer.model_validate(payload)
        self.assertEqual(len(answer.groups),2)

    def test_minimal_answer_is_small(self):
        text=json.dumps({'intent':'i','note':'n','keep':['left','right','reserve']})
        plan,_=merge(current(),BattleAnswer.model_validate_json(text))
        self.assertEqual(len(plan.groups),3);self.assertLess(len(text),100)

    def test_malformed_coordinate_lists_are_dropped_instead_of_crashing_executor(self):
        from eb_ai.battle.battle_answer import normalize_answer_payload
        payload,notes=normalize_answer_payload({'intent':'move','note':'n','groups':[
            {'name':'skirmishers','unit_ids':[138],'task':'move','target_point':[19.0],'waypoints':[[10.0],[20.0,30.0]],
             'positions':[[1.0]],'reflexes':[{'event':{'type':'near','within_m':40},'order':{'type':'move','target_point':[5.0]}}]}]})
        g=payload['groups'][0]
        self.assertNotIn('target_point',g)
        self.assertEqual(g['waypoints'],[[20.0,30.0]])
        self.assertNotIn('positions',g)
        self.assertNotIn('target_point',g['reflexes'][0]['order'])
        self.assertGreaterEqual(len(notes),4)
        answer=BattleAnswer.model_validate(payload)
        self.assertIsNone(answer.groups[0].target_point)

    def test_null_keep_and_groups_are_repaired_to_empty_lists(self):
        from eb_ai.battle.battle_answer import normalize_answer_payload
        payload,notes=normalize_answer_payload({'intent':'hold','note':'','keep':None,'groups':None})
        self.assertEqual(payload['keep'],[])
        self.assertEqual(payload['groups'],[])
        self.assertGreaterEqual(len(notes),2)
        answer=BattleAnswer.model_validate(payload)
        self.assertEqual((answer.keep,answer.groups),([],[]))


class ReportTests(unittest.TestCase):
    def test_current_plan_is_read_from_a_report(self):
        report='STATE...\n\nYOUR CURRENT PLAN (in force for 9 s):\n'+current().model_dump_json(exclude_defaults=True,exclude={'note'})+'\nPREDICTED: x'
        self.assertEqual([g.name for g in current_plan(report).groups],['left','right','reserve'])
        self.assertIsNone(current_plan('first report'))


class GeneralTests(unittest.TestCase):
    def test_claude_general_answers_with_edits_and_codex_in_full(self):
        from eb_ai.battle import codex_general
        with tempfile.TemporaryDirectory() as root,mock.patch.object(codex_general,'binary',return_value='/bin/true'):
            claude=codex_general.CodexGeneral(model='claude-haiku-5-5',directory=Path(root)/'c')
            codex=codex_general.CodexGeneral(model='gpt-6-luna',directory=Path(root)/'x')
            self.assertEqual(claude.answer_format,'edit')
            self.assertIn('keep',json.loads(claude.schema.read_text())['properties'])
            self.assertEqual(codex.answer_format,'full')
            self.assertIn('groups',json.loads(codex.schema.read_text())['required'])

    def test_unit_groups_null_and_scalar_units_are_normalized(self):
        from eb_ai.battle.battle_answer import BattleAnswer,normalize_answer_payload
        payload={
            'intent':'Hold line and flank.',
            'keep':[],
            'groups':[],
            'unit_groups':[
                {'name':'enemy main','units':None},
                {'name':'enemy general','units':38},
                {'name':'enemy flank','units':[39,'bad',40]},
            ],
        }
        repaired,notes=normalize_answer_payload(payload)
        answer=BattleAnswer.model_validate(repaired)
        self.assertEqual([(g.name,g.units) for g in answer.unit_groups],
                         [('enemy main',[]),('enemy general',[38]),('enemy flank',[39,40])])
        self.assertTrue(any('enemy main' in n for n in notes))


if __name__=='__main__':
    unittest.main()
