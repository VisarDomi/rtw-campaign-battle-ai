import unittest

from eb_ai.campaign.ahead import major_event,heavy_losses,translate,usable


class AheadTests(unittest.TestCase):
    def test_orders_map_by_description_and_unoffered_ones_drop(self):
        old=[{'id':'build-1','description':'build market in Susa'},{'id':'tax-1','description':'Set Susa tax to high'}]
        state={'actions':[{'id':'build-9','description':'build market in Susa'},{'id':'end_turn','description':'Complete this faction turn'}],
               'garrison_march_catalog':[{'city_id':3,'targets':[{'x':5,'y':6}],'movable_unit_indices':[0,1]}],
               'character_march_catalog':[{'character_id':7,'x':10,'y':10}]}
        orders,dropped=translate([{'kind':'action','action_id':'build-1'},{'kind':'action','action_id':'tax-1'},
            {'kind':'garrison_march','city_id':3,'unit_indices':[1],'target_x':5,'target_y':6,'allow_empty_city':False},
            {'kind':'character_march','character_id':7,'target_x':50,'target_y':10},
            {'kind':'action','action_id':'end_turn'}],old,state)
        self.assertEqual([o.get('action_id') for o in orders],['build-9',None,'end_turn'])
        self.assertEqual(len(dropped),2)
        self.assertTrue(usable(orders,dropped))  # up to half may be dropped
        self.assertFalse(usable(orders[:1],dropped))

    def test_major_events_and_heavy_losses_discard(self):
        self.assertIsNone(major_event({'available':True,'settlements_lost':[],'field_armies_before':2,'field_armies_now':2}))
        self.assertIn('lost',major_event({'available':True,'settlements_lost':['Susa']}))
        self.assertIsNone(major_event({'available':True,'field_armies_before':2,'field_armies_now':1}))
        self.assertIsNone(major_event({'available':True,'new_enemy_armies_within_8_tiles_of_own_cities':[{'distance_tiles':6,'nearest_own_city':'Susa'}]}))
        self.assertIn('Susa',major_event({'available':True,'new_enemy_armies_within_8_tiles_of_own_cities':[{'distance_tiles':2,'nearest_own_city':'Susa'}]}))
        self.assertTrue(heavy_losses({'own_soldiers_change':-1200},4000))
        self.assertFalse(heavy_losses({'own_soldiers_change':-100},4000))


    def test_identical_descriptions_map_in_order(self):
        old=[{'id':'x-1','description':'Disband peltastai from army 2'},{'id':'x-2','description':'Disband peltastai from army 2'}]
        state={'actions':[{'id':'x-8','description':'Disband peltastai from army 2'},{'id':'x-9','description':'Disband peltastai from army 2'}]}
        orders,dropped=translate([{'kind':'action','action_id':'x-1'},{'kind':'action','action_id':'x-2'}],old,state)
        self.assertEqual([o['action_id'] for o in orders],['x-8','x-9']);self.assertEqual(dropped,[])


    def test_orders_follow_native_identities_not_list_positions(self):
        # The same unit in the same army keeps its hashed id though its description (soldiers, army number) changed.
        old=[{'id':'disband-aa','description':'Disband axemen (160 soldiers) from army 0'}]
        old_state={'garrison_march_catalog':[{'city_id':2,'city':'Susa','unit_count':4,'targets':[],'movable_unit_indices':[0,1,2,3]},
                                             {'city_id':3,'city':'Ekbatana','unit_count':3,'targets':[],'movable_unit_indices':[0,1,2]}],
                   'character_march_catalog':[{'character_id':5,'name':'Seleukos','x':10,'y':10},{'character_id':6,'name':'Antiochos','x':40,'y':40}]}
        # Susa was lost: Ekbatana moved to position 2 and Antiochos to 5; positions 3 and 6 are gone.
        state={'actions':[{'id':'disband-aa','description':'Disband axemen (150 soldiers) from army 1'}],
               'garrison_march_catalog':[{'city_id':2,'city':'Ekbatana','unit_count':3,'targets':[{'x':5,'y':6}],'movable_unit_indices':[0,1,2]}],
               'character_march_catalog':[{'character_id':5,'name':'Antiochos','x':40,'y':40}]}
        orders,dropped=translate([{'kind':'action','action_id':'disband-aa'},
            {'kind':'garrison_march','city_id':2,'unit_indices':[0],'target_x':5,'target_y':6,'allow_empty_city':False},
            {'kind':'garrison_march','city_id':3,'unit_indices':[0],'target_x':5,'target_y':6,'allow_empty_city':False},
            {'kind':'character_march','character_id':5,'target_x':12,'target_y':10},
            {'kind':'character_march','character_id':6,'target_x':42,'target_y':40}],old,state,old_state)
        self.assertEqual(orders,[{'kind':'action','action_id':'disband-aa'},
            {'kind':'garrison_march','city_id':2,'unit_indices':[0],'target_x':5,'target_y':6,'allow_empty_city':False},
            {'kind':'character_march','character_id':5,'target_x':42,'target_y':40}])
        self.assertEqual(dropped,['garrison march from Susa no longer offered as planned','march of Seleukos no longer possible as planned'])
        # A garrison that shrank since the plan: its unit positions no longer mean the same units.
        state['garrison_march_catalog'][0]['unit_count']=2
        orders,dropped=translate([{'kind':'garrison_march','city_id':3,'unit_indices':[0,1],'target_x':5,'target_y':6,'allow_empty_city':False}],[],state,old_state)
        self.assertEqual(orders,[]);self.assertEqual(len(dropped),1)


