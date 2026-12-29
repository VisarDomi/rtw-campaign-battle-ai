import unittest
from types import SimpleNamespace

from eb_ai.campaign.general import fit_to_treasury


class TreasuryFitTests(unittest.TestCase):
    def test_the_costliest_paid_orders_go_until_the_plan_fits(self):
        context={'money':1000,'actions':[{'id':'a','cost':600,'description':'temple'},{'id':'b','cost':500,'description':'walls'},
                                         {'id':'c','cost':300,'description':'farm'},{'id':'end_turn'}]}
        plan=SimpleNamespace(actions=['a','b','c','end_turn'],order_sequence=[{'kind':'action','action_id':k} for k in ('a','b','c','end_turn')])
        self.assertEqual(fit_to_treasury(plan,context),['over the treasury: temple'])
        self.assertEqual(plan.actions,['b','c','end_turn'])
        self.assertEqual([o['action_id'] for o in plan.order_sequence],['b','c','end_turn'])

    def test_a_plan_within_the_treasury_is_untouched(self):
        context={'money':1000,'actions':[{'id':'a','cost':600}]}
        plan=SimpleNamespace(actions=['a'],order_sequence=None)
        self.assertEqual(fit_to_treasury(plan,context),[])
        self.assertEqual(plan.actions,['a'])


if __name__=='__main__':unittest.main()


class TravelDropTests(unittest.TestCase):
    def test_an_out_of_range_travel_is_dropped_and_the_plan_kept(self):
        from eb_ai.campaign.general import CampaignPlan,CharacterMarch,validate_actions
        context={'money':100,'actions':[{'id':'build-1','cost':10,'description':'farm'},{'id':'end_turn'}],
                 'character_march_catalog':[{'character_id':4,'x':10,'y':10}],'character_march_bounds':{'width':300,'height':300}}
        far=CharacterMarch(character_id=4,target_x=80,target_y=10)
        plan=CampaignPlan(intent='i',note='n',actions=['build-1','end_turn'],character_marches=[far],
                          order_sequence=[{'kind':'character_march','character_id':4,'target_x':80,'target_y':10},
                                          {'kind':'action','action_id':'build-1'},{'kind':'action','action_id':'end_turn'}])
        validate_actions(plan,context)
        self.assertEqual(plan.character_marches,[]);self.assertEqual([o['kind'] for o in plan.order_sequence],['action','action'])
        self.assertTrue(any('1..32 tiles' in d for d in plan.dropped))

    def test_a_plan_of_only_invalid_travel_is_still_refused(self):
        from eb_ai.campaign.general import CampaignPlan,CharacterMarch,validate_actions
        context={'money':100,'actions':[],'character_march_catalog':[{'character_id':4,'x':10,'y':10}],'character_march_bounds':{'width':300,'height':300}}
        plan=CampaignPlan(intent='i',note='n',actions=[],character_marches=[CharacterMarch(character_id=4,target_x=80,target_y=10)])
        with self.assertRaises(ValueError):validate_actions(plan,context)
