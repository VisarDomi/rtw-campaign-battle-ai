import unittest

from eb_ai.campaign.advisor import calendar,findings,targets,waypoint,terrain


def state():
    return {'faction':5,'turn':83,'money':100000,
        'cities':[{'name':'A','x':10,'y':10,'buildings':[{'type':'core_building','level':2}],'tax':{'current_level':2},
                   'economy':{'public_order_percent':70,'wages':500,'upkeep':1000},'queues':{'construction':[]},'build_catalog':[{}]},
                  {'name':'B','x':20,'y':10,'buildings':[{'type':'government','level':4}],'tax':{'current_level':1},
                   'economy':{'public_order_percent':120,'wages':500,'upkeep':1000},'queues':{'construction':[{'type':'market'}]},'build_catalog':[{}]}],
        'characters':[{'id':0,'name':'Hanno','role':'named_general','x':10,'y':10,'leading_units':0},
                      {'id':1,'name':'Gisgo','role':'named_general','x':12,'y':12,'leading_units':6,'order_idle':True,'moving':False}],
        'visible_contacts':[{'kind':'city','faction':20,'x':60,'y':12,'units':3,'under_siege':False}],
        'fog_of_war':{'width':80,'height':20,'terrain_runs':[[2,1600]],'known_settlements':[
            {'name':'A','x':10,'y':10,'currently_visible':True,'current_owner':5},
            {'name':'Far','x':60,'y':12,'currently_visible':True,'current_owner':20},
            {'name':'Near','x':25,'y':15,'currently_visible':False,'current_owner':None,'last_seen_owner':6,'last_seen_turn':80},
            {'name':'Mine','x':30,'y':5,'currently_visible':True,'current_owner':5}]}}


ACTIONS=[{'id':'build-gov','city':'A','description':'build government in A'},{'id':'build-core','city':'A','description':'build core_building in A'},
         {'id':'tax-low','city':'A','description':'Set A tax to low'},{'id':'tax-vh','city':'A','description':'Set A tax to very_high'}]


