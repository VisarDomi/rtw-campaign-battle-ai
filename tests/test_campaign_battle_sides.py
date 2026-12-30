import json
import tempfile
import unittest
from unittest.mock import AsyncMock
from pathlib import Path

from eb_ai.campaign.controller import CampaignController
from eb_ai.campaign.battle import objective


class BattleSidesTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.controller=object.__new__(CampaignController)
        self.controller.directory=Path(self.tmp.name)
        memory=Path(self.tmp.name)/'faction-4'/'memory.json';memory.parent.mkdir()
        memory.write_text(json.dumps({'standing_orders':{'settlement:2':{'target':'settlement','id':2,'goal':'preserve_army','max_losses_pct':30}}}))

    def tearDown(self):self.tmp.cleanup()

    def test_defender_standing_order_and_attack_objective(self):
        attack={'action_id':'attack-1','goal':'kill_general','max_losses_pct':40,'reason':'their heir'}
        sides=self.controller.battle_sides({'target':{'faction':4,'kind':'city','id':2,'x':1,'y':2}},attack)
        self.assertEqual(sides['defence']['goal'],'preserve_army');self.assertEqual(sides['attack']['goal'],'kill_general')
        self.assertEqual(objective(sides['defence'],{'goal':'hold'},'r').goal,'preserve_army')

    def test_rebels_defend_with_hold_and_unknown_targets_are_autoresolved(self):
        sides=self.controller.battle_sides({'target':{'faction':20,'kind':'army','id':9}},None)
        self.assertIsNone(sides['defence'])
        self.assertEqual(objective(sides['defence'],{'goal':'hold'},'r').goal,'hold')
        self.assertIsNone(self.controller.battle_sides({'target':{}},None))


    def test_standing_orders_follow_native_identity(self):
        from eb_ai.campaign.controller import current_standing
        standing={'army:3':{'target':'army','id':3,'goal':'preserve_army','identity':900},'army:4':{'target':'army','id':4,'goal':'hold','identity':901}}
        now=current_standing(standing,{'army:2':900,'settlement:0':500})  # character 900 moved to index 2; 901 is gone
        self.assertEqual(list(now),['army:2']);self.assertEqual(now['army:2']['id'],2)
        memory=Path(self.tmp.name)/'faction-5'/'memory.json';memory.parent.mkdir()
        memory.write_text(json.dumps({'standing_orders':now}))
        sides=self.controller.battle_sides({'target':{'faction':5,'kind':'army','id':7,'identity':900}},None)
        self.assertEqual(sides['defence']['goal'],'preserve_army')


