import json
import unittest

from eb_ai.campaign.view import model_view,_faction_clause


def report():
    return {'mode':'full-turn','faction':0,'turn':3,'money':5000,
        'cities':[{'id':0,'name':'Antiocheia','governor':None,'under_siege':False,
                   'buildings':[{'type':'market','level':2,'health_raw':100,'original_faction_id':0},
                                {'type':'smith','level':0,'health_raw':60,'original_faction_id':20}],
                   'tax_level_raw':1,'tax':{'current_level':1,'options':[{'level':0,'name':'low','enabled':True},
                        {'level':1,'name':'normal','enabled':True},{'level':2,'name':'high','enabled':False}]}}],
        'advisor':[{'priority':1,'finding':'raise tax','actions':['tax-aaaaaaaaaaaaaaaa']}],
        'actions':[{'id':'build-1111111111111111','description':'build market in Antiocheia','city':'Antiocheia','cost':800,'soldiers':None,'turns':3},
                   {'id':'tax-aaaaaaaaaaaaaaaa','description':'Set Antiocheia tax to low','policy':'tax','city_id':0,'city':'Antiocheia'},
                   {'id':'disband-2222222222222222','description':'Disband peltastai (160 soldiers) from army 0','cost':0,'army':0,
                    'unit':'peltastai','soldiers':160,'base_upkeep':305,'upkeep_scope':'S'*70},
                   {'id':'disband-3333333333333333','description':'Disband toxotai (120 soldiers) from army 0','cost':0,'army':0,
                    'unit':'toxotai','soldiers':120,'base_upkeep':142,'upkeep_scope':'S'*70},
                   {'id':'end_turn','description':'Complete this faction turn'}]}