class AdvisorTests(unittest.TestCase):
    def test_calendar_follows_eb_four_turn_years(self):
        self.assertEqual(calendar(0)['label'],'spring 272 BC');self.assertEqual(calendar(83)['label'],'winter 252 BC')

    def test_findings_name_government_order_upgrade_money_and_idle_army(self):
        lines=findings(state(),ACTIONS);text=[(l['priority'],l['city'],l['finding'],l['actions']) for l in lines]
        self.assertIn((1,'A','No real government: almost nothing can be built here until one is.',['build-gov']),text)
        self.assertIn((1,'A','Public order 70%: riot risk. Lower the tax or add garrison before ending the turn. Lower tax gives: low about 120%, normal about 90%.',['tax-low']),text)
        self.assertIn((2,'A','Settlement upgrade (core_building) is offered: it unlocks the next tier.',['build-core']),text)
        self.assertTrue(any(l['finding'].startswith('Treasury 100000 is over three turns') for l in lines))
        self.assertTrue(any(l['finding']=='Gisgo leads 6 units and has no orders.' for l in lines))
        self.assertEqual([l['priority'] for l in lines],sorted(l['priority'] for l in lines))

    def test_no_field_army_is_flagged(self):
        s=state();s['characters'][1]['leading_units']=1
        self.assertTrue(any('no field army' in l['finding'] for l in findings(s,ACTIONS)))

    def test_targets_use_last_seen_owner_skip_own_and_give_reachable_waypoints(self):
        rows=targets(state(),{6:'Romans',20:'Eleutheroi'},required=('Near',))
        self.assertEqual([r['name'] for r in rows],['Near','Far'])
        near,far=rows
        self.assertEqual((near['owner'],near['owner_seen_turn'],near['required_for_victory']),('Romans',80,True))
        self.assertEqual((far['owner'],far['rebels'],far['garrison_units']),('Eleutheroi',True,3))
        # Within reach: a free tile next to the settlement, never the settlement tile itself.
        step=near['nearest_army']['march_toward'];self.assertNotEqual((step['x'],step['y']),(25,15))
        self.assertEqual(max(abs(step['x']-25),abs(step['y']-15)),1)
        step=far['nearest_army']['march_toward'];self.assertLessEqual(max(abs(step['x']-12),abs(step['y']-12)),30)

    def test_waypoint_stays_on_charted_land(self):
        vision={'width':40,'height':3,'terrain_runs':[[2,20],[1,20],[2,20],[1,20],[2,20],[1,20]]}
        cells=terrain(vision);step=waypoint((0,1),(39,1),vision,cells,reach=30)
        self.assertEqual(cells[step['y']*40+step['x']],2);self.assertLessEqual(step['x'],30)
        self.assertIsNone(waypoint((0,1),(39,1),{'width':40,'height':3},bytearray(120),reach=30))

    def test_a_target_across_water_gets_no_land_march(self):
        from eb_ai.campaign.advisor import land_reach
        # Two 10-wide land strips separated by water (columns 10-19): no land route from x=2 to x=25.
        row=[[2,10],[1,10],[2,10]]
        vision={'width':30,'height':5,'terrain_runs':row*5}
        cells=terrain(vision);reach=land_reach(cells,30,5,(2,2))
        self.assertIn(2*30+9,reach);self.assertNotIn(2*30+25,reach)
        state={'faction':1,'cities':[{'name':'Home','x':2,'y':1}],
               'characters':[{'id':4,'name':'Captain','role':'general_or_captain','leading_units':3,'x':2,'y':2}],
               'fog_of_war':{**vision,'known_settlements':[{'name':'Island','x':25,'y':2,'last_seen_owner':20,'last_seen_turn':1}]}}
        rows=targets(state,{20:'Eleutheroi'})
        army=rows[0]['nearest_army']
        self.assertNotIn('march_toward',army);self.assertIn('needs a fleet',army['land_route'])
        # Unexplored tiles count as passable: the faction does not know the sea is there.
        vision2={'width':30,'height':5,'terrain_runs':[[2,10],[0,10],[2,10]]*5}
        rows=targets({**state,'fog_of_war':{**vision2,'known_settlements':state['fog_of_war']['known_settlements']}},{20:'Eleutheroi'})
        self.assertIn('march_toward',rows[0]['nearest_army'])

    def test_waypoint_never_stops_on_impassable_land_or_a_river(self):
        # A 40x3 land strip whose columns 20-30 are impassable or river (type 3): the waypoint stops before them.
        row=[[2,20],[3,11],[2,9]]
        vision={'width':40,'height':3,'terrain_runs':row*3}
        cells=terrain(vision);step=waypoint((0,1),(39,1),vision,cells,reach=30)
        self.assertIsNotNone(step);self.assertEqual(cells[step['y']*40+step['x']],2);self.assertLess(step['x'],20)


if __name__=='__main__':
    unittest.main()


class CompactCatalogTests(unittest.TestCase):
    def test_only_unavailable_entries_stay_with_the_city(self):
        from eb_ai.campaign.controller import compact_catalogs
        state={'cities':[{'name':'A','build_catalog':[{'type':'market','level':2,'cost':800,'enabled':True,'validation':0},
            {'type':'core_building','level':3,'cost':6400,'enabled':False,'validation':4}],
            'recruit_catalog':[{'unit':'pikemen','cost':400,'enabled':True},{'unit':'cataphracts','cost':2000,'enabled':False}],'retrain_catalog':[]}]}
        compact_catalogs(state);city=state['cities'][0]
        self.assertNotIn('build_catalog',city);self.assertNotIn('retrain_catalog',city)
        self.assertEqual(city['build_not_available_now'],[{'type':'core_building','level':3,'cost':6400}])
        self.assertEqual(city['recruit_not_available_now'],['cataphracts'])


