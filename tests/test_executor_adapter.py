import unittest
from types import SimpleNamespace
from eb_ai.battle.executor import AlexanderExecutor
from rome_ai.plan import Plan,GroupOrder,Lookahead
from rome_ai.protocol import BattleStart,State,Unit
from rome_ai.siege import Building


class BuildingOrderTests(unittest.TestCase):
    def setUp(self):
        self.start=BattleStart(ai_alliance=0)
        self.gate=Building(223,4,500,500,1)
        self.start.buildings={223:self.gate}
        self.executor=AlexanderExecutor(self.start)

    def test_native_labels_produce_actual_gate_orders_without_a_street_graph(self):
        plan=Plan(intent='Use both existing rams on the actual gate',note='',groups=[GroupOrder(name='ram carriers',
            unit_ids=[10,11],task='attack_building',target_building='G223',skirmish=False,fire_at_will=False,
            lookahead=[Lookahead(in_s=t,expect='ram approaches its gate') for t in (2,5,10)])])
        units=[Unit(id=i,alliance=0,name='ram carrier',category='infantry',**{'class':'heavy'},x=32,y=-623,
            heading=0,soldiers=120,max_soldiers=120,morale=.9,fatigue=0,engines=1,engine_type=0) for i in (10,11)]
        self.executor.new_plan(plan)
        orders=self.executor.tick(State(t=1,stage=5,units=units),plan)
        self.assertEqual([(o.unit,o.building) for o in orders if o.cmd=='attack_building'],[(10,223),(11,223)])

    def test_label_kind_and_membership_must_match(self):
        self.assertIs(self.executor._building('G223'),self.gate)
        self.assertIsNone(self.executor._building('T223'))
        self.assertIsNone(self.executor._building('G999'))
        self.assertIs(self.executor._building(223),self.gate)

    def test_independent_ram_groups_keep_their_different_gate_targets(self):
        for gate in (203,251,269):self.start.buildings[gate]=Building(gate,4,500,500,1)
        groups=[GroupOrder(name=name,unit_ids=[uid],task='attack_building',target_building=gate,
            skirmish=False,fire_at_will=False,lookahead=[Lookahead(in_s=t,expect='attacks assigned gate') for t in (2,5,10)])
            for name,uid,gate in [('south approach',10,'G223'),('west approach',11,'G251'),
                                  ('north approach',12,'G269'),('east approach',13,'G203')]]
        plan=Plan(intent='Attack four independent gates',note='',groups=groups)
        units=[Unit(id=i,alliance=0,name='ram carrier',category='infantry',**{'class':'heavy'},x=32,y=-623,
            heading=0,soldiers=120,max_soldiers=120,morale=.9,fatigue=0,engines=1,engine_type=0) for i in (10,11,12,13)]
        self.executor.new_plan(plan)
        orders=self.executor.tick(State(t=1,stage=5,units=units),plan)
        self.assertEqual([(o.unit,o.building) for o in orders if o.cmd=='attack_building'],
                         [(10,223),(11,251),(12,269),(13,203)])

    def test_real_graph_node_ids_keep_their_original_meaning(self):
        other=Building(7,4,500,500,1);self.start.buildings[7]=other
        self.start.town_graph=SimpleNamespace(nodes={'G223':SimpleNamespace(building=7)})
        self.assertIs(self.executor._building('G223'),other)

    def test_retreat_does_not_force_a_walk_only_formation_back_on(self):
        group=GroupOrder(name='retreating pikemen',unit_ids=[21],task='withdraw',
            lookahead=[Lookahead(in_s=t,expect='leaving the battle') for t in (2,5,10)])
        plan=Plan(intent='Preserve the surviving force',note='',groups=[group])
        unit=Unit(id=21,alliance=0,name='pikemen',category='infantry',**{'class':'heavy'},x=0,y=0,
            heading=0,soldiers=100,max_soldiers=240,morale=.7,fatigue=.9,ability=2,ability_on=True,ability_ready=True)
        self.executor.new_plan(plan)
        orders=self.executor.tick(State(t=10,stage=5,units=[unit]),plan)
        self.assertEqual([o.cmd for o in orders],['special_ability','withdraw'])
        unit=unit.model_copy(update={'ability_on':False,'action':'moving'})
        later=self.executor.tick(State(t=12,stage=5,units=[unit]),plan)
        self.assertNotIn('special_ability',[o.cmd for o in later])

    def test_plaza_move_ignores_leftover_keep_range_m(self):
        from rome_ai.protocol import MapInfo
        self.start.map=MapInfo(settlement=True,plaza=[32.0,28.0,40.0])
        group=GroupOrder(name='square guard',unit_ids=[5],task='move',target_point=[32.0,28.0],keep_range_m=80.0,skirmish=False)
        plan=Plan(intent='Hold town square',note='',groups=[group])
        archers=Unit(id=5,alliance=0,name='archers',category='missile',**{'class':'missile'},x=32,y=28,
                     heading=0,soldiers=80,max_soldiers=80,morale=.9,fatigue=0,ammo=0.5)
        foe=Unit(id=6,alliance=1,name='lancers',category='cavalry',**{'class':'heavy'},x=43,y=75,
                 heading=180,soldiers=60,max_soldiers=60,morale=.9,fatigue=0)
        self.executor.new_plan(plan)
        orders=self.executor.tick(State(t=20,stage=5,units=[archers,foe]),plan)
        # Must NOT issue a backoff move south of the square; archers are already at (32,28)
        self.assertFalse(any(o.cmd=='move' and o.y<0 for o in orders))

    def test_out_of_ammo_attacker_charges_in_melee_and_does_not_kite(self):
        group=GroupOrder(name='dry cav',unit_ids=[1],task='attack',target_unit=6,keep_range_m=70.0,melee=False)
        plan=Plan(intent='Finish enemy',note='',groups=[group])
        dry=Unit(id=1,alliance=0,name='horse archers',category='cavalry',**{'class':'missile'},x=0,y=0,
                 heading=0,soldiers=80,max_soldiers=80,morale=.9,fatigue=0,ammo=0.0)
        foe=Unit(id=6,alliance=1,name='lancers',category='cavalry',**{'class':'heavy'},x=0,y=40,
                 heading=180,soldiers=60,max_soldiers=60,morale=.9,fatigue=0)
        self.executor.new_plan(plan)
        orders=self.executor.tick(State(t=20,stage=5,units=[dry,foe]),plan)
        attacks=[o for o in orders if o.cmd=='attack']
        self.assertEqual(len(attacks),1)
        self.assertTrue(attacks[0].melee)
        self.assertFalse(any(o.cmd=='move' and o.y<0 for o in orders))

    def test_plaza_path_move_ignores_leftover_keep_range_m(self):
        from rome_ai.protocol import MapInfo
        self.start.map=MapInfo(settlement=True,plaza=[32.0,28.0,40.0])
        self.start.town_graph=SimpleNamespace(nodes={'P':SimpleNamespace(x=32.0,y=28.0,building=None)})
        group=GroupOrder(name='square path',unit_ids=[5],task='move',path=['P'],keep_range_m=80.0,skirmish=False)
        plan=Plan(intent='Hold town square via path',note='',groups=[group])
        archers=Unit(id=5,alliance=0,name='archers',category='missile',**{'class':'missile'},x=32,y=28,
                     heading=0,soldiers=80,max_soldiers=80,morale=.9,fatigue=0,ammo=0.5)
        foe=Unit(id=6,alliance=1,name='lancers',category='cavalry',**{'class':'heavy'},x=43,y=75,
                 heading=180,soldiers=60,max_soldiers=60,morale=.9,fatigue=0)
        self.executor.new_plan(plan)
        orders=self.executor.tick(State(t=20,stage=5,units=[archers,foe]),plan)
        self.assertFalse(any(o.cmd=='move' and o.y<0 for o in orders))

    def test_objective_status_uses_town_graph_gate_label(self):
        from eb_ai.battle.battle_objective import BattleObjective,status
        from rome_ai.protocol import MapInfo
        from rome_ai import town_graph
        self.start.ai_alliance=0;self.start.player_is_attacker=False
        self.start.map=MapInfo(settlement=True,plaza=[0.0,0.0,32.0])
        b=Building(140,4,0,500,1);b.x=0.0;b.y=-100.0
        self.start.buildings={140:b}
        self.start.streets=[{'nodes':[[0.0,0.0],[0.0,-90.0]],'links':[[0,1,12.0,90.0]]}]
        g=town_graph.for_battle(self.start)
        self.assertIsNotNone(g)
        mine=Unit(id=1,alliance=0,name='spears',category='infantry',**{'class':'heavy'},x=0,y=-160,
                  heading=0,soldiers=100,max_soldiers=100,morale=.9,fatigue=0)
        foe=Unit(id=2,alliance=1,name='guard',category='infantry',**{'class':'heavy'},x=0,y=0,
                 heading=180,soldiers=100,max_soldiers=100,morale=.9,fatigue=0)
        txt=status(BattleObjective(goal='decisive_win'),{1:(100,0),2:(100,1)},State(t=50,stage=5,units=[mine,foe]),0,start=self.start)
        self.assertIn('OPEN ENTRY INTO TOWN: G1 at (0,-100) BROKEN',txt)

    def test_melee_disengage_move_repeats_until_unit_breaks_free(self):
        group=GroupOrder(name='cycle cav',unit_ids=[15],task='move',target_point=[0.0,-80.0],run=True)
        plan=Plan(intent='Pull cavalry out of melee',note='',groups=[group])
        cav=Unit(id=15,alliance=0,name='lancers',category='cavalry',**{'class':'heavy'},x=0,y=0,
                 heading=0,soldiers=50,max_soldiers=60,morale=.8,fatigue=.2,action='melee')
        self.executor.new_plan(plan)
        o1=self.executor.tick(State(t=10.0,stage=5,units=[cav]),plan)
        self.assertEqual([o.cmd for o in o1],['move'])
        # Before 2.5 s: do not spam
        o2=self.executor.tick(State(t=11.0,stage=5,units=[cav]),plan)
        self.assertEqual(o2,[])
        # After 2.5 s still in melee: resend break-off move automatically
        o3=self.executor.tick(State(t=13.0,stage=5,units=[cav]),plan)
        self.assertEqual([o.cmd for o in o3],['move'])
        # Once broken free (running): do not spam move again
        free=cav.model_copy(update={'action':'running','y':-15.0})
        o4=self.executor.tick(State(t=16.0,stage=5,units=[free]),plan)
        self.assertEqual(o4,[])

    def test_withdraw_ignores_keep_range_and_disables_skirmish(self):
        from eb_ai.battle.battle_answer import normalize_answer_payload,BattleAnswer
        payload={'intent':'Retreat','note':'','groups':[{
            'name':'skirm','unit_ids':[55],'task':'withdraw','keep_range_m':90.0,'skirmish':True,
            'reflexes':[{'event':{'type':'near','within_m':55.0},'order':{'type':'fall_back','distance_m':80.0}}],
            'lookahead':[{'in_s':5,'expect':'evade','reflex':{'event':{'type':'near','within_m':50.0},'order':{'type':'fall_back','distance_m':80.0}}}],
        }]}
        fixed,notes=normalize_answer_payload(payload)
        self.assertTrue(any('cleared' in n and 'on withdraw' in n for n in notes))
        ans=BattleAnswer.model_validate(fixed)
        self.assertIsNone(ans.groups[0].keep_range_m)
        self.assertFalse(ans.groups[0].skirmish)
        self.assertFalse(ans.groups[0].reflexes)
        # Even if a raw Plan reaches AlexanderExecutor directly with keep_range_m + skirmish=None:
        raw_group=GroupOrder(name='skirm',unit_ids=[55],task='withdraw',keep_range_m=90.0)
        raw_plan=Plan(intent='Retreat',note='',groups=[raw_group])
        skirm=Unit(id=55,alliance=0,name='peltasts',category='missile',**{'class':'missile'},x=439,y=392,
                   heading=90,soldiers=100,max_soldiers=100,morale=.5,fatigue=.8,ammo=0.7)
        foe=Unit(id=45,alliance=1,name='pursuers',category='missile',**{'class':'missile'},x=408,y=398,
                 heading=90,soldiers=50,max_soldiers=50,morale=.9,fatigue=.8)
        self.executor.new_plan(raw_plan)
        orders=self.executor.tick(State(t=900.0,stage=5,units=[skirm,foe]),raw_plan)
        self.assertIn('withdraw',[o.cmd for o in orders])
        self.assertFalse(any(o.cmd=='move' for o in orders))
        skirm_orders=[o for o in orders if o.cmd=='skirmish']
        self.assertEqual([o.on for o in skirm_orders],[False])

    def test_stuck_moving_unit_reissues_move_after_stall_interval(self):
        group=GroupOrder(name='street march',unit_ids=[35],task='move',target_point=[-10.0,-150.0],run=False)
        plan=Plan(intent='March through town',note='',groups=[group])
        stuck=Unit(id=35,alliance=0,name='skirmishers',category='missile',**{'class':'missile'},x=-83,y=-130,
                   heading=137,soldiers=100,max_soldiers=100,morale=.9,fatigue=.1,action='moving')
        self.executor.new_plan(plan)
        o1=self.executor.tick(State(t=55.0,stage=5,units=[stuck]),plan)
        self.assertEqual([o.cmd for o in o1],['move'])
        # Moving normally or before 14 s: no spam
        self.assertEqual(self.executor.tick(State(t=65.0,stage=5,units=[stuck]),plan),[])
        # Still at (-83,-130) after >=14 s: re-issue move to kick RTW pathfinder
        o2=self.executor.tick(State(t=70.0,stage=5,units=[stuck]),plan)
        self.assertEqual([o.cmd for o in o2],['move'])
        # Once unit actually moves >=3 m, anchor resets and no extra resend fires
        moving=stuck.model_copy(update={'x':-75.0,'y':-132.0})
        self.assertEqual(self.executor.tick(State(t=72.0,stage=5,units=[moving]),plan),[])

    def test_battle_answer_drops_group_with_missing_or_empty_unit_ids(self):
        from eb_ai.battle.battle_answer import normalize_answer_payload,BattleAnswer
        payload={'intent':'Hold','note':'','groups':[
            {'name':'line','unit_ids':[1],'task':'halt'},
            {'name':'withdrawal','task':'halt'},
            {'name':'empty','unit_ids':[],'task':'halt'},
        ]}
        fixed,notes=normalize_answer_payload(payload)
        ans=BattleAnswer.model_validate(fixed)
        self.assertEqual([g.name for g in ans.groups],['line'])
        self.assertEqual(sum('missing/empty unit_ids' in n for n in notes),2)

    def test_halt_on_plaza_holds_in_place_without_kiting_or_skirmish_backoff(self):
        from rome_ai.protocol import MapInfo
        self.start.map=MapInfo(settlement=True,plaza=[32.0,28.0,40.0])
        group=GroupOrder(name='square guard',unit_ids=[5],task='halt',keep_range_m=80.0,fire_at_will=True)
        plan=Plan(intent='Hold square and shoot',note='',groups=[group])
        archers=Unit(id=5,alliance=0,name='archers',category='missile',**{'class':'missile'},x=32,y=28,
                     heading=0,soldiers=80,max_soldiers=80,morale=.9,fatigue=0,ammo=0.8)
        foe=Unit(id=6,alliance=1,name='lancers',category='cavalry',**{'class':'heavy'},x=43,y=75,
                 heading=180,soldiers=60,max_soldiers=60,morale=.9,fatigue=0)
        self.executor.new_plan(plan)
        orders=self.executor.tick(State(t=20,stage=5,units=[archers,foe]),plan)
        self.assertFalse(any(o.cmd=='move' for o in orders))
        self.assertEqual([o.on for o in orders if o.cmd=='skirmish'],[False])
        self.assertEqual([o.on for o in orders if o.cmd=='fire_at_will'],[True])
