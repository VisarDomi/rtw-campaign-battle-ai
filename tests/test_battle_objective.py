from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from eb_ai.battle.battle_objective import BattleObjective,evaluate,instructions,status


def unit(uid,alliance,men,category='infantry',action='idle',ammo=None,x=0,y=0,on_field=True):
    return SimpleNamespace(id=uid,alliance=alliance,soldiers=men,max_soldiers=100,category=category,action=action,ammo=ammo,
                           x=x,y=y,on_field=on_field)


def row(uid,alliance,men,category='infantry',action='idle'):
    return {'id':uid,'alliance':alliance,'soldiers':men,'category':category,'action':action}


class ObjectiveTests(unittest.TestCase):
    def test_instructions_name_the_goal_budget_and_reason(self):
        text=instructions(BattleObjective(goal='kill_general',max_losses_pct=30,reason='his heir leads the army'))
        self.assertIn('Kill the enemy general',text);self.assertIn('30%',text);self.assertIn('heir',text)
        self.assertEqual(instructions(None),'')

    def test_kill_general_status_points_at_the_general_and_nearest_cavalry(self):
        state=SimpleNamespace(t=10.0,units=[unit(1,0,80,'cavalry',x=0,y=0),unit(9,1,30,'general',action='melee',x=30,y=40)])
        text=status(BattleObjective(goal='kill_general'),{1:(100,0),9:(40,1)},state,0)
        self.assertIn('enemy general #9: 30/100 men, melee',text);self.assertIn('#1 is 50 m away',text)
        self.assertIn('your losses 20%',text);self.assertIn('enemy losses 25%',text)

    def test_harass_status_lists_ammunition_and_melee(self):
        state=SimpleNamespace(t=10.0,units=[unit(1,0,100,'missile',action='melee',ammo=.4),unit(2,1,100)])
        text=status(BattleObjective(goal='harass_withdraw'),{1:(100,0),2:(100,1)},state,0)
        self.assertIn('#1 40%',text);self.assertIn('in melee (avoid): #1',text)

    def test_a_decisive_attacker_without_contact_is_told_to_engage(self):
        state=SimpleNamespace(t=300.0,units=[unit(1,0,100),unit(2,1,100)])
        self.assertIn('no contact after 300 s',status(BattleObjective(goal='decisive_win'),{1:(100,0),2:(100,1)},state,0))
        state.t=60.0
        self.assertNotIn('no contact',status(BattleObjective(goal='decisive_win'),{1:(100,0),2:(100,1)},state,0))

    def test_grades(self):
        start=[row(1,0,100,'cavalry'),row(2,0,100),row(9,1,50,'general'),row(10,1,150)]
        dead_general=[row(1,0,90,'cavalry'),row(2,0,50),dict(row(9,1,0,'general'),action='dead'),row(10,1,140)]
        self.assertEqual(evaluate(BattleObjective(goal='kill_general'),0,start,dead_general,1)['score'],1.0)
        fled=[row(1,0,90,'cavalry'),row(2,0,90),dict(row(9,1,20,'general'),action='left_map'),row(10,1,20)]
        self.assertEqual(evaluate(BattleObjective(goal='kill_general'),0,start,fled,0)['score'],0.0)
        won=evaluate(BattleObjective(goal='decisive_win'),0,start,fled,0)
        self.assertTrue(won['won']);self.assertGreater(won['score'],.9)
        self.assertEqual(evaluate(BattleObjective(goal='decisive_win'),1,start,fled,0)['score'],0.0)
        harass=[dict(row(1,0,95,'cavalry'),action='left_map'),dict(row(2,0,95),action='left_map'),row(9,1,50,'general'),row(10,1,90)]
        graded=evaluate(BattleObjective(goal='harass_withdraw'),0,start,harass,1)
        self.assertTrue(graded['success']);self.assertEqual(graded['withdrawn_men_pct'],95.0)
        even=[row(1,0,60,'cavalry'),row(2,0,60),row(9,1,30,'general'),row(10,1,90)]
        self.assertTrue(evaluate(BattleObjective(goal='hold'),1,start,even,None)['success'])
        self.assertEqual(evaluate(BattleObjective(goal='hold'),1,start,even,0)['score'],0.0)

    def test_loss_budget_halves_the_score(self):
        start=[row(1,0,100),row(2,1,100)];final=[row(1,0,40),row(2,1,0)]
        self.assertFalse(evaluate(BattleObjective(goal='decisive_win',max_losses_pct=30),0,start,final,0)['within_loss_budget'])