class TaxForecastTests(unittest.TestCase):
    def test_room_to_raise_tax_is_offered_only_when_order_stays_high(self):
        def city(order,tax):return {'name':'A','buildings':[{'type':'government','level':1}],'economy':{'public_order_percent':order},'tax':{'current_level':tax},'queues':{'construction':[1]}}
        offered=[{'id':'tax-high','city':'A','description':'Set A tax to high'}]
        rich=[l for l in findings({'cities':[city(125,1)]},offered) if 'leaves room' in l['finding']]
        self.assertEqual(rich[0]['actions'],['tax-high']);self.assertIn('about 105%',rich[0]['finding'])
        self.assertFalse([l for l in findings({'cities':[city(110,1)]},offered) if 'leaves room' in l['finding']])


class RepeatedActionTests(unittest.TestCase):
    def test_a_repeated_action_id_is_dropped_not_refused(self):
        from eb_ai.campaign.general import CampaignWirePlan
        plan=CampaignWirePlan.model_validate({'intent':'i','note':'n','orders':[{'kind':'action','action_id':'build-a'},
            {'kind':'action','action_id':'build-a'},{'kind':'action','action_id':'end_turn'}]}).resolved()
        self.assertEqual(plan.actions,['build-a','end_turn']);self.assertEqual(len(plan.order_sequence),2)


class DeficitTests(unittest.TestCase):
    def test_a_structural_deficit_is_flagged_with_turns_left(self):
        state={'cities':[],'money':20000,'economy_history':{'observed_between_turn_cash_change':-8000}}
        line=[l for l in findings(state,[]) if 'Treasury fell' in l['finding']][0]
        self.assertEqual(line['priority'],1);self.assertIn('about 2 turns',line['finding'])
        self.assertFalse([l for l in findings({**state,'money':200000},[]) if 'Treasury fell' in l['finding']])


class SpendingTests(unittest.TestCase):
    def test_a_large_treasury_gets_a_spend_budget_unless_in_deficit(self):
        city={'name':'A','buildings':[{'type':'government','level':1}],'economy':{'wages':500,'upkeep':500},'queues':{'construction':[1]}}
        line=[l for l in findings({'cities':[city],'money':10000},[]) if 'spend up to' in l['finding']][0]
        self.assertIn('spend up to 7000',line['finding'])
        self.assertFalse([l for l in findings({'cities':[city],'money':10000,'economy_history':{'observed_between_turn_cash_change':-100}},[]) if 'spend up to' in l['finding']])

class SiegeToolTests(unittest.TestCase):
    def test_built_equipment_turns_into_an_assault_ready_finding(self):
        state={'armies':[{'id':1,'commander':{'name':'Samus'},'siege':{
            'settlement':'Phraaspa','turns_besieged':3,'build_points_per_turn':69,
            'built':{'ram':1,'ladders':1,'siege tower':0},'equipment_costs':{'ram':50,'ladders':15}}}]}
        offered=[{'id':'attack-1','description':'Attack Phraaspa with Samus: assault as soon as the engine allows, otherwise lay siege',
                  'siege_equipment_built':{'ram':1,'ladders':1}},
                 {'id':'siege_equipment-1','description':'Build ram for the siege of Phraaspa with Samus','already_built':1},
                 {'id':'siege_equipment-2','description':'Build ladders for the siege of Phraaspa with Samus','already_built':1}]
        lines=findings(state,offered)
        line=next(l for l in lines if 'attack can assault now' in l['finding'])
        self.assertEqual(line['priority'],1);self.assertEqual(line['actions'],['attack-1'])
        self.assertIn('ram, ladders built',line['finding'])
        self.assertFalse(any(l.get('actions')==['siege_equipment-1'] for l in lines))

    def test_no_equipment_yet_points_at_builds_before_an_assault(self):
        state={'armies':[{'id':1,'commander':{'name':'Samus'},'siege':{
            'settlement':'Phraaspa','turns_besieged':1,'build_points_per_turn':69,
            'built':{'ram':0,'ladders':0,'siege tower':0},'equipment_costs':{'ram':50}}}]}
        offered=[{'id':'siege_equipment-1','description':'Build ram for the siege of Phraaspa with Samus','already_built':0}]
        line=next(l for l in findings(state,offered) if 'no siege equipment built yet' in l['finding'])
        self.assertEqual(line['priority'],3);self.assertEqual(line['actions'],['siege_equipment-1'])

