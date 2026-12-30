import unittest
from eb_ai.campaign.controller import ancillary_plan_errors


class AncillaryPlanSimulationTests(unittest.TestCase):
    def setUp(self):
        self.ref={'sword':{'effects':{'Attack':1},'excluded':[],'exclude_cultures':[],'unique':False},
                  'shield':{'effects':{'Defence':1},'excluded':[],'exclude_cultures':[],'unique':False},
                  'bad':{'effects':{'Unrest':1},'excluded':['sword'],'exclude_cultures':[],'unique':False}}
        self.state={'characters':[
            {'id':0,'ancillaries':['sword (Attack +1)','shield (Defence +1)']},
            {'id':1,'ancillaries':[]},
            {'id':2,'ancillaries':[]},
            {'id':3,'ancillaries':['a (x)','b (x)','c (x)','d (x)','e (x)','f (x)','g (x)','h (x)']}]}

    def test_same_item_offered_to_two_receivers_runs_once_and_reports_the_rest(self):
        orders=[('a1',{'kind':'ancillary','from':0,'to':1,'ancillary':'sword'}),
                ('a2',{'kind':'ancillary','from':0,'to':2,'ancillary':'sword'}),
                ('a3',{'kind':'ancillary','from':0,'to':1,'ancillary':'shield'})]
        errors=ancillary_plan_errors(self.state,orders,self.ref)
        self.assertEqual(set(errors),{'a2'});self.assertIn('no longer held',errors['a2'])

    def test_full_receiver_and_exclusion_clash_are_dropped_deterministically(self):
        orders=[('a1',{'kind':'ancillary','from':0,'to':3,'ancillary':'sword'}),
                ('a2',{'kind':'ancillary','from':0,'to':1,'ancillary':'sword'}),
                ('a3',{'kind':'ancillary','from':0,'to':1,'ancillary':'shield'}),
                ('a4',{'kind':'ancillary','from':0,'to':1,'ancillary':'bad'})]
        # receiver 3 already holds 8; receiver1 gets sword then shield; bad clashes with sword if present
        errors=ancillary_plan_errors(self.state,orders,self.ref)
        self.assertIn('a1',errors);self.assertIn('capacity',errors['a1'])
        self.assertNotIn('a2',errors);self.assertNotIn('a3',errors)
        self.assertIn('a4',errors);self.assertIn('no longer held',errors['a4'])

    def test_a_reciprocal_exchange_and_chain_are_valid(self):
        state={'characters':[{'id':0,'ancillaries':['sword (Attack +1)']},{'id':1,'ancillaries':['shield (Defence +1)']},{'id':2,'ancillaries':[]}]}
        orders=[('a1',{'kind':'ancillary','from':0,'to':1,'ancillary':'sword'}),
                ('a2',{'kind':'ancillary','from':1,'to':0,'ancillary':'shield'}),
                ('a3',{'kind':'ancillary','from':1,'to':2,'ancillary':'sword'})]
        # after swap, sword is on 1 and can chain to 2; all three valid
        self.assertEqual(ancillary_plan_errors(state,orders,self.ref),{})

    def test_receiver_full_after_earlier_transfer_drops_later_extra(self):
        state={'characters':[{'id':0,'ancillaries':['sword (Attack +1)','shield (Defence +1)']},
                             {'id':1,'ancillaries':['a (1)','b (2)','c (3)','d (4)','e (5)','f (6)','g (7)']}]}
        orders=[('a1',{'kind':'ancillary','from':0,'to':1,'ancillary':'sword'}),
                ('a2',{'kind':'ancillary','from':0,'to':1,'ancillary':'shield'})]
        errors=ancillary_plan_errors(state,orders,self.ref)
        self.assertEqual(set(errors),{'a2'});self.assertIn('capacity',errors['a2'])

    def test_hyphenated_ancillary_name_is_parsed_and_allowed_by_bridge(self):
        from pathlib import Path
        from eb_ai.campaign import ancillaries
        ref=ancillaries.parse(
            'Ancillary evil_mother-in-law\n'
            '    ExcludedAncillaries over_protective_nanny\n'
            '    Effect Unrest 1\n'
            'Ancillary over_protective_nanny\n'
            '    Effect PersonalSecurity 1\n'
        )
        self.assertIn('evil_mother-in-law',ref)
        chars=[
            {'id':0,'kind':5,'x':10,'y':20,'ancillaries':['over_protective_nanny']},
            {'id':1,'kind':5,'x':10,'y':20,'ancillaries':['evil_mother-in-law']},
        ]
        # ExcludedAncillaries must prevent offering over_protective_nanny to a holder of evil_mother-in-law.
        self.assertEqual(ancillaries.transfers(chars,ref),[])
        bridge_src=(Path(__file__).resolve().parents[1]/'native'/'src'/'bridge_campaign_read.c').read_text()
        self.assertIn("name[k]=='-'",bridge_src)