class CampaignStatusTests(unittest.TestCase):
    def test_time_limit_and_gate_hint_for_a_blocked_attacker(self):
        from types import SimpleNamespace
        from rome_ai.siege import Building
        gate=Building(7,4,250,250,0);gate.x,gate.y=0.0,-200.0
        start=SimpleNamespace(player_is_attacker=False,map=SimpleNamespace(settlement=True),buildings={7:gate})
        state=SimpleNamespace(t=600.0,units=[unit(1,0,100,x=0,y=-300),unit(9,1,100,x=0,y=-150)])
        text=status(BattleObjective(goal='decisive_win',time_limit_s=2710),{1:(100,0),9:(100,1)},state,0,start)
        self.assertIn('2110 s of game time left',text);self.assertIn('you must win before then',text)
        self.assertIn('attack_building',text);self.assertIn('G7',text)
        defending=SimpleNamespace(player_is_attacker=True,map=SimpleNamespace(settlement=True),buildings={7:gate})
        text=status(BattleObjective(goal='hold',time_limit_s=2710),{1:(100,0),9:(100,1)},state,0,defending)
        self.assertIn('holding out is enough',text);self.assertNotIn('attack_building',text)

    def test_broken_gate_reports_open_entry_and_never_tells_attacker_to_withdraw(self):
        from rome_ai.siege import Building
        broken=Building(208,4,0,100,0);broken.x,broken.y=32.0,320.0
        intact=Building(218,4,100,100,0);intact.x,intact.y=320.0,160.0
        start=SimpleNamespace(player_is_attacker=False,map=SimpleNamespace(settlement=True,plaza=[32.0,28.0,40.0]),buildings={208:broken,218:intact})
        state=SimpleNamespace(t=600.0,units=[unit(1,0,100,x=32,y=360),unit(9,1,100,x=32,y=28)])
        text=status(BattleObjective(goal='decisive_win'),{1:(100,0),9:(100,1)},state,0,start)
        self.assertIn('OPEN ENTRY INTO TOWN',text);self.assertIn('G208',text);self.assertIn('BROKEN',text)
        self.assertNotIn('Without siege equipment there is no way in',text)

    def test_settlement_town_square_capture_guidance_for_attacker_and_defender(self):
        from eb_ai.battle.battle_objective import AttackProgress
        start_att=SimpleNamespace(player_is_attacker=False,map=SimpleNamespace(settlement=True,plaza=[32.0,28.0,40.0]),buildings={})
        start_def=SimpleNamespace(player_is_attacker=True,map=SimpleNamespace(settlement=True,plaza=[32.0,28.0,40.0]),buildings={})
        # Free plaza with enemy weakened: attacker gets nearest foot unit hint and updated mop-up guidance
        state_free=SimpleNamespace(t=400.0,units=[unit(1,0,100,'cavalry',x=200,y=200),unit(2,0,160,'missile',x=120,y=28),unit(9,1,20,'cavalry',x=500,y=500)])
        text_free=status(BattleObjective(goal='decisive_win'),{1:(100,0),2:(160,0),9:(300,1)},state_free,0,start_att)
        self.assertIn('town square (32,28) is FREE',text_free);self.assertIn('#2',text_free)
        self.assertIn('hold the town square (32,28) uncontested for 180 s',text_free)
        # Attacker holds plaza uncontested: timer tracked and defender warned urgently
        prog=AttackProgress(BattleObjective(goal='decisive_win'))
        prog.update(500.0,260,20,20,None,plaza_held_uncontested=True)
        prog.update(545.0,260,20,20,None,plaza_held_uncontested=True)
        self.assertAlmostEqual(prog.plaza_hold_s,45.0)
        state_hold=SimpleNamespace(t=545.0,units=[unit(2,0,160,'missile',x=30,y=30),unit(9,1,20,'cavalry',x=500,y=500)])
        text_att=status(BattleObjective(goal='decisive_win'),{2:(160,0),9:(300,1)},state_hold,0,start_att,prog)
        self.assertIn('CAPTURE HOLD (~45/180 s)',text_att)
        text_def=status(BattleObjective(goal='hold'),{2:(160,0),9:(300,1)},state_hold,1,start_def,plaza_hold_s=prog.plaza_hold_s)
        self.assertIn('URGENT: enemy holds town square (32,28) (~45/180 s)',text_def)

    def test_tactical_glance_highlights_out_of_ammo_and_stuck_units(self):
        state=SimpleNamespace(t=200.0,stuck={1},units=[unit(1,0,100,'cavalry',action='moving',ammo=0.0,x=10,y=20),unit(9,1,100,x=300,y=20)])
        text=status(BattleObjective(goal='decisive_win'),{1:(100,0),9:(100,1)},state,0)
        self.assertIn('out of ammo',text);self.assertIn('#1 cavalry',text)
        self.assertIn('STUCK units',text);self.assertIn('#1 at (10,20)',text)

    def test_tactical_glance_highlights_idle_reserves_routing_chase_and_exposed_missiles(self):
        state=SimpleNamespace(t=200.0,units=[
            unit(1,0,100,'infantry',action='melee',x=0,y=0),
            unit(2,0,100,'infantry',action='idle',x=-120,y=0),   # idle reserve >80m from fighting
            unit(3,0,80,'cavalry',action='moving',x=100,y=0),    # free cavalry near routing gen & exposed archers
            unit(9,1,100,'infantry',action='melee',x=5,y=0),
            unit(10,1,20,'general',action='routing',x=180,y=0),  # routing general 80m from #3
            unit(11,1,90,'missile',action='shooting',x=200,y=0), # exposed archers >75m from #9, 100m from #3
        ])
        text=status(BattleObjective(goal='decisive_win'),{1:(100,0),2:(100,0),3:(80,0),9:(100,1),10:(40,1),11:(90,1)},state,0)
        self.assertIn('IDLE reserves',text);self.assertIn('#2 infantry',text)
        self.assertIn('ROUTING enemy general near your cavalry',text);self.assertIn('#10 general 20 men (your #3 80 m away)',text)
        self.assertIn('EXPOSED enemy missile/artillery',text);self.assertIn('#11 missile at (200,0) (your #3 100 m away)',text)

    def test_static_objective_rules_live_in_cached_instructions_not_per_tick_status(self):
        from eb_ai.battle.battle_objective import AttackProgress
        obj=BattleObjective(goal='decisive_win',max_losses_pct=35)
        sys_text=instructions(obj)
        self.assertIn('walls and gates of any kind fall only to siege equipment',sys_text)
        prog=AttackProgress(obj);prog.update(10.0,500,500,500,None)
        state=SimpleNamespace(t=10.0,units=[unit(1,0,100),unit(2,1,100)])
        tick_text=status(obj,{1:(100,0),2:(100,1)},state,0,progress=prog)
        self.assertNotIn('YOUR OBJECTIVE:',tick_text)
        self.assertNotIn('walls and gates of any kind',tick_text)
        self.assertIn('OBJECTIVE STATUS (decisive_win)',tick_text)
        self.assertIn('withdraw the whole army',tick_text)

    def test_units_inside_closed_walls_never_get_no_way_in_withdraw_and_warn_when_trapped(self):
        from rome_ai.siege import Building
        g1=Building(162,4,150,150,1);g1.x,g1.y=32.0,-256.0
        g2=Building(192,4,150,150,1);g2.x,g2.y=32.0,320.0
        start=SimpleNamespace(player_is_attacker=False,map=SimpleNamespace(settlement=True,plaza=[32.0,28.0,32.0]),buildings={162:g1,192:g2})
        # Units climbed ladders inside the town (88 m from plaza, well inside 284 m gate ring)
        st=SimpleNamespace(t=600.0,stuck=set(),units=[
            unit(9,0,172,'missile',action='moving',x=18.0,y=-58.6),
            unit(12,0,174,'missile',action='moving',x=21.4,y=-65.4),
            unit(18,1,137,'infantry',action='idle',x=32.7,y=29.5),
        ])
        text=status(BattleObjective(goal='decisive_win'),{9:(200,0),12:(200,0),18:(200,1)},st,0,start)
        self.assertNotIn('Without siege equipment there is no way in',text)
        self.assertIn('UNITS INSIDE WALLS',text)
        self.assertIn('G162',text)
        # If stuck inside closed walls (e.g. ordered Withdraw), warn explicitly that Withdraw cannot pass closed gates
        st.stuck={9,12}
        trapped=status(BattleObjective(goal='decisive_win'),{9:(200,0),12:(200,0),18:(200,1)},st,0,start)
        self.assertIn('TRAPPED INSIDE CLOSED WALLS',trapped)
        self.assertIn('Withdraw CANNOT exit through closed enemy gates',trapped)
        self.assertIn('G162',trapped)


if __name__=='__main__':
    unittest.main()
