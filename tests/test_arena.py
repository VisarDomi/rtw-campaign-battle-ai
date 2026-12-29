import asyncio
import io
import json
from pathlib import Path
import tempfile
import unittest
from eb_ai.battle.arena import Arena
from eb_ai.battle.server import AlexanderWriter
from rome_ai.plan import Plan


class Writer:
    def __init__(self):self.lines=[];self.closed=False
    def write(self,data):self.lines.append(json.loads(data))
    async def drain(self):pass
    def close(self):self.closed=True


class General:
    def __init__(self):self.calls=[];self.closed=0
    async def plan(self,start,state,previous):
        self.calls.append((start,state,previous))
        start.notes.append((state.t,'private side '+str(start.ai_alliance)))
        return Plan(intent='hold',note='',groups=[])
    async def close(self):self.closed+=1


class ArenaTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.generals=[General(),General()]
        self.writer=Writer();self.wire=io.StringIO()
        self.arena=Arena(self.generals,8,self.writer,self.wire,Path(self.tmp.name))

    async def asyncTearDown(self):
        await self.arena.stop_sessions();self.arena.watch.close();self.tmp.cleanup()

    async def begin(self):
        await self.arena.message({'type':'hello','spectator':True})
        await self.arena.message({'type':'battle_start','spectator':True,'side_defenders':[0,1]})

    async def test_authority_is_explicit(self):
        with self.assertRaises(ValueError):await self.arena.message({'type':'hello'})
        with self.assertRaises(ValueError):await self.arena.message({'type':'battle_start','spectator':True,'side_defenders':[0,1]})

    async def test_meeting_engagement_has_two_attackers_but_siege_does_not(self):
        await self.arena.message({'type':'hello','spectator':True})
        await self.arena.message({'type':'battle_start','spectator':True,'side_defenders':[0,0],'battle_type':2})
        self.assertEqual([s.start.player_is_attacker for s in self.arena.sessions],[False,False])
        with self.assertRaises(ValueError):
            await self.arena.message({'type':'battle_start','spectator':True,'side_defenders':[0,0],'battle_type':3})

    async def test_two_live_planners_get_independent_perspective_and_history(self):
        await self.begin()
        unit={'id':1,'alliance':0,'name':'test','category':'infantry','class':'heavy','x':0,'y':0,
              'heading':0,'soldiers':30,'max_soldiers':30,'morale':1,'fatigue':0}
        await self.arena.message({'type':'state','t':10,'stage':5,'units':[unit]})
        await asyncio.sleep(.3)
        a,b=self.arena.sessions
        self.assertEqual([len(g.calls) for g in self.generals],[1,1])
        self.assertEqual([a.start.ai_alliance,b.start.ai_alliance],[0,1])
        self.assertEqual([a.start.player_is_attacker,b.start.player_is_attacker],[False,True])
        self.assertEqual(a.start.notes,[(10,'private side 0')])
        self.assertEqual(b.start.notes,[(10,'private side 1')])
        self.assertIsNot(a.state.units[0],b.state.units[0])
        self.assertEqual(self.writer.lines,[{'type':'control','take':True,'owner_side':0},
                                           {'type':'control','take':True,'owner_side':1}])
        self.assertEqual(len(list(Path(self.tmp.name).glob('side-*/battle-*.jsonl'))),2)

    async def test_transport_overwrites_model_authority_and_coordinate_convention(self):
        writer=AlexanderWriter(self.writer,self.wire,0)
        writer.write(json.dumps({'type':'orders','orders':[{'cmd':'move','unit':1,'x':2,'y':3,'owner_side':1}]}).encode())
        order=self.writer.lines[0]['orders'][0]
        self.assertEqual(order['owner_side'],0);self.assertEqual(order['coordinate_mode'],3)

    async def test_fallback_marks_failure_and_closes_connection(self):
        await self.begin()
        self.arena.sessions[1].writer.write(b'{"type":"control","take":false}')
        self.assertTrue(self.writer.closed)
        receipt=json.loads((Path(self.tmp.name)/'arena.json').read_text())
        self.assertEqual(receipt['phase'],'failed')
        self.assertIsNone(receipt['qualified_outcome'])

    async def test_pause_end_close_both_and_resume_only_when_started(self):
        await self.begin();tasks=[s.planner for s in self.arena.sessions]
        await self.arena.message({'type':'pause'})
        self.assertTrue(all(t.done() for t in tasks))
        await self.arena.message({'type':'resume'})
        self.assertTrue(all(s.planner is not None for s in self.arena.sessions))
        tasks=[s.planner for s in self.arena.sessions]
        await self.arena.message({'type':'battle_end'})
        self.assertTrue(all(t.done() for t in tasks))
        await self.arena.message({'type':'resume'})
        self.assertTrue(all(s.planner is None for s in self.arena.sessions))

    async def test_teardown_restoration_receipt_is_not_an_ownership_fault_or_winner(self):
        await self.begin()
        event={'type':'control_restored','source':'before-native-battle-end',
               'units':[{'id':1,'side':0,'controller':0},{'id':2,'side':1,'controller':1}]}
        await self.arena.message(event)
        saved=json.loads((Path(self.tmp.name)/'control-restoration-event.json').read_text())
        self.assertEqual(saved,event);self.assertFalse(self.writer.closed)
        self.assertIsNone(self.arena.receipt['qualified_outcome'])
        await self.arena.message({'type':'battle_end'})
        self.assertEqual(self.arena.receipt['phase'],'ended')

    async def test_outcome_uses_finished_engine_sides_not_stale_menu_or_casualty_state(self):
        await self.arena.message({'type':'battle_status','stage':9,'side_result_raw':[0,2]})
        self.assertIsNone(self.arena.receipt['qualified_outcome'])
        await self.begin()
        await self.arena.message({'type':'battle_status','stage':5,'side_result_raw':[0,2]})
        self.assertIsNone(self.arena.receipt['qualified_outcome'])
        await self.arena.message({'type':'battle_end'})
        await self.arena.message({'type':'battle_status','stage':9,'side_result_raw':[2,0],'result_raw':0})
        self.assertEqual(self.arena.receipt['qualified_outcome']['winner_alliance'],0)
        self.assertEqual(self.arena.receipt['phase'],'finished')

    async def test_native_controller_loss_is_a_harness_failure(self):
        await self.begin()
        unit={'id':1,'alliance':0,'name':'test','category':'infantry','class':'heavy','x':0,'y':0,
              'heading':0,'soldiers':30,'max_soldiers':30,'morale':1,'fatigue':0,'raw':{'controller':2}}
        await self.arena.message({'type':'state','t':1,'stage':3,'units':[unit]})
        unit['raw']['controller']=0
        await self.arena.message({'type':'state','t':1.5,'stage':3,'units':[unit]})
        self.assertEqual(self.arena.receipt['fault'],'native controller ownership lost')
        self.assertTrue(self.writer.closed)

    async def test_next_campaign_battle_drops_previous_end_status_and_outcome(self):
        await self.begin()
        await self.arena.message({'type':'battle_end'})
        await self.arena.message({'type':'battle_status','stage':9,'side_result_raw':[0,2],'result_raw':0})
        self.assertIsNotNone(self.arena.receipt['qualified_outcome'])
        await self.arena.message({'type':'battle_start','spectator':True,'side_defenders':[1,0]})
        self.assertEqual(self.arena.receipt['phase'],'battle')
        self.assertIsNone(self.arena.receipt['qualified_outcome'])
        self.assertNotIn('engine_end',self.arena.receipt)
        self.assertNotIn('last_engine_status',self.arena.receipt)
        self.assertEqual([s.start.notes for s in self.arena.sessions],[[],[]])

    async def test_explicit_human_side_order_authority_does_not_require_controller_reassignment(self):
        await self.begin()
        unit={'id':1,'alliance':0,'name':'test','category':'infantry','class':'heavy','x':0,'y':0,
              'heading':0,'soldiers':30,'max_soldiers':30,'morale':1,'fatigue':0,
              'raw':{'controller':0,'model_controlled':True}}
        await self.arena.message({'type':'state','t':1,'stage':3,'units':[unit]})
        self.assertTrue(self.arena.had_control);self.assertIsNone(self.arena.receipt['fault'])
        unit['raw']['model_controlled']=False
        await self.arena.message({'type':'state','t':2,'stage':3,'units':[unit]})
        self.assertEqual(self.arena.receipt['fault'],'native controller ownership lost')

    async def test_withdrawal_permissions_and_refusals_stay_with_the_owning_side(self):
        await self.begin()
        await self.arena.message({'type':'hello','spectator':True,'withdrawal_supported':True})
        def unit(uid,side,allowed):
            return {'id':uid,'alliance':side,'name':'test','category':'infantry','class':'heavy','x':0,'y':0,
                    'heading':0,'soldiers':30,'max_soldiers':30,'morale':1,'fatigue':0,
                    'raw':{'controller':2,'can_withdraw':allowed}}
        await self.arena.message({'type':'state','t':1,'stage':3,'units':[unit(1,0,False),unit(2,1,True)]})
        a,b=self.arena.sessions
        self.assertFalse(a.start.can_withdraw);self.assertTrue(b.start.can_withdraw)
        self.assertEqual(a.general.withdrawal_permissions,{1:False})
        self.assertEqual(b.general.withdrawal_permissions,{2:True})
        refusal={'type':'order_rejected','owner_side':0,'unit':1,'reason':'withdrawal forbidden'}
        await self.arena.message(refusal)
        self.assertEqual(a.general.order_rejections,[refusal])
        self.assertFalse(getattr(b.general,'order_rejections',[]))

    async def test_full_state_capture_and_anomalies_keep_original_packets(self):
        from eb_ai.runtime.watch import BattleWatch
        watch=BattleWatch(Path(self.tmp.name))
        unit={'id':1,'alliance':0,'x':0,'y':0,'soldiers':120,'max_soldiers':120,'action':'moving'}
        for t in (1,1.5,2,32):watch.record({'type':'state','t':t,'units':[dict(unit)]})
        unit['soldiers']=90
        watch.record({'type':'state','t':32.5,'units':[dict(unit)]})
        watch.record({'type':'state','t':33,'units':[]});watch.close()
        rows=[json.loads(l) for l in (Path(self.tmp.name)/'battle-stream.jsonl').read_text().splitlines()]
        alerts=[json.loads(l) for l in (Path(self.tmp.name)/'battle-alerts.jsonl').read_text().splitlines()]
        self.assertEqual(len(rows),6)
        self.assertEqual([r['kind'] for r in alerts],['moving_without_progress','sudden_loss','unit_disappeared'])
        self.assertIn('not proof of death',alerts[-1]['interpretation'])


class OpponentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.general=General();self.writer=Writer();self.faults=[]
        self.arena=Arena([self.general],8,self.writer,io.StringIO(),Path(self.tmp.name),
                         spectator=False,on_fault=lambda:self.faults.append(True))

    async def asyncTearDown(self):
        await self.arena.stop_sessions();self.arena.watch.close();self.tmp.cleanup()

    async def begin(self):
        await self.arena.message({'type':'hello','spectator':False,'withdrawal_supported':True})
        await self.arena.message({'type':'battle_start','spectator':False,'ai_alliance':1,'human_alliance':0,'side_defenders':[1,0]})

    async def test_only_enemy_gets_control_and_own_permissions(self):
        await self.begin()
        self.assertEqual(self.writer.lines,[{'type':'control','take':True,'owner_side':1}])
        unit={'name':'test','category':'infantry','class':'heavy','x':0,'y':0,'heading':0,
              'soldiers':30,'max_soldiers':30,'morale':1,'fatigue':0}
        units=[dict(unit,id=1,alliance=0,raw={'controller':0,'model_controlled':False,'can_withdraw':False}),
               dict(unit,id=2,alliance=1,raw={'controller':2,'model_controlled':True,'can_withdraw':True})]
        await self.arena.message({'type':'state','t':1,'stage':3,'units':units})
        self.assertTrue(self.arena.had_control)
        self.assertEqual(self.general.withdrawal_permissions,{2:True})
        self.assertTrue(self.arena.sessions[0].start.can_withdraw)

    async def test_fault_closes_commander_but_does_not_stop_players_game(self):
        await self.begin()
        await self.arena.message({'type':'bridge_fault','reason':'invalid snapshot'})
        self.assertEqual(self.faults,[True]);self.assertTrue(self.writer.closed)
        self.assertEqual(self.arena.receipt['phase'],'failed')

    async def test_cannot_bind_player_side_and_next_battle_has_fresh_state(self):
        await self.arena.message({'type':'hello','spectator':False})
        with self.assertRaises(ValueError):
            await self.arena.message({'type':'battle_start','spectator':False,'ai_alliance':0,'human_alliance':0})
        await self.begin();old=self.arena.sessions[0];old.start.notes.append((2,'old battle'))
        await self.arena.message({'type':'battle_end'})
        await self.arena.message({'type':'battle_start','spectator':False,'ai_alliance':1,'human_alliance':0})
        self.assertIsNot(old,self.arena.sessions[0]);self.assertEqual(self.arena.sessions[0].start.notes,[])

    async def test_streets_message_populates_town_graph_and_routes(self):
        from rome_ai import town_graph
        await self.arena.message({'type':'hello','spectator':False})
        await self.arena.message({'type':'battle_start','spectator':False,'ai_alliance':1,'human_alliance':0,
            'battle_type':3,'player_is_attacker':False,'map':{'settlement':True,'plaza':[0.0,0.0,32.0]}})
        await self.arena.message({'type':'buildings','items':[{'id':140,'kind':4,'x':0.0,'y':-100.0,'damage':0,'max_hp':500,'flag74':1,'raw':''}]})
        await self.arena.message({'type':'streets','instances':[{'nodes':[[0.0,0.0],[0.0,-90.0],[40.0,-45.0]],
            'links':[[0,1,12.0,90.0],[1,2,10.0,60.0],[2,0,10.0,60.0]]}]})
        start=self.arena.sessions[0].start
        self.assertEqual(len(start.streets),1)
        g=town_graph.for_battle(start)
        self.assertIsNotNone(g)
        self.assertIn('P',g.nodes);self.assertIn('G1',g.nodes)
        routes=town_graph.entrance_routes(g,start.buildings,start.ai_alliance)
        self.assertIn('ROUTES TO THE SQUARE',routes)
        self.assertIn('G1',routes)
        self.assertTrue((Path(self.tmp.name)/'streets.json').exists())

    async def test_walls_raw_message_upgrades_town_graph_to_stone_walls_with_stairs_and_doors(self):
        import struct
        from rome_ai import town_graph
        def pack_plat(x0,y0,x1,y1):
            b=bytearray(0x100)
            struct.pack_into('<4f',b,0xF0,x0,y0,x1,y1)
            return b.hex()
        def pack_link(frm,other,lx,ly,width=0.0):
            b=bytearray(0x38)
            struct.pack_into('<ii2f',b,0x18,frm,other,lx,ly)
            struct.pack_into('<f',b,0x30,width)
            return {'raw':b.hex()}
        await self.arena.message({'type':'hello','spectator':False})
        await self.arena.message({'type':'battle_start','spectator':False,'ai_alliance':1,'human_alliance':0,
            'battle_type':3,'player_is_attacker':False,'map':{'settlement':True,'plaza':[0.0,0.0,32.0]}})
        await self.arena.message({'type':'buildings','items':[
            {'id':10,'kind':4,'x':0.0,'y':-100.0,'damage':100,'max_hp':100,'flag74':1,'raw':''},
            {'id':11,'kind':3,'x':60.0,'y':-100.0,'damage':100,'max_hp':100,'flag74':1,'raw':''},
            {'id':12,'kind':2,'x':30.0,'y':-100.0,'damage':100,'max_hp':100,'flag74':1,'raw':''},
            {'id':13,'kind':2,'x':15.0,'y':-100.0,'damage':10,'max_hp':10,'flag74':1,'raw':''},
        ]})
        await self.arena.message({'type':'streets','instances':[{'nodes':[[0.0,0.0],[0.0,-85.0],[60.0,-85.0]],
            'links':[[0,1,12.0,85.0],[1,2,10.0,60.0],[2,0,10.0,104.0]]}]})
        await self.arena.message({'type':'walls_raw','platforms':[
            {'i':0,'raw':pack_plat(-10.0,-100.0,15.0,-100.0),'links':[
                pack_link(0,1,15.0,-100.0,width=3.0),
                pack_link(0,-1,0.0,-92.0,width=0.0),
            ]},
            {'i':1,'raw':pack_plat(15.0,-100.0,50.0,-100.0),'links':[
                pack_link(1,0,15.0,-100.0,width=3.0),
                pack_link(1,2,50.0,-100.0,width=0.0),
            ]},
            {'i':2,'raw':pack_plat(50.0,-100.0,70.0,-100.0),'links':[
                pack_link(2,1,50.0,-100.0,width=0.0),
                pack_link(2,-1,60.0,-92.0,width=0.0),
            ]},
        ]})
        start=self.arena.sessions[0].start
        g=town_graph.for_battle(start)
        self.assertIsNotNone(g)
        self.assertEqual(g.walls,'stone')
        self.assertIn('G1w',g.nodes);self.assertIn('T1w',g.nodes);self.assertIn('W1',g.nodes)
        # 10-HP corner buttress (id 13 at x=15) filtered out by door link width=3.0
        self.assertEqual([n.building for n in g.nodes.values() if n.kind=='wall'],[12])
        self.assertTrue(any(e.kind=='stairs' and 'T1w' in (e.a,e.b) for e in g.edges))
        self.assertTrue(any(e.kind=='wall' for e in g.edges))
        self.assertTrue((Path(self.tmp.name)/'walls-raw.json').exists())


if __name__=='__main__':unittest.main()