class CampaignViewTests(unittest.TestCase):
    def test_every_offered_action_is_listed_once_with_a_short_id_that_maps_back(self):
        view,back=model_view(report())
        lines=[l for ls in view['actions'].values() for l in ls]
        self.assertEqual(len(lines),5)
        self.assertEqual(sorted(back.values()),sorted(a['id'] for a in report()['actions']))
        self.assertEqual({l.split(' ',1)[0] for l in lines},set(back))
        self.assertEqual(back['end_turn'],'end_turn')

    def test_references_to_action_ids_use_the_short_ids(self):
        view,back=model_view(report())
        short=view['advisor'][0]['actions'][0]
        self.assertEqual(back[short],'tax-aaaaaaaaaaaaaaaa')

    def test_unit_reference_uses_documented_compact_edu_labels(self):
        data=report()
        data['unit_type_reference']={'peltastai':{'category':'infantry','class':'light',
            'attributes':'sea_faring, hide_forest','stat_pri':'1, 2, no, 0, 0, melee, simple, piercing, spear, 0 ,0.1',
            'stat_pri_armour':'1, 2, 3, flesh','stat_mental':'7, normal, untrained','base_costs':{'recruit_turns':1,'recruitment':300,'upkeep':100}}}
        view,_=model_view(data)
        line=view['unit_type_reference']['u1']
        self.assertIn('| infantry | light | attr sea_faring,hide_forest | p 1,2,no,0,0,melee,simple,piercing,spear,0,0.1 | a 1,2,3,flesh | m 7,normal,untrained | costs ',line)

    def test_previous_outcomes_do_not_leak_raw_wire_action_ids_to_the_model(self):
        data=report()
        data['previous_outcomes']=[
            {'action_id':'attack-d339112407827ad6','kind':'attack','name':'Margorix',
             'battle_objective':{'action_id':'attack-d339112407827ad6','goal':'decisive_win','reason':'take Ratae'},
             'result':{'ok':True,'reason':'native owned-settlement order issued','request':'abc','faction_before':0,
                       'turn_before':3,'thread':1,'serial':2,'actor_balance':5000,'actor_balance_after':5000},
             'characters_after':[{'name':'Margorix','x':1,'y':2}]},
            {'action_id':'tax-97748ea9a4efb322','kind':'tax',
             'result':{'ok':True,'reason':'actions: attack-d339112407827ad6 is not one of the offered action_ids'}}]
        view,_=model_view(data)
        import json
        text=json.dumps(view)
        self.assertNotIn('d339112407827ad6',text)
        self.assertNotIn('97748ea9a4efb322',text)
        self.assertNotIn('"action_id"',text)
        self.assertEqual([o['kind'] for o in view['previous_outcomes']],['attack','tax'])
        self.assertIn('attack',view['previous_outcomes'][1]['result']['reason'])
        self.assertIn('Margorix',view['previous_outcomes'][0]['name'])
        self.assertNotIn('characters_after',view['previous_outcomes'][0])
        result=view['previous_outcomes'][0]['result']
        self.assertNotIn('request',result);self.assertNotIn('actor_balance',result)
        self.assertEqual(result['reason'],'native owned-settlement order issued')

    def test_lines_drop_nulls_free_costs_and_values_the_description_states(self):
        view,_=model_view(report())
        self.assertIn('b1 market 800 3t',view['actions']['Antiocheia'])
        self.assertIn('t1 low',view['actions']['Antiocheia'])
        disband=[l for l in view['actions']['faction'] if l.startswith('x1 ')][0]
        self.assertEqual(disband,'x1 army 0 peltastai 160men upkeep 305')
        self.assertEqual(view['action_notes']['x (disband)'],{'upkeep_scope':'S'*70})

    def test_cities_are_compact_but_keep_damage_origin_and_tax_choices(self):
        city=model_view(report())[0]['cities'][0]
        self.assertEqual(city['buildings'],'market 2, smith 0 health 60% (built by faction 20)')
        self.assertEqual(city['tax'],'normal; can set low')
        self.assertNotIn('governor',city);self.assertNotIn('under_siege',city)

    def test_money_and_order_are_one_line_each(self):
        data=report();data['cities'][0].update({'economy':{'population':900,'last_population':900,'public_order_percent':120},
            'ledger_lines':[100,400,0,250,0,0,0,30,20, 50,600,800,0,0,60,0,0],'order_lines':[4,2,0,0,0,0,0,0,0,0, 3,0,6]+[0]*12,
            'trade_partners':[{'region':3,'settlement':'Tarsos','value':250}],
            'build_not_available_now':[{'type':'academic','level':0,'cost':3200}],'recruit_not_available_now':['triere']})
        city=model_view(data)[0]['cities'][0]
        self.assertEqual(city['money'],'income farms 100, taxes 400, trade 250 (Tarsos 250), buildings 30, admin 20; costs wages 50, upkeep 600, corruption 60; net 90 a turn; this turn once: construction -800')
        self.assertEqual(city['public_order'],'120%: +garrison 20 +law_buildings 10 -squalor 15 -culture 30')
        self.assertEqual(city['economy'],{'population':900})
        self.assertEqual((city['build_not_available_now'],city['recruit_not_available_now']),('academic 0 3200','triere'))

    def test_faction_clauses(self):
        self.assertEqual(_faction_clause('law_bonus bonus 1 requires factions { macedon, romans_julii, }','romans_julii'),'law_bonus bonus 1')
        self.assertIsNone(_faction_clause('law_bonus bonus 1 requires factions { macedon, }','romans_julii'))
        self.assertEqual(_faction_clause('requires factions { romans_julii, } and building_present market','romans_julii'),
                         'requires building_present market')

    def test_view_is_much_smaller_than_the_report(self):
        data=report();data['actions']*=1
        view,_=model_view(data)
        self.assertLess(len(json.dumps(view)),len(json.dumps(data)))

    def test_pristine_level_zero_buildings_are_omitted_and_targets_are_pairs(self):
        data=report()
        data['cities'][0]['buildings'].append({'type':'healing','level':0,'health_raw':100,'original_faction_id':0})
        data['garrison_march_catalog']=[{'city_id':0,'city':'Antiocheia','unit_count':2,
            'movable_unit_indices':[1],'targets':[{'x':5,'y':6},{'x':7,'y':8}]}]
        view,_=model_view(data)
        self.assertEqual(view['cities'][0]['buildings'],'market 2, smith 0 health 60% (built by faction 20)')
        self.assertEqual(view['garrison_march_catalog'][0]['targets'],[[5,6],[7,8]])

    def test_unit_codes_replace_repeated_unit_names_and_keep_definition_order(self):
        data=report()
        data['unit_type_reference']={
            'peltastai':{'category':'infantry','base_costs':{'cost':300,'upkeep':100}},
            'toxotai':{'category':'infantry','base_costs':{'cost':200,'upkeep':80}},
        }
        view,_=model_view(data)
        self.assertEqual(list(view['unit_type_reference'].keys()),['u1','u2'])
        self.assertTrue(view['unit_type_reference']['u1'].startswith('peltastai | '))
        self.assertTrue(view['unit_type_reference']['u2'].startswith('toxotai | '))
        disband=[l for l in view['actions']['faction'] if l.startswith('x1 ')][0]
        self.assertEqual(disband,'x1 army 0 u1 160men upkeep 305')
        disband=[l for l in view['actions']['faction'] if l.startswith('x2 ')][0]
        self.assertEqual(disband,'x2 army 0 u2 120men upkeep 142')

    def test_unit_and_wire_short_ids_map_back_to_offered_native_ids(self):
        from eb_ai.campaign.general import resolve_wire_actions,CampaignWirePlan,validate_actions
        data=report()
        data['actions']=[
            {'id':'build-1111111111111111','description':'build market in Antiocheia','city':'Antiocheia','cost':800,'turns':3},
            {'id':'attack-2222222222222222','description':'Attack army','cost':0},
            {'id':'end_turn','description':'Complete this faction turn'}]
        view,back=model_view(data)
        wire=CampaignWirePlan.model_validate_json('{"intent":"i","note":"n","orders":["b1","a1","end_turn"],'
            '"battle_objectives":[{"action_id":"a1","goal":"decisive_win","max_losses_pct":30,"reason":"r"}]}')
        plan=resolve_wire_actions(wire,back)
        self.assertEqual(plan.actions,['build-1111111111111111','attack-2222222222222222','end_turn'])
        self.assertEqual(plan.order_sequence[0],{'kind':'action','action_id':'build-1111111111111111'})
        self.assertEqual(plan.battle_objectives[0]['action_id'],'attack-2222222222222222')
        validate_actions(plan,{**data,'money':1000})

    def test_order_mapping_slip_is_normalized_before_validation(self):
        from eb_ai.campaign.general import normalize_wire_payload
        payload,notes=normalize_wire_payload({'intent':'i','note':'n',
            'orders':[{'t2':'high'},'b5',{'kind':'character_march','character_id':1,'target_x':2,'target_y':3}]})
        self.assertEqual(payload['orders'],['t2','b5',{'kind':'character_march','character_id':1,'target_x':2,'target_y':3}])
        self.assertEqual(len(notes),1)

    def test_malformed_order_object_is_dropped_with_feedback(self):
        from eb_ai.campaign.general import normalize_wire_payload
        payload,notes=normalize_wire_payload({'intent':'i','note':'n',
            'orders':['b5',{'kind':'garrison_march','city_id':0,'target_x':94,'target_y':187},'end_turn']})
        self.assertEqual(payload['orders'],['b5','end_turn'])
        self.assertEqual(len(notes),1)
        self.assertIn('ignored invalid order',notes[0])
        self.assertIn('garrison_march',notes[0])

    def test_invalid_city_policies_are_dropped_with_feedback(self):
        from eb_ai.campaign.general import normalize_wire_payload
        payload,notes=normalize_wire_payload({'intent':'i','note':'n','orders':['end_turn'],
            'city_policies':{'tax':'high','min_public_order':80,'build_priorities':['market'],'build_budget_per_turn':2500}})
        self.assertNotIn('city_policies',payload)
        self.assertEqual(payload['orders'],['end_turn'])
        self.assertEqual(len(notes),1)
        self.assertIn('city_policies: ignored invalid city_policies',notes[0])

    def test_overlong_order_list_above_wire_cap_is_trimmed_with_feedback_keeping_end_turn(self):
        from eb_ai.campaign.general import normalize_wire_payload,CampaignWirePlan,MAX_ORDERS
        raw_orders=[f'b{i}' for i in range(1,34)]+['end_turn']
        payload,notes=normalize_wire_payload({'intent':'i','note':'n','orders':raw_orders})
        wire=CampaignWirePlan.model_validate(payload)
        plan=wire.resolved()
        self.assertEqual(len(plan.actions),MAX_ORDERS)
        self.assertEqual(plan.actions[-1],'end_turn')
        self.assertEqual(plan.actions[0],'b1')
        self.assertEqual(len(notes),14)
        self.assertTrue(all('over the 20-order limit' in n for n in notes))

    def test_copied_full_action_line_maps_leading_short_id(self):
        from eb_ai.campaign.general import resolve_wire_actions,CampaignWirePlan
        data=report()
        data['actions']=[
            {'id':'build-1111111111111111','description':'build market in Antiocheia','city':'Antiocheia','cost':800,'turns':3},
            {'id':'end_turn','description':'Complete this faction turn'}]
        _,back=model_view(data)
        wire=CampaignWirePlan.model_validate_json('{"intent":"i","note":"n","orders":["b1 market 800 3t","end_turn"]}')
        plan=resolve_wire_actions(wire,back)
        self.assertEqual(plan.actions,['build-1111111111111111','end_turn'])

    def test_prompt_wire_schema_makes_optional_fields_omittable(self):
        from eb_ai.campaign.general import wire_prompt_schema,CampaignWirePlan
        schema=wire_prompt_schema()
        self.assertEqual(set(schema['required']),{'intent','note','orders'})
        plan=CampaignWirePlan.model_validate_json('{"intent":"i","note":"n","orders":[{"kind":"action","action_id":"end_turn"}]}')
        self.assertEqual(plan.resolved().actions,['end_turn'])
        self.assertEqual(plan.resolved().battle_objectives,[]);self.assertIsNone(plan.resolved().city_policies)


    def test_mechanical_totals_and_sieges_are_precomputed_for_the_model(self):
        data=report()
        data['unit_type_reference']={'peltastai':{'category':'infantry','base_costs':{'cost':300,'upkeep':100}},
                                     'toxotai':{'category':'missile','base_costs':{'cost':200,'upkeep':80}}}
        data['armies']=[
            {'id':0,'location':{'kind':'city_garrison','city_id':0,'city':'Antiocheia','x':1,'y':2},
             'units':[{'index':0,'type':'peltastai','campaign_soldiers':160,'movement_points':60},
                      {'index':1,'type':'toxotai','campaign_soldiers':120,'movement_points':60}]},
            {'id':1,'location':{'kind':'field','x':9,'y':9},'commander':{'id':2,'name':'Gisgo'},
             'units':[{'index':0,'type':'peltastai','campaign_soldiers':150,'movement_points':80}],
             'siege':{'settlement':'Phraaspa','turns_besieged':3,'build_points_per_turn':69,
                      'built':{'ram':1,'ladders':2,'sappng point':0},'equipment_costs':{'ram':50,'ladders':15}}}]
        data['characters']=[{'id':2,'name':'Gisgo','role':'named_general','leading_units':1},
                            {'id':3,'name':'Spy','role':'spy','leading_units':0}]
        data['long_term_victory']={'required_settlements':['A','B'],'owned_required_settlements':['A']}
        view,_=model_view(data)
        garrison,field=view['armies']
        self.assertEqual((garrison['unit_count'],garrison['men'],garrison['base_upkeep']),(2,280,180))
        self.assertEqual((field['unit_count'],field['men'],field['base_upkeep']),(1,150,100))
        city=view['cities'][0]
        self.assertEqual((city['garrison_men'],city['garrison_base_upkeep']),(280,180))
        summary=view['military_summary']
        self.assertEqual((summary['field_armies'],summary['field_units'],summary['field_men'],summary['field_base_upkeep']),(1,1,150,100))
        self.assertEqual((summary['garrison_armies'],summary['garrison_men'],summary['garrison_base_upkeep'],summary['total_men'],summary['total_base_upkeep']),(1,280,180,430,280))
        self.assertEqual((summary['generals'],summary['field_generals'],summary['agents']),(1,0,{'spy':1}))
        self.assertEqual(summary['victory_required_not_owned'],1)
        self.assertEqual(summary['active_sieges'][0]['built'],{'ram':1,'ladders':2})
        self.assertEqual(summary['active_sieges'][0]['commander'],'Gisgo')

    def test_ancillary_and_diplomatic_history_are_compacted(self):
        data=report()
        data['actions'].append({'id':'ancillary-4444444444444444',
            'description':'Give brilliant_inventor (SiegeEngineering +30, Mining +20) from Mithridates to Agathokles','cost':0})
        data['private_diplomatic_history']=[
            {'id':f'human-7-sig-{i}','owner':0,'turn':200+i,'proposer':7,'peer':0,'terms':['Trade rights'],'choice':'accept',
             'native_state_verified':True,'human_diplomacy_answer':{'target':7,'signature':'3.0.-1.-1','choice':'accept','message':f'Deal {i}'}}
            for i in range(20)]
        view,_=model_view(data)
        self.assertIn('an1 brilliant_inventor Mithridates -> Agathokles',view['actions']['faction'])
        hist=view['private_diplomatic_history']
        self.assertEqual(len(hist),16)
        self.assertEqual(hist[-1]['turn'],219)
        self.assertEqual(hist[-1]['message'],'Deal 19')
        for key in ('id','owner','native_state_verified','human_diplomacy_answer'):
            self.assertNotIn(key,hist[-1])