if __name__=='__main__':unittest.main()


class EventReplanTests(unittest.IsolatedAsyncioTestCase):
    def test_known_events_accept_the_replanned_plan(self):
        from eb_ai.campaign.ahead import accepts_known
        entry={'known_cities':{'Susa'},'attacked':True}
        digest={'available':True,'newly_besieged_own_settlements':['Susa']}
        self.assertTrue(accepts_known('newly besieged: Susa',digest,entry))
        self.assertFalse(accepts_known('newly besieged: Susa, Babylon',{'available':True,'newly_besieged_own_settlements':['Susa','Babylon']},entry))
        self.assertTrue(accepts_known('heavy losses since the plan was made',digest,entry))
        self.assertFalse(accepts_known('newly besieged: Susa',digest,{'known_cities':set()}))

    async def test_another_factions_siege_and_march_replan_the_victim(self):
        import asyncio,tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        from eb_ai.campaign.controller import CampaignController
        asked=[]
        class General:
            def __init__(self,**kw):self.directory=kw['directory']
            async def choose(self,state):asked.append(state);return None
            async def close(self):pass
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(SimpleNamespace(record={}),Path(d)/'c',turn_seconds=60)
            controller.plan_ahead=True;controller.factions={4:{'name':'macedon'}};controller.labels={'MACEDON':'Makedonia'}
            controller.army_leaders={4:{77}}
            done=asyncio.get_running_loop().create_future();done.set_result(None)
            controller.ahead={6:{'task':done,'general':General(directory=Path(d)),'state':{'actions':[]},'model':'m','effort':'e','directory':Path(d),
                'cities':[{'name':'Susa','x':10,'y':10},{'name':'Ekbatana','x':40,'y':40}],'events':[],'known_cities':set(),'attacked':False,'replans':0}}
            executed=[({'kind':'besiege','target':{'faction':6,'kind':'city','name':'Susa'}},{'ok':True,'invoked':True}),
                      ({'kind':'move','identity':77,'x':38,'y':41},{'ok':True,'invoked':True}),
                      ({'kind':'move','identity':99,'x':11,'y':11},{'ok':True,'invoked':True})]  # an agent: ignored
            with patch('eb_ai.campaign.controller.CampaignGeneral',General):
                controller.disturb({'faction':4},executed)
                await asyncio.sleep(0)
            entry=controller.ahead[6]
        self.assertEqual(entry['known_cities'],{'Susa','Ekbatana'});self.assertTrue(entry['attacked']);self.assertEqual(entry['replans'],1)
        self.assertEqual(asked[0]['since_this_plan_was_asked'],['Makedonia laid siege to your settlement Susa','an army of Makedonia moved next to your settlement Ekbatana'])


class LossBaselineTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_baseline_is_the_army_after_the_turns_own_battles(self):
        import asyncio,tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        from eb_ai.campaign.controller import CampaignController
        class General:
            def __init__(self,**kw):pass
            async def choose(self,state):return None
            async def close(self):pass
        state={'actions':[],'armies':[{'units':[{'campaign_soldiers':1000}]}],'cities':[]}
        result={'outcomes':[]}
        with tempfile.TemporaryDirectory() as d,patch('eb_ai.campaign.controller.CampaignGeneral',General):
            controller=CampaignController(SimpleNamespace(record={}),Path(d)/'c',turn_seconds=60)
            controller.start_ahead({'faction':3,'turn':4},state,'',result,'m','e',Path(d),0,700)
            self.assertEqual(controller.ahead[3]['soldiers'],700)
            controller.start_ahead({'faction':5,'turn':4},state,'',result,'m','e',Path(d),0)
            self.assertEqual(controller.ahead[5]['soldiers'],1000)
            await controller.close_ahead()


class AheadRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_refused_background_plan_is_asked_again_with_the_refusal(self):
        from eb_ai.campaign.controller import choose_ahead
        seen=[]
        class General:
            async def choose(self,state):
                seen.append(state.get('plan_validation_feedback'))
                if len(seen)==1:raise ValueError('Travel destination must be1..32 tiles from the observed character')
                return 'plan'
        self.assertEqual(await choose_ahead(General(),{'actions':[]}),'plan')
        self.assertEqual(seen,[None,'Travel destination must be1..32 tiles from the observed character'])


class PeekTests(unittest.IsolatedAsyncioTestCase):
    def controller(self,d):
        from pathlib import Path
        from types import SimpleNamespace
        from eb_ai.campaign.controller import CampaignController
        sent=[]
        class Client:
            record={'campaign_factions':'all'};campaign_state={'human_faction':0};peek_supported=True
            native_city_options_supported=True
            async def request(self,context,action,**kw):
                sent.append((context['faction'],action,kw));return {'ok':True}
        controller=CampaignController(Client(),Path(d)/'c',turn_seconds=60)
        controller.plan_ahead=True
        controller.factions={0:{'name':'romans_julii'},3:{'name':'saba'},4:{'name':'macedon'},9:{'name':'pontus'},20:{'name':'slave'}}
        return controller,sent

    async def test_a_peek_reads_through_the_current_turn_and_never_opens_a_panel(self):
        import tempfile
        from eb_ai.campaign.ahead import PeekUnavailable
        with tempfile.TemporaryDirectory() as d:
            controller,sent=self.controller(d)
            current={'faction':0,'turn':5,'serial':40}
            peek={'faction':4,'turn':5,'serial':40,'peek_via':current}
            await controller.rpc(peek,'cities')
            self.assertEqual(sent,[(0,'cities',{'peek_faction':4})])
            with self.assertRaises(PeekUnavailable):await controller.rpc(peek,'select_city',city=0)
            self.assertEqual(len(sent),1)

    async def test_every_model_faction_without_a_plan_gets_one_from_its_own_view(self):
        import asyncio,tempfile
        from unittest.mock import patch
        from eb_ai.campaign.ahead import PeekUnavailable
        asked=[];catalogued=[]
        class General:
            def __init__(self,**kw):pass
            async def choose(self,state):asked.append(state);return None
            async def close(self):pass
        with tempfile.TemporaryDirectory() as d:
            controller,sent=self.controller(d)
            controller.private_diplomatic_history=['own secret of faction 0']
            done=asyncio.get_running_loop().create_future();done.set_result(None)
            controller.ahead={9:{'task':done,'general':General()}}
            controller.results=[{'context':{'faction':3,'turn':5}}]
            async def catalog(context,outcomes,note,attempted):
                catalogued.append((context['faction'],context['peek_via']['faction'],list(controller.private_diplomatic_history)))
                if context['faction']==4:raise PeekUnavailable('select_city')
                return ({'faction':context['faction'],'turn':context['turn'],'money':100,'cities':[{'name':'Maryab','x':1,'y':1}],
                         'armies':[{'units':[{'campaign_soldiers':300}]}],'actions':[{'id':'end_turn'}]},{})
            controller.catalog=catalog
            with patch('eb_ai.campaign.controller.CampaignGeneral',General),patch.object(controller,'shape_state',lambda c,s,*a:(s,None)):
                started=await controller.peek_ahead({'faction':0,'turn':5,'serial':40})
                await asyncio.sleep(0)
            # Saba has played turn 5 already: its plan is for turn 6. Makedonia needs a panel: it plans at its turn.
            self.assertEqual([(s['faction'],s['for_turn']) for s in started],[(3,6)])
            self.assertEqual([c[:2] for c in catalogued],[(3,0),(4,0)])
            self.assertEqual(catalogued[0][2],[])  # never another faction's private diplomacy
            self.assertEqual(controller.private_diplomatic_history,['own secret of faction 0'])
            self.assertEqual(controller.peek_refused,{4:'select_city'})
            entry=controller.ahead[3]
            self.assertEqual((entry['for_turn'],entry['soldiers']),(6,300))
            self.assertIn('before it begins',asked[0]['planning_ahead'])
            await controller.close_ahead()


