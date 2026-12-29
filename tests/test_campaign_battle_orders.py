import unittest

from eb_ai.campaign.general import CampaignWirePlan,validate_actions,wire_schema


def context():
    return {'mode':'full-turn','faction':2,'turn':4,'money':1000,
            'characters':[{'id':5,'name':'Ariobarzanes'}],'cities':[{'id':0,'name':'Armavir'}],
            'actions':[{'id':'attack-aaaaaaaaaaaaaaaa','description':'Attack army'},{'id':'build-bbbbbbbbbbbbbbbb','cost':400},
                       {'id':'end_turn','description':'Complete this faction turn'}]}


def plan(**extra):
    data={'intent':'i','note':'n','orders':[{'kind':'action','action_id':'attack-aaaaaaaaaaaaaaaa'},{'kind':'action','action_id':'end_turn'}],
          'battle_objectives':[],'standing_orders':[],**extra}
    return CampaignWirePlan.model_validate(data).resolved()


class BattleOrderTests(unittest.TestCase):
    def test_objective_and_standing_orders_pass_through(self):
        result=plan(battle_objectives=[{'action_id':'attack-aaaaaaaaaaaaaaaa','goal':'kill_general','max_losses_pct':40,'reason':'their heir'}],
                    standing_orders=[{'target':'settlement','id':0,'goal':'hold','max_losses_pct':80},
                                     {'target':'army','id':5,'goal':'preserve_army','max_losses_pct':20}])
        validate_actions(result,context())
        self.assertEqual(result.battle_objectives[0]['goal'],'kill_general')
        self.assertEqual(len(result.standing_orders),2)

    def test_objective_must_belong_to_an_attack_of_this_plan(self):
        result=plan(battle_objectives=[{'action_id':'end_turn','goal':'decisive_win','max_losses_pct':30,'reason':'r'}])
        validate_actions(result,context())
        self.assertEqual(result.battle_objectives,[]);self.assertIn('not an attack',result.dropped[0])

    def test_standing_orders_only_for_own_armies_and_settlements(self):
        result=plan(standing_orders=[{'target':'army','id':9,'goal':'hold','max_losses_pct':50}])
        validate_actions(result,context())
        self.assertEqual(result.standing_orders,[]);self.assertIn('not one of yours',result.dropped[0])

    def test_standing_order_target_aliases_and_string_numbers_are_accepted(self):
        result=plan(standing_orders=[{'target':'city','id':'0','goal':'hold','max_losses_pct':'35'}])
        validate_actions(result,context())
        self.assertEqual(result.standing_orders[0]['target'],'settlement')
        self.assertEqual(result.standing_orders[0]['id'],0)
        self.assertEqual(result.dropped,[])

    def test_schema_requires_both_lists(self):
        schema=wire_schema(context())
        self.assertIn('battle_objectives',schema['required']);self.assertIn('standing_orders',schema['required'])


if __name__=='__main__':unittest.main()