class CharacterCompressionTests(unittest.TestCase):
    def test_character_default_zeros_and_redundant_fields_are_omitted(self):
        data=report()
        data['characters']=[{'id':2,'name':'Gisgo','role':'named_general','movement':80.0,'army_movement':80.0,
                             'route_points':0,'queued_route_segments':0,'native_order_type':0,
                             'movement_percent_left':100,'attributes':{'command':0,'influence':3,'management':0,'loyalty':0}},
                            {'id':3,'name':'Spy','role':'spy','movement':120.0,'army_movement':60.0,
                             'route_points':2,'queued_route_segments':1,'native_order_type':7,'movement_percent_left':40,
                             'attributes':{'command':0,'influence':0}}]
        view,_=model_view(data)
        a,b=view['characters']
        self.assertEqual(a['attributes'],{'influence':3})
        for key in ('route_points','queued_route_segments','native_order_type','movement_percent_left','army_movement'):
            self.assertNotIn(key,a)
        self.assertEqual(b['army_movement'],60.0)
        self.assertEqual((b['route_points'],b['queued_route_segments'],b['native_order_type'],b['movement_percent_left']),(2,1,7,40))
        self.assertNotIn('attributes',b)

    def test_unknown_settlement_owner_is_omitted_from_fog_strings(self):
        data=report()
        data['fog_of_war']={'known_settlements':[
            {'name':'Antiocheia','x':1,'y':2,'currently_visible':False,'current_owner':None,'last_seen_turn':None},
            {'name':'Pella','x':3,'y':4,'currently_visible':True,'current_owner':4,'last_seen_turn':5}]}
        view,_=model_view(data)
        self.assertEqual(view['fog_of_war']['known_settlements'],['Antiocheia 1,2 known','Pella 3,4 visible owner 4 last 5'])