class FaultTests(unittest.TestCase):
    def test_player_side_withdraws_and_the_other_side_returns_to_native_ai(self):
        import json as j
        from types import SimpleNamespace
        from eb_ai.campaign.battle import ObjectiveArena
        arena=object.__new__(ObjectiveArena)
        written=[]
        writer=SimpleNamespace(write=lambda data:written.append(j.loads(data)))
        arena.receipt={'fault':None,'battle_start':{'human_alliance':0}};arena.save=lambda:None
        arena.sessions=[SimpleNamespace(start=SimpleNamespace(ai_alliance=0),writer=writer),SimpleNamespace(start=SimpleNamespace(ai_alliance=1),writer=writer)]
        arena.last_units=[{'id':1,'alliance':0,'soldiers':40},{'id':2,'alliance':0,'soldiers':0},{'id':9,'alliance':1,'soldiers':50}]
        arena.fault('commander failed')
        self.assertEqual(written[0]['type'],'orders');self.assertEqual([o['unit'] for o in written[0]['orders']],[1])
        self.assertEqual(written[1],{'type':'control','take':False})
        self.assertEqual(arena.receipt['phase'],'failed')


    def test_bleed_elites_picks_the_costliest_enemy_units(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from eb_ai.campaign.battle import ObjectiveArena
        from eb_ai.battle.battle_objective import BattleObjective
        arena=object.__new__(ObjectiveArena);arena.receipt={}
        arena.generals=[SimpleNamespace(objective=BattleObjective(goal='bleed_elites')),SimpleNamespace(objective=BattleObjective(goal='hold'))]
        db={'cheap':{'stat_cost':'1, 300, 100'},'elite':{'stat_cost':'1, 2000, 500'},'mid':{'stat_cost':'1, 900, 200'},'top':{'stat_cost':'1, 3000, 600'}}
        units=[{'id':i,'alliance':1,'name':n,'soldiers':60} for i,n in enumerate(['cheap','elite','mid','top'])]+[{'id':9,'alliance':0,'name':'top','soldiers':60}]
        with patch('rome_ai.units_db.database',return_value=db):arena.pick_elites(units)
        self.assertEqual(arena.generals[0].objective.targets,[3,1,2]);self.assertIsNone(arena.generals[1].objective.targets)


    def test_brief_control_gaps_are_tolerated_but_a_lasting_loss_faults(self):
        import asyncio
        from eb_ai.campaign.battle import ObjectiveArena,UNCONTROLLED_LIMIT
        arena=object.__new__(ObjectiveArena)
        arena.receipt={'fault':None};arena.by_side={0:None};arena.had_control=True;arena.uncontrolled_states=0
        arena.last_units=[];arena.generals=[];arena.stage=5
        seen=[]
        async def base(msg):seen.append(arena.had_control)
        import eb_ai.battle.arena
        orig=eb_ai.battle.arena.Arena.message
        eb_ai.battle.arena.Arena.message=lambda self,msg:base(msg)
        try:
            def state(ok):return {'type':'state','units':[{'id':1,'alliance':0,'soldiers':50,'raw':{'model_controlled':ok}}]}
            asyncio.run(arena._message(state(False)))
            self.assertFalse(seen[-1])  # a gap: the base arena does not fault
            asyncio.run(arena._message(state(True)));arena.had_control=True
            for _ in range(UNCONTROLLED_LIMIT):asyncio.run(arena._message(state(False)))
            self.assertTrue(seen[-1])  # still lost after the limit: the base arena faults
        finally:eb_ai.battle.arena.Arena.message=orig


class RetreatTests(unittest.TestCase):
    def progress(self,budget=None):
        from eb_ai.battle.battle_objective import AttackProgress,BattleObjective
        return AttackProgress(BattleObjective(goal='decisive_win',max_losses_pct=budget))

    def test_progress_is_reported_and_the_judgement_left_to_the_commander(self):
        p=self.progress(30);p.update(0,1000,500,500,400)
        self.assertIn('no damage dealt yet',p.lines()[0]);self.assertIn('withdraw the whole army',p.lines()[0])
        p.update(300,1000,500,500,350)  # gate damage is damage dealt
        p.update(900,1000,500,500,350)
        self.assertIn('last damage dealt 600 s ago',p.lines()[0]);self.assertIn('gates 350/400 hp',p.lines()[0])
        p.update(1000,600,480,480,350)
        self.assertIn('over the 30%',p.lines()[0])
        self.assertFalse(hasattr(p,'due'))  # nothing here orders a retreat

    def test_conceding_side_stops_its_commander_and_withdraws(self):
        import json as j
        from types import SimpleNamespace
        from eb_ai.campaign.battle import ObjectiveArena
        written=[];paused=[]
        writer=SimpleNamespace(write=lambda data:written.append(j.loads(data)))
        arena=object.__new__(ObjectiveArena);arena.receipt={'fault':None,'battle_start':{'side_defenders':[0,1]}};arena.save=lambda:None
        session=SimpleNamespace(writer=writer,executor=object(),pause=lambda:paused.append(1),start=SimpleNamespace(buildings={}))
        arena.by_side={0:session,1:SimpleNamespace()};arena.progress={};arena.conceded={}
        arena.last_units=[{'id':1,'alliance':0,'soldiers':40,'raw':{'can_withdraw':True}},{'id':2,'alliance':0,'soldiers':30,'action':'routing'},
                          {'id':3,'alliance':0,'soldiers':30,'raw':{'can_withdraw':False}},{'id':9,'alliance':1,'soldiers':50}]
        arena.concede_attacker('wall bound')
        self.assertEqual(paused,[1]);self.assertIsNone(session.executor)
        self.assertEqual([o['unit'] for o in written[0]['orders']],[1]);self.assertEqual(written[0]['orders'][0]['cmd'],'withdraw')
        self.assertEqual(arena.receipt['retreats'][0]['side'],0)

    def test_campaign_battle_objective_has_no_time_limit_by_default(self):
        from eb_ai.campaign.battle import objective
        self.assertIsNone(objective(None,{'goal':'hold'},'r').time_limit_s)

    def test_private_preferences_turn_the_time_limit_off(self):
        from eb_ai.runtime.session import private_no_battle_time_limit
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'preferences.txt';p.write_text('A:1\nNO_CAMPAIGN_BATTLE_TIME_LIMIT:FALSE\nB:2\n',encoding='latin-1')
            private_no_battle_time_limit(p)
            self.assertEqual(p.read_text().splitlines(),['A:1','B:2','NO_CAMPAIGN_BATTLE_TIME_LIMIT:TRUE'])


    def test_private_preferences_set_the_campaign_map_speed(self):
        from eb_ai.runtime.session import private_campaign_map_speed
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'preferences.txt';p.write_text('A:1\nCAMPAIGN_MAP_GAME_SPEED:64\nB:2\n',encoding='latin-1')
            private_campaign_map_speed(p,255)
            self.assertEqual(p.read_text().splitlines(),['A:1','B:2','CAMPAIGN_MAP_GAME_SPEED:255'])
            with self.assertRaises(ValueError):private_campaign_map_speed(p,256)



class DeploymentPressTests(unittest.IsolatedAsyncioTestCase):
    async def test_field_battle_already_in_combat_skips_missing_deployment_button(self):
        from unittest.mock import patch
        from eb_ai.campaign.battle import ObjectiveArena
        arena=object.__new__(ObjectiveArena)
        arena.press=None;arena.speed=2;arena.receipt={};arena.pressed=set();arena.pressing={};arena.stage=5
        arena.save=lambda:None;arena.fault=lambda reason: (_ for _ in ()).throw(AssertionError(reason))
        calls=[]
        async def press(action,**kw):
            calls.append((action,kw));return {'invoked':True}
        arena.press=press
        with patch('asyncio.sleep',new=AsyncMock()):
            arena._press_until('end_deployment',limit=1)
            if arena.pressing.get('end_deployment'):await arena.pressing['end_deployment']
        self.assertIn('end_deployment',arena.pressed)
        self.assertTrue(arena.receipt.get('end_deployment_auto'))
        self.assertEqual([c[0] for c in calls],['battle_speed'])


class LoadingStallTests(unittest.IsolatedAsyncioTestCase):
    def test_heavy_town_load_with_two_timeouts_at_32s_is_not_a_stall_but_four_at_65s_is(self):
        import time
        from eb_ai.campaign.battle import ObjectiveArena
        now=time.time()
        arena=object.__new__(ObjectiveArena)
        arena.stage=2;arena.stage_changed_at=now-23
        arena.receipt={'started_at':now-32,'phase':'connecting','last_engine_status':{'stage':2},
            'presses':[{'action':'continue_delay','invoked':False,'timeout':True,'at':now-13},
                       {'action':'continue_delay','invoked':False,'timeout':True,'at':now}]}
        # Heavy fortified town map loads legitimately block stage-2 continue_delay for ~20-35 s.
        self.assertIsNone(arena.loading_stalled())
        arena.stage_changed_at=now-55
        arena.receipt={'started_at':now-65,'phase':'connecting','last_engine_status':{'stage':2},
            'presses':[{'action':'continue_delay','invoked':False,'timeout':True,'at':now-39},
                       {'action':'continue_delay','invoked':False,'timeout':True,'at':now-26},
                       {'action':'continue_delay','invoked':False,'timeout':True,'at':now-13},
                       {'action':'continue_delay','invoked':False,'timeout':True,'at':now}]}
        evidence=arena.loading_stalled()
        self.assertIsNotNone(evidence);self.assertEqual(evidence['stage'],2);self.assertEqual(evidence['consecutive_press_timeouts'],4)
        arena.receipt['battle_start']={'type':'battle_start'}
        self.assertIsNone(arena.loading_stalled())

    async def test_fight_raises_unexplained_stop_when_battle_loading_is_unresponsive(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock,patch
        from eb_ai.campaign.anomaly import UnexplainedStop
        arena=SimpleNamespace(loading_stalled=lambda:{'stage':2,'elapsed_seconds':45,'consecutive_press_timeouts':3})
        class FakeBattle:
            def __init__(self,*a,**kw):
                self.arena=arena;self.finished=lambda:False
            async def attach(self):pass
            async def detach(self):return {'phase':'connecting'}
        controller=object.__new__(CampaignController)
        controller.directory=Path(tempfile.mkdtemp());controller.pending_battle={'attack':None,'defence':None};controller.battles_fought=0
        controller.turn_timeout=None
        client=SimpleNamespace(record={},failure=None,request=AsyncMock(return_value={'ok':True}))
        controller.client=client
        with patch('eb_ai.campaign.battle.CampaignBattle',FakeBattle):
            with self.assertRaises(UnexplainedStop) as raised:
                await controller.fight({'faction':6,'turn':0})
        self.assertIn('battle loading',str(raised.exception))
        self.assertEqual(raised.exception.evidence['stage'],2)
        self.assertEqual(raised.exception.evidence['sides']['attack'],None)


class DynamicBattleSpeedTests(unittest.IsolatedAsyncioTestCase):
    async def test_dynamic_speed_ramps_to_6x_when_uncontested_and_drops_to_2x_on_contact(self):
        import asyncio
        from types import SimpleNamespace
        from eb_ai.campaign.battle import ObjectiveArena
        arena=object.__new__(ObjectiveArena)
        arena.speed=2;arena.current_speed=2;arena.stage=5;arena.pressed={'end_deployment'}
        arena.fast_since=None;arena.last_speed_change_t=-1e9;arena.last_total_men=None;arena.last_total_building_hp=None
        arena.speed_task=None;arena.quiet_withdraw_sides=set();arena.conceded={};arena.receipt={}
        arena.by_side={0:SimpleNamespace(plan=None,start=SimpleNamespace(buildings={}),pause=lambda:None,resume=lambda:None),
                       1:SimpleNamespace(plan=None,start=SimpleNamespace(buildings={}),pause=lambda:None,resume=lambda:None)}
        speeds=[]
        async def press(action,**kw):
            speeds.append((action,kw));return {'invoked':True}
        arena.press=press
        far_units=[{'id':1,'alliance':0,'soldiers':100,'x':0,'y':0,'action':'moving','on_field':True},
                   {'id':2,'alliance':1,'soldiers':100,'x':400,'y':0,'action':'moving','on_field':True}]
        arena._update_dynamic_speed({'t':10.0,'units':far_units})
        self.assertEqual(speeds,[])  # must hold for FAST_HOLD_S before ramping
        arena._update_dynamic_speed({'t':14.0,'units':far_units})
        if arena.speed_task:await arena.speed_task
        self.assertEqual(speeds,[('battle_speed',{'level':3})])
        self.assertEqual(arena.current_speed,3)
        # Closing inside DROP_OPEN_DIST_M drops back to 2x immediately
        close_units=[{'id':1,'alliance':0,'soldiers':100,'x':0,'y':0,'action':'moving','on_field':True},
                     {'id':2,'alliance':1,'soldiers':100,'x':150,'y':0,'action':'moving','on_field':True}]
        arena._update_dynamic_speed({'t':15.0,'units':close_units})
        if arena.speed_task:await arena.speed_task
        self.assertEqual(speeds[-1],('battle_speed',{'level':2}))
        self.assertEqual(arena.current_speed,2)
        # Prolonged dead-quiet standoff (>=80 m, zero combat/losses for 15 s) also ramps to 6x and drops at <65 m
        quiet_units=[{'id':1,'alliance':0,'soldiers':100,'x':0,'y':0,'action':'moving','on_field':True},
                     {'id':2,'alliance':1,'soldiers':100,'x':100,'y':0,'action':'moving','on_field':True}]
        arena._update_dynamic_speed({'t':20.0,'units':quiet_units})
        arena._update_dynamic_speed({'t':36.0,'units':quiet_units})
        if arena.speed_task:await arena.speed_task
        self.assertEqual(speeds[-1],('battle_speed',{'level':3}))
        self.assertEqual(arena.current_speed,3)
        near_units=[{'id':1,'alliance':0,'soldiers':100,'x':0,'y':0,'action':'moving','on_field':True},
                    {'id':2,'alliance':1,'soldiers':100,'x':60,'y':0,'action':'moving','on_field':True}]
        arena._update_dynamic_speed({'t':37.0,'units':near_units})
        if arena.speed_task:await arena.speed_task
        self.assertEqual(speeds[-1],('battle_speed',{'level':2}))
        self.assertEqual(arena.current_speed,2)

    async def test_full_army_withdrawal_pauses_commander_and_wakes_if_enemy_closes(self):
        from types import SimpleNamespace
        from eb_ai.campaign.battle import ObjectiveArena
        events=[]
        plan=SimpleNamespace(groups=[SimpleNamespace(unit_ids=[1,2],task='withdraw')])
        s0=SimpleNamespace(plan=plan,start=SimpleNamespace(buildings={}),
                           pause=lambda:events.append('pause'),resume=lambda:events.append('resume'))
        s1=SimpleNamespace(plan=None,start=SimpleNamespace(buildings={}),pause=lambda:None,resume=lambda:None)
        arena=object.__new__(ObjectiveArena)
        arena.speed=2;arena.current_speed=2;arena.stage=5;arena.pressed={'end_deployment'};arena.press=None
        arena.fast_since=None;arena.last_speed_change_t=-1e9;arena.last_total_men=None;arena.last_total_building_hp=None
        arena.speed_task=None;arena.quiet_withdraw_sides=set();arena.conceded={};arena.receipt={}
        arena.by_side={0:s0,1:s1}
        units_far=[{'id':1,'alliance':0,'soldiers':80,'x':0,'y':0,'action':'moving','on_field':True,'raw':{'can_withdraw':True}},
                   {'id':2,'alliance':0,'soldiers':70,'x':10,'y':0,'action':'moving','on_field':True,'raw':{'can_withdraw':True}},
                   {'id':9,'alliance':1,'soldiers':90,'x':220,'y':0,'action':'moving','on_field':True}]
        arena._update_dynamic_speed({'t':100.0,'units':units_far})
        self.assertEqual(events,['pause']);self.assertIn(0,arena.quiet_withdraw_sides)
        units_close=[dict(units_far[0]),dict(units_far[1]),dict(units_far[2],x=55)]
        arena._update_dynamic_speed({'t':105.0,'units':units_close})
        self.assertEqual(events,['pause','resume']);self.assertNotIn(0,arena.quiet_withdraw_sides)

    async def test_routing_straggler_losses_do_not_thrash_quiet_withdrawal(self):
        from types import SimpleNamespace
        from eb_ai.campaign.battle import ObjectiveArena
        events=[]
        plan=SimpleNamespace(groups=[SimpleNamespace(unit_ids=[1],task='withdraw')])
        s0=SimpleNamespace(plan=plan,start=SimpleNamespace(buildings={}),
                           pause=lambda:events.append('pause'),resume=lambda:events.append('resume'))
        s1=SimpleNamespace(plan=None,start=SimpleNamespace(buildings={}),pause=lambda:None,resume=lambda:None)
        arena=object.__new__(ObjectiveArena)
        arena.speed=2;arena.current_speed=2;arena.stage=5;arena.pressed={'end_deployment'};arena.press=None
        arena.fast_since=None;arena.last_speed_change_t=-1e9;arena.last_total_men=None;arena.last_total_building_hp=None
        arena.speed_task=None;arena.quiet_withdraw_sides=set();arena.conceded={};arena.receipt={}
        arena.by_side={0:s0,1:s1}
        u1=[{'id':1,'alliance':0,'soldiers':80,'x':0,'y':0,'action':'moving','on_field':True,'raw':{'can_withdraw':True}},
            {'id':2,'alliance':0,'soldiers':20,'x':180,'y':0,'action':'routing','on_field':True,'raw':{'can_withdraw':True}},
            {'id':9,'alliance':1,'soldiers':90,'x':220,'y':0,'action':'moving','on_field':True}]
        arena._update_dynamic_speed({'t':100.0,'units':u1})
        self.assertEqual(events,['pause'])
        # Routing straggler #2 loses 5 men; fighting unit #1 is uncontested -> must stay paused!
        u2=[dict(u1[0]),dict(u1[1],soldiers=15),dict(u1[2])]
        arena._update_dynamic_speed({'t':101.0,'units':u2})
        self.assertEqual(events,['pause']);self.assertIn(0,arena.quiet_withdraw_sides)
        # If fighting unit #1 actually takes a casualty inside the field (not map-edge exit), wake commander immediately
        u3=[dict(u1[0],soldiers=79),dict(u1[1],soldiers=15),dict(u1[2],x=150)]
        arena._update_dynamic_speed({'t':102.0,'units':u3})
        self.assertEqual(events,['pause','resume']);self.assertNotIn(0,arena.quiet_withdraw_sides)

    async def test_map_edge_withdrawal_exit_stays_at_6x_and_quiets_holding_defender(self):
        from types import SimpleNamespace
        from eb_ai.campaign.battle import ObjectiveArena
        ev0,ev1,speeds=[],[],[]
        plan0=SimpleNamespace(groups=[SimpleNamespace(unit_ids=[51],task='withdraw')])
        start=SimpleNamespace(buildings={},map=SimpleNamespace(playable=[850.0,850.0]))
        s0=SimpleNamespace(plan=plan0,start=start,general=SimpleNamespace(objective=SimpleNamespace(goal='decisive_win')),
                           pause=lambda:ev0.append('pause'),resume=lambda:ev0.append('resume'))
        s1=SimpleNamespace(plan=None,start=start,general=SimpleNamespace(objective=SimpleNamespace(goal='hold')),
                           pause=lambda:ev1.append('pause'),resume=lambda:ev1.append('resume'))
        arena=object.__new__(ObjectiveArena)
        arena.speed=2;arena.current_speed=3;arena.fast_mode='withdraw';arena.stage=5;arena.pressed={'end_deployment'}
        arena.fast_since=None;arena.last_speed_change_t=-1e9;arena.last_total_men=None;arena.last_total_building_hp=None
        arena.speed_task=None;arena.quiet_withdraw_sides=set();arena.conceded={};arena.receipt={}
        arena.by_side={0:s0,1:s1}
        async def press(action,**kw):
            speeds.append((action,kw));return {'invoked':True}
        arena.press=press
        # Exact v26 f12-t54-6 exit: #51 at (-50,-994) losing men crossing the red line while defender sits at (32,46)
        t1=[{'id':51,'alliance':0,'soldiers':190,'x':-45,'y':-959,'action':'moving','on_field':True,'raw':{'can_withdraw':True}},
            {'id':54,'alliance':1,'soldiers':36,'x':32,'y':46,'action':'idle','on_field':True}]
        arena._update_dynamic_speed({'t':2088.0,'units':t1})
        self.assertEqual(ev0,['pause']);self.assertEqual(ev1,['pause'])
        t2=[dict(t1[0],soldiers=158,x=-50,y=-994),dict(t1[1])]
        arena._update_dynamic_speed({'t':2109.0,'units':t2})
        if arena.speed_task:await arena.speed_task
        # Must stay paused on BOTH sides and stay at 6x (no spurious drop to 2x!)
        self.assertEqual(ev0,['pause']);self.assertEqual(ev1,['pause']);self.assertEqual(speeds,[])

    def test_unreachable_foot_vs_mounted_chase_emits_withdraw_alert(self):
        from types import SimpleNamespace
        from eb_ai.battle.battle_objective import AttackProgress,BattleObjective,status as objective_status
        obj=BattleObjective(goal='decisive_win')
        prog=AttackProgress(obj)
        prog.update(0.0,177,178,178,None)
        prog.update(300.0,80,178,178,None)
        start=SimpleNamespace(player_is_attacker=False,map=SimpleNamespace(settlement=False,plaza=None),town_graph=None,buildings={})
        foot=SimpleNamespace(id=12,alliance=0,name='hellenistic infantry pantodapoi',category='general',x=0.0,y=0.0,
                             soldiers=80,max_soldiers=177,action='moving',on_field=True,ammo=None,engines=0)
        rider=SimpleNamespace(id=13,alliance=1,name='steppe missile cavalry sphanvade',category='general',x=200.0,y=0.0,
                              soldiers=89,max_soldiers=89,action='moving',on_field=True,ammo=0.84,engines=0)
        state=SimpleNamespace(t=300.0,units=[foot,rider],stuck=set())
        brief=objective_status(obj,{12:(177,0),13:(89,1)},state,alliance=0,start=start,progress=prog)
        self.assertIn('UNREACHABLE CHASE',brief)
        self.assertIn('task=withdraw',brief)

    def test_stuck_unit_report_includes_deterministic_street_reroute_and_executor_kicks_stuck_attack(self):
        from types import SimpleNamespace
        from eb_ai.battle.battle_objective import BattleObjective,status as objective_status
        from eb_ai.battle.executor import AlexanderExecutor
        from rome_ai import town_graph
        from rome_ai.protocol import Attack,Move
        g=town_graph.build(
            streets=[{'nodes':[[0.0,0.0],[0.0,-40.0],[0.0,-80.0]],'links':[[0,1,12.0,40.0],[1,2,12.0,40.0]]}],
            buildings=[],wall_platforms=None,plaza=(0.0,0.0),
        )
        start=SimpleNamespace(player_is_attacker=False,map=SimpleNamespace(settlement=True,plaza=(0.0,0.0)),town_graph=g,buildings={})
        u=SimpleNamespace(id=15,alliance=0,x=5.0,y=-75.0,soldiers=50,max_soldiers=80,action='moving',on_field=True,category='cavalry',ammo=None,engines=0)
        e=SimpleNamespace(id=20,alliance=1,x=0.0,y=0.0,soldiers=100,max_soldiers=100,action='idle',on_field=True,category='infantry',ammo=None,engines=0)
        state=SimpleNamespace(t=200.0,units=[u,e],stuck={15})
        brief=objective_status(BattleObjective(goal='decisive_win'),{15:(80,0),20:(100,1)},state,alliance=0,start=start)
        self.assertIn('STUCK units',brief);self.assertIn('route to P:',brief)
        # Executor kicks both short-hop stuck Move (>10 m) and stuck non-melee Attack after 12 s
        ex=AlexanderExecutor(start)
        m=Move(unit=15,x=5.0,y=-60.0,run=True)
        self.assertTrue(ex._changed(u,m,100.0))
        self.assertFalse(ex._changed(u,m,105.0))
        self.assertTrue(ex._changed(u,m,113.0))
        a=Attack(unit=15,target=20,run=True)
        self.assertTrue(ex._changed(u,a,120.0))
        self.assertFalse(ex._changed(u,a,125.0))
        self.assertTrue(ex._changed(u,a,133.0))

    async def test_stage6_conditions_complete_triggers_end_battle_prompt_and_stall_guard(self):
        import time
        from types import SimpleNamespace
        from eb_ai.campaign.battle import ObjectiveArena
        pressed=[]
        async def fake_press(action,**kw):
            pressed.append(action)
            return {'invoked':True}
        arena=object.__new__(ObjectiveArena)
        arena.press=fake_press;arena.pressed=set();arena.pressing={};arena.failed_presses=set()
        arena.stage=5;arena.stage_changed_at=time.time();arena.speed=2;arena.receipt={'started_at':time.time(),'phase':'battle','qualified_outcome':None,'fault':None}
        arena.sessions=[];arena.by_side={};arena.started=True;arena.had_control=True;arena.autostart=None
        arena.watch=SimpleNamespace(record=lambda m:None)
        arena.save=lambda:None
        await arena._message({'type':'battle_status','stage':6,'t':911.9,'win_type_raw':0,'result_raw':0,'side_result_raw':[4294967295,4294967295]})
        if 'end_battle_prompt' in arena.pressing:await arena.pressing['end_battle_prompt']
        self.assertEqual(pressed,['end_battle_prompt'])
        self.assertIn('end_battle_prompt',arena.pressed)
        # If stage 6 stays unresolved for >=90 s, loading_stalled reports evidence instead of hanging 45 min
        arena.stage_changed_at=time.time()-100
        stalled=arena.loading_stalled()
        self.assertIsNotNone(stalled)
        self.assertEqual(stalled['stage'],6)
        self.assertIn('conditions_complete_scroll',stalled['reason'])

    async def test_fault_pauses_sessions_and_clears_executors(self):
        from types import SimpleNamespace
        from eb_ai.campaign.battle import ObjectiveArena
        paused=[];written=[]
        def make_session(side):
            return SimpleNamespace(
                start=SimpleNamespace(ai_alliance=side),
                executor=object(),
                pause=lambda s=side:paused.append(s),
                writer=SimpleNamespace(write=lambda data,s=side:written.append((s,data))),
            )
        arena=object.__new__(ObjectiveArena)
        arena.receipt={'phase':'battle','fault':None,'battle_start':{'human_alliance':0}}
        arena.last_units=[{'id':23,'alliance':0,'soldiers':50},{'id':44,'alliance':1,'soldiers':80}]
        arena.sessions=[make_session(0),make_session(1)]
        arena.save=lambda:None
        arena.fault('native controller ownership lost')
        self.assertEqual(paused,[0,1])
        self.assertTrue(all(s.executor is None for s in arena.sessions))
        self.assertEqual(arena.receipt['fault'],'native controller ownership lost')
        self.assertEqual(arena.receipt['fault_withdrawn_units'],[23])

    async def test_tower_fire_during_uncontested_withdrawal_does_not_thrash_quiet_pauses(self):
        from types import SimpleNamespace
        from eb_ai.campaign.battle import ObjectiveArena, BattleObjective
        pauses=[];resumes=[];speeds=[]
        async def fake_press(action,**kw):
            speeds.append((action,kw.get('level')))
            return {'invoked':True}
        def make_session(side,goal,plan=None):
            return SimpleNamespace(
                start=SimpleNamespace(ai_alliance=side,map=SimpleNamespace(playable=[500.0,500.0],settlement=True),buildings={}),
                general=SimpleNamespace(objective=BattleObjective(goal=goal)),
                plan=plan,
                pause=lambda s=side:pauses.append(s),
                resume=lambda s=side:resumes.append(s),
            )
        wplan=SimpleNamespace(groups=[SimpleNamespace(unit_ids=[44,46],task='withdraw')])
        arena=object.__new__(ObjectiveArena)
        arena.stage=5;arena.pressed={'end_deployment'};arena.speed=2;arena.current_speed=2
        arena.press=fake_press;arena.speed_task=None;arena.last_speed_change_t=-1e9
        arena.fast_since=None;arena.quiet_since=None;arena.fast_mode=None
        arena.last_total_building_hp=None;arena.conceded=set();arena.quiet_withdraw_sides=set()
        arena.receipt={}
        arena.by_side={0:make_session(0,'decisive_win',wplan),1:make_session(1,'hold')}
        # Simulate f4-t64-3: withdrawing units at 145 m from idle defender losing 1-2 men/tick to wall towers
        for step,men44 in enumerate((136,135,134,132,130,128)):
            msg={'type':'state','stage':5,'t':810.0+step*2.0,'units':[
                {'id':44,'alliance':0,'soldiers':men44,'on_field':True,'action':'moving','x':-150.0,'y':365.0,'raw':{'can_withdraw':True}},
                {'id':46,'alliance':0,'soldiers':94-step,'on_field':True,'action':'moving','x':-45.0,'y':355.0,'raw':{'can_withdraw':True}},
                {'id':49,'alliance':1,'soldiers':179,'on_field':True,'action':'idle','x':50.0,'y':250.0,'raw':{'can_withdraw':False}},
            ]}
            arena._update_dynamic_speed(msg)
            if arena.speed_task:await arena.speed_task
        # Both sides paused once, zero wakeups, and 6x speed engaged cleanly despite passive tower fire
        self.assertEqual(arena.receipt.get('quiet_withdraw_pauses'),2)
        self.assertEqual(resumes,[])
        self.assertEqual(arena.current_speed,3)
        # If an enemy unit starts shooting, both wake up and speed drops immediately back to 2x
        msg_shoot={'type':'state','stage':5,'t':825.0,'units':[
            {'id':44,'alliance':0,'soldiers':125,'on_field':True,'action':'moving','x':-150.0,'y':365.0,'raw':{'can_withdraw':True}},
            {'id':49,'alliance':1,'soldiers':179,'on_field':True,'action':'shooting','x':50.0,'y':250.0,'raw':{'can_withdraw':False}},
        ]}
        arena._update_dynamic_speed(msg_shoot)
        if arena.speed_task:await arena.speed_task
        self.assertEqual(sorted(resumes),[0,1])
        self.assertEqual(arena.current_speed,2)


if __name__=='__main__':unittest.main()