class ManualOptionTests(unittest.TestCase):
    def test_an_automated_city_is_judged_as_it_will_be_once_prepared(self):
        from eb_ai.campaign.controller import manual_options
        own={'build_automatic':True,'recruit_automatic':True,'build_queue':5,'recruit_queue':9,
             'build':[{'type':'farms2','cost':400,'validation':0,'enabled':False},{'type':'temple','cost':900,'validation':0,'enabled':False},
                      {'type':'walls','cost':100,'validation':3,'enabled':False}],
             'recruit':[{'unit':'hoplites','cost':300,'validation':0,'enabled':False}]}
        judged=manual_options(own,500)
        self.assertEqual([o['enabled'] for o in judged['build']],[True,False,False])
        self.assertEqual([o['enabled'] for o in judged['recruit']],[False])  # the recruit queue is full
        self.assertFalse(judged['build_automatic'])


class RecheckTests(unittest.TestCase):
    def test_a_plan_is_stale_when_its_own_view_shows_what_its_turn_would_discard(self):
        from eb_ai.campaign.ahead import stale_since_plan
        plan={'cities':[{'name':'Pella','x':10,'y':10,'under_siege':False},{'name':'Larisa','x':30,'y':30,'under_siege':False}],
              'visible_contacts':[{'kind':'army','faction':6,'x':12,'y':10}]}
        cities=[{'name':'Pella','x':10,'y':10,'under_siege':False},{'name':'Larisa','x':30,'y':30,'under_siege':False}]
        self.assertIsNone(stale_since_plan(plan,1000,cities,900,[{'kind':'army','faction':6,'x':11,'y':10}]))
        self.assertEqual(stale_since_plan(plan,1000,cities[:1],900,[]),'settlements lost: Larisa')
        besieged=[cities[0],{**cities[1],'under_siege':True}]
        self.assertEqual(stale_since_plan(plan,1000,besieged,900,[]),'newly besieged: Larisa')
        self.assertEqual(stale_since_plan(plan,1000,cities,900,[{'kind':'army','faction':20,'x':31,'y':29}]),'enemy army next to Larisa')
        self.assertEqual(stale_since_plan(plan,1000,cities,700,[]),'heavy losses since the plan was made')


class RecheckControllerTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_stale_plan_is_dropped_at_any_turn_and_at_most_twice(self):
        import asyncio,tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from eb_ai.campaign.controller import CampaignController
        class Client:
            peek_supported=True;campaign_state={};record={}
            async def request(self,context,action,**kw):
                if action=='cities':return {'ok':True,'cities':[{'name':'Pella','x':10,'y':10,'under_siege':True}]}
                if action=='armies':return {'ok':True,'armies':[{'units':[{'campaign_soldiers':1000}]}]}
                return {'ok':True,'targets':[]}
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(Client(),Path(d)/'c',turn_seconds=60);controller.plan_ahead=True
            async def plan():return None
            def entry(rechecks):
                return {'task':asyncio.ensure_future(plan()),'general':SimpleNamespace(close=lambda:plan()),'rechecks':rechecks,'soldiers':1000,
                        'state':{'cities':[{'name':'Pella','x':10,'y':10,'under_siege':False}],'visible_contacts':[]}}
            controller.ahead={4:entry(0),6:entry(2)}
            dropped=await controller.recheck_ahead({'faction':9,'turn':7,'serial':3})
            self.assertEqual(dropped,[{'faction':4,'reason':'newly besieged: Pella'}])
            self.assertEqual(set(controller.ahead),{6});self.assertEqual(controller.recheck_counts,{4:1})
            await controller.close_ahead()


class ThreatSummaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_request_rechecks_every_waiting_plan(self):
        import asyncio,tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from eb_ai.campaign.controller import CampaignController
        sent=[]
        class Client:
            peek_supported=True;peek_threats_supported=True;campaign_state={};record={}
            async def request(self,context,action,**kw):
                sent.append((action,kw))
                return {'ok':True,'factions':[
                    {'faction':4,'soldiers':1000,'cities':[{'name':'Pella','x':10,'y':10,'under_siege':False}],'armies_near':[{'kind':'army','faction':20,'x':11,'y':11}]},
                    {'faction':6,'soldiers':1000,'cities':[{'name':'Athenai','x':40,'y':40,'under_siege':False}],'armies_near':[]}]}
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(Client(),Path(d)/'c',turn_seconds=60);controller.plan_ahead=True
            async def plan():return None
            def entry(city):
                return {'task':asyncio.ensure_future(plan()),'general':SimpleNamespace(close=lambda:plan()),'soldiers':1000,
                        'state':{'cities':[{'name':city,'x':10 if city=='Pella' else 40,'y':10 if city=='Pella' else 40,'under_siege':False}],'visible_contacts':[]}}
            controller.ahead={4:entry('Pella'),6:entry('Athenai')}
            dropped=await controller.recheck_ahead({'faction':9,'turn':7,'serial':3})
            self.assertEqual(sent,[('peek_threats',{'mask':(1<<4)|(1<<6)})])
            self.assertEqual(dropped,[{'faction':4,'reason':'enemy army next to Pella'}])
            await controller.close_ahead()

    async def test_a_replan_that_already_knows_the_event_is_kept(self):
        import asyncio,tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from eb_ai.campaign.controller import CampaignController
        class Client:
            peek_supported=True;peek_threats_supported=True;campaign_state={};record={}
            async def request(self,context,action,**kw):
                return {'ok':True,'factions':[{'faction':15,'soldiers':1000,'cities':[{'name':'Korinthos','x':10,'y':10,'under_siege':False}],'armies_near':[]}]}
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(Client(),Path(d)/'c',turn_seconds=60);controller.plan_ahead=True
            async def plan():return None
            entry={'task':asyncio.ensure_future(plan()),'general':SimpleNamespace(close=lambda:plan()),'soldiers':1000,
                   'known_cities':{'Athenai'},'attacked':True,
                   'state':{'cities':[{'name':'Korinthos','x':10,'y':10},{'name':'Athenai','x':20,'y':20}],'visible_contacts':[]}}
            controller.ahead={15:entry}
            self.assertEqual(await controller.recheck_ahead({'faction':16,'turn':2,'serial':47}),[])
            self.assertIs(controller.ahead[15],entry)
            entry['known_cities']=set()
            self.assertEqual(await controller.recheck_ahead({'faction':16,'turn':2,'serial':47}),[{'faction':15,'reason':'settlements lost: Athenai'}])
            await controller.close_ahead()

    def test_recheck_known_reasons(self):
        from eb_ai.campaign.ahead import recheck_known
        entry={'known_cities':{'Pella','Larisa'},'attacked':False}
        self.assertTrue(recheck_known('settlements lost: Pella, Larisa',entry))
        self.assertFalse(recheck_known('settlements lost: Pella, Athenai',entry))
        self.assertTrue(recheck_known('enemy army next to Larisa',entry))
        self.assertFalse(recheck_known('heavy losses since the plan was made',entry))
        self.assertTrue(recheck_known('heavy losses since the plan was made',{**entry,'attacked':True}))


class StaleNamedTests(unittest.TestCase):
    def test_every_settlement_in_a_major_event_is_named(self):
        from eb_ai.campaign.ahead import stale_named
        plan={'cities':[{'name':'Asaak','x':10,'y':10},{'name':'Damaskos','x':40,'y':40},{'name':'Nisa','x':70,'y':70}],'visible_contacts':[]}
        now=[{'name':'Asaak','x':10,'y':10,'under_siege':True},{'name':'Damaskos','x':40,'y':40}]
        contacts=[{'kind':'army','faction':20,'x':41,'y':40}]
        self.assertEqual(stale_named(plan,now,contacts),{'Asaak','Damaskos','Nisa'})


class StartAheadAdvisorPruningTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_ahead_drops_executed_action_ids_from_advisor(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from eb_ai.campaign.controller import CampaignController
        with tempfile.TemporaryDirectory() as d:
            ctrl=CampaignController(SimpleNamespace(record={}),Path(d)/'c',turn_seconds=60)
            captured={}
            def fake_launch(faction,for_turn,ahead_state,*args,**kw):
                captured['state']=ahead_state
                return {}
            ctrl.launch_ahead=fake_launch
            state={
                'faction':3,'turn':61,'money':1000,'cities':[],'armies':[],
                'actions':[
                    {'id':'tax-1111111111111111','description':'Set Maryab tax to normal'},
                    {'id':'tax-2222222222222222','description':'Set Tamane tax to normal'},
                    {'id':'end_turn','description':'Complete this faction turn'},
                ],
                'advisor':[
                    {'priority':1,'finding':'General advice without actions'},
                    {'priority':3,'city':'Maryab','finding':'Raise tax','actions':['tax-1111111111111111']},
                    {'priority':3,'city':'Both','finding':'Raise taxes','actions':['tax-1111111111111111','tax-2222222222222222']},
                ],
            }
            result={'outcomes':[{'action_id':'tax-1111111111111111','result':{'ok':True}}]}
            ctrl.start_ahead({'faction':3,'turn':61},state,'note',result,'m','none',Path(d))
            adv=captured['state']['advisor']
            self.assertEqual(len(adv),2)
            self.assertEqual(adv[0]['finding'],'General advice without actions')
            self.assertEqual(adv[1]['actions'],['tax-2222222222222222'])