class ViewCompressionTests(unittest.TestCase):
    def test_contacts_omit_unknown_military_intel_boilerplate_but_keep_known_units(self):
        data=report()
        data['visible_contacts']=[
            {'kind':'army','faction':2,'id':1,'x':4,'y':5,'military_intel':{'source':'cached native disclosure; full unit details only at level3','native_army_level':-1}},
            {'kind':'army','faction':2,'id':2,'x':6,'y':7,'military_intel':{'source':'x','native_army_level':3,'known_units':[{'type':'u1'}]}}]
        view,_=model_view(data)
        a,b=view['visible_contacts']
        self.assertNotIn('military_intel',a)
        self.assertEqual(b['military_intel'],{'native_army_level':3,'known_units':[{'type':'u1'}]})

    def test_settlement_queues_are_compact_strings_with_facts_preserved(self):
        data=report()
        data['cities'][0]['queues']={'construction':[{'type':'equestrian','operation_raw':1,'target_level':0,'original_quote_cost':1200,'quoted_total_turns':3}],
                                     'recruitment':[{'unit':'u16','kind':0,'original_quote_cost':810,'soldiers':240,'quoted_total_turns':1}]}
        view,_=model_view(data)
        self.assertEqual(view['cities'][0]['queues'],{'construction':['equestrian 1200 3t'],'recruitment':['u16 810 240men']})

    def test_diplomatic_history_keeps_terms_choices_and_short_messages_without_verbose_talk(self):
        data=report()
        long='word '*100
        data['private_diplomatic_history']=[{'turn':6,'proposer':4,'peer':7,'terms':[{'type':1,'side':0,'label':'Ceasefire'},{'type':6,'side':1,'amount':1000,'label':'Single payment'}],
            'choice':'reject','talk':{'envoy_influence':2,'offer':{'option':'ceasefire','message':long},
            'reply':{'choice':'counter','counter_option':'trade_rights','message':long},
            'final':{'choice':'accept','terms':[1,'payment|1|1000']}}}]
        view,_=model_view(data)
        entry=view['private_diplomatic_history'][0]
        self.assertEqual(entry['terms'],['Ceasefire','Single payment 1000 (other side)'])
        self.assertEqual(entry['talk']['option'],'ceasefire')
        self.assertEqual(entry['talk']['envoy_influence'],2)
        self.assertEqual(entry['talk']['reply']['choice'],'counter')
        self.assertEqual(entry['talk']['reply']['counter_option'],'trade_rights')
        self.assertEqual(len(entry['talk']['offer_message']),240)
        self.assertEqual(entry['talk']['final'],{'choice':'accept','terms':[1,'payment|1|1000']})

    def test_contact_strips_unknown_intel_with_empty_siblings_and_victory_trims_non_victory_traits(self):
        from eb_ai.campaign.ahead import PLANNING_AHEAD
        data=report()
        data['planning_ahead']=PLANNING_AHEAD
        data['visible_contacts']=[
            {'kind':'army','faction':2,'id':1,'x':4,'y':5,'siege_count':0,'region':143,
             'military_intel':{'source':'cached','native_army_level':-1,'unit_slots':None,'known_units':[]}}]
        data['long_term_victory']={'trait':'ArcheVictory','required_settlements':['A'],'owned_required_settlements':[],
            'runtime_leader_trait_observed':True,
            'current_leader_traits':{'phase':'observed','traits':{'ArcheVictory':{'level':1,'points':1},'NoiseTrait':{'level':5,'points':5}}}}
        data['private_diplomatic_history']=[
            {'turn':i,'proposer':4,'peer':0,'terms':['Ceasefire'],'choice':'accept','message':f'Long story {i}'}
            for i in range(10)]
        view,_=model_view(data)
        self.assertEqual(view['planning_ahead'],'next_turn')
        c=view['visible_contacts'][0]
        self.assertNotIn('military_intel',c);self.assertNotIn('siege_count',c);self.assertNotIn('region',c)
        self.assertEqual(view['long_term_victory']['current_leader_traits'],{'traits':{'ArcheVictory':{'level':1,'points':1}}})
        # Only the 4 most recent diplomatic history entries keep prose messages; older ones keep structured facts only.
        self.assertNotIn('message',view['private_diplomatic_history'][0])
        self.assertEqual(view['private_diplomatic_history'][-1]['message'],'Long story 9')
        # Slow-changing keys come strictly before volatile per-turn keys.
        keys=list(view.keys())
        self.assertLess(keys.index('long_term_victory'),keys.index('turn'))
        self.assertLess(keys.index('private_diplomatic_history'),keys.index('advisor'))


if __name__=='__main__':unittest.main()
