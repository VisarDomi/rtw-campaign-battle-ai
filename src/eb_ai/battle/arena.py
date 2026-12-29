"""Side-bound upstream sessions for a human opponent or a spectator match.

The trusted transport binds orders to a side. Model output cannot choose its
authority. Failed/fallback runs remain harness failures, never match rankings.
"""
import asyncio
import json
from pathlib import Path
import subprocess
import time
from rome_ai import server as upstream
from rome_ai.protocol import BattleStart, State, Control, TerrainMsg, Crossings, Buildings, BuildingStatus, Streets, WallsRaw, dump
from eb_ai.storage.receipt import atomic_json
from eb_ai.runtime.watch import BattleWatch


class Arena:
    def __init__(self,generals,interval,writer,wire,directory,game_unit=None,game_invocation=None,*,spectator=True,on_fault=None,custom_battle=None):
        from eb_ai.battle.server import AlexanderWriter
        self.directory=Path(directory);self.writer=writer
        self.game_unit=game_unit;self.game_invocation=game_invocation
        self.spectator=spectator;self.on_fault=on_fault
        self.generals=list(generals);self.interval=interval;self.wire=wire;self.capabilities={}
        if len(self.generals)!=(2 if spectator else 1):raise ValueError('Commander count differs from mode')
        self.receipt={'mode':'spectator' if spectator else 'opponent','sides':[0,1] if spectator else [],'started_at':time.time(),
                      'phase':'connecting','qualified_outcome':None,'fault':None}
        self.sessions=[];self.by_side={}
        self.greeted=False;self.started=False
        self.watch=BattleWatch(self.directory);self.had_control=False
        self.autostart=None
        if custom_battle is not None:
            if not spectator or not game_unit:raise ValueError('Native custom battle start is for bound private spectator games')
            from eb_ai.runtime.custom_autostart import CustomAutostart
            self.autostart=CustomAutostart(self,custom_battle,game_unit)
        self.save()

    def create_sessions(self,sides):
        from eb_ai.battle.server import AlexanderWriter
        self.sessions=[];self.by_side={}
        for side,general in zip(sides,self.generals):
            general.can_issue_withdrawal=self.capabilities.get('withdrawal_supported') is True
            general.can_attack_buildings=self.capabilities.get('building_attack_supported') is True
            general.withdrawal_permissions={};general.order_rejections=[]
            session=upstream.BattleSession(general,self.interval,
                    AlexanderWriter(self.writer,self.wire,side,self.fault if self.spectator else None))
            self.sessions.append(session);self.by_side[side]=session

    def save(self):atomic_json(self.directory/'arena.json',self.receipt)

    def fault(self,reason):
        if self.receipt['fault']:return
        self.receipt.update(phase='failed',fault=reason);self.save()
        self.writer.close()
        if not self.spectator:
            # A real player's game continues with vanilla AI. Ending this
            # listener prevents reconnecting and immediately retaking a faulty
            # battle. Neither Requisite nor PartOf stops the parent game here.
            if self.on_fault:self.on_fault()
            return
        # Nonblocking stop avoids waiting on this service's own Before=game
        # ordering. Fence against a different invocation, including after reboot.
        if self.game_unit:
            check=subprocess.run(['systemctl','--user','show',self.game_unit,'--property=InvocationID,ActiveState'],capture_output=True,text=True,timeout=5,check=True)
            props=dict(line.split('=',1) for line in check.stdout.splitlines() if '=' in line)
            if props.get('InvocationID')==self.game_invocation and props.get('ActiveState')=='active':
                subprocess.run(['systemctl','--user','stop','--no-block',self.game_unit],check=True,timeout=5)

    async def message(self,msg):
        self.watch.record(msg)
        kind=msg.get('type')
        if kind=='hello':
            if bool(msg.get('spectator',False))!=self.spectator:raise ValueError('Game authority differs from commander mode')
            self.greeted=True
            self.capabilities=msg
            self.receipt['native_hello']=msg;self.save()
            for general in self.generals:
                general.can_issue_withdrawal=msg.get('withdrawal_supported') is True
                general.can_attack_buildings=msg.get('building_attack_supported') is True
            if self.autostart is not None and not self.autostart.receipt.get('start_reply'):
                self.autostart_task=asyncio.create_task(self.autostart.start())
        elif kind=='campaign_reply' and self.autostart is not None:
            self.autostart.reply(msg)
        elif kind=='battle_start':
            if not self.greeted or bool(msg.get('spectator',False))!=self.spectator:
                raise ValueError('Battle handshake missing or mode differs')
            defenders=msg.get('side_defenders')
            # Normal meeting engagements legitimately have two attackers.
            # A siege still requires one known defender until spatial town
            # classification is available; never invent one for a siege.
            valid=defenders in ([0,1],[1,0]) or (defenders==[0,0] and msg.get('battle_type',2)==2)
            if self.spectator and not valid:raise ValueError('Ambiguous attacker/defender sides')
            side=msg.get('ai_alliance',1);human=msg.get('human_alliance',0)
            if not self.spectator and (type(side) is not int or not 0<=side<8 or side==human):
                raise ValueError('Opposing alliance is ambiguous or is the player')
            sides=[0,1] if self.spectator else [side]
            await self.stop_sessions()
            self.create_sessions(sides)
            for side,session in self.by_side.items():
                start=BattleStart.model_validate(msg).model_copy(deep=True)
                start.ai_alliance=side
                # Upstream flag means our enemy is attacking, relative to the
                # current commander's perspective (not always the human side).
                if valid and side<2:start.player_is_attacker=bool(defenders[side])
                saved=upstream.LOG_DIR
                try:
                    upstream.LOG_DIR=self.directory/('side-'+str(side))
                    upstream.LOG_DIR.mkdir(parents=True,exist_ok=True)
                    session.on_battle_start(start) # synchronous; no global swap across await
                    from eb_ai.battle.executor import AlexanderExecutor
                    session.executor=AlexanderExecutor(session.start)
                finally:upstream.LOG_DIR=saved
                session.writer.write(dump(Control(take=True)))
            self.started=True;self.had_control=False
            # A campaign session can contain many battles. End/status packets
            # retained for the preceding result must not describe the next one.
            self.receipt.pop('engine_end',None)
            self.receipt.pop('last_engine_status',None)
            self.receipt.update(phase='battle',sides=sides,battle_start=msg,qualified_outcome=None);self.save()
            if self.autostart is not None:self.autostart.battle_started()
        elif kind=='state' and self.started:
            own=[u for u in msg['units'] if u['alliance'] in self.by_side]
            controls=[u.get('raw',{}).get('model_controlled',u.get('raw',{}).get('controller')==2) for u in own]
            if not self.spectator and any(u.get('raw',{}).get('model_controlled') is True for u in msg['units'] if u['alliance'] not in self.by_side):
                self.fault('native authority includes an uncontrolled/player alliance');return
            if controls and all(controls):self.had_control=True
            elif self.had_control and not all(controls):
                self.fault('native controller ownership lost');return
            # Older bridges mark only a side's own commanding unit as its
            # general; EB names every general's unit a bodyguard, so the enemy
            # general is visible too (objectives such as kill_general).
            for unit in msg['units']:
                if unit.get('category') in ('cavalry','infantry') and 'bodyguard' in unit.get('name','').lower():unit['category']='general'
            state=State.model_validate(msg)
            for session in self.sessions:
                permissions={u['id']:u.get('raw',{}).get('can_withdraw') for u in msg['units'] if u['alliance']==session.start.ai_alliance}
                session.general.withdrawal_permissions=permissions
                values=set(permissions.values())
                permission=True if values=={True} else False if values=={False} else None
                if session.start.can_withdraw!=permission:
                    session.start.can_withdraw=permission;session.start.briefing=None
                await session.on_state(state.model_copy(deep=True))
            planners=[s.planner for s in self.sessions if s.planner]
            for task in planners:
                if task.done() and not task.cancelled() and task.exception():
                    raise RuntimeError('Commander task failed: '+str(task.exception()))
        elif kind=='pause':
            tasks=[s.planner for s in self.sessions if s.planner]
            for session in self.sessions:session.pause()
            if tasks:await asyncio.gather(*tasks,return_exceptions=True)
            # Cancelled in-flight decisions own a subprocess group; await its
            # close before resume can open a replacement.
            for session in self.sessions:
                close=getattr(session.general,'close',None)
                if close:await close()
        elif kind=='resume' and self.started:
            for session in self.sessions:session.resume();session.writer.write(dump(Control(take=True)))
        elif kind=='battle_status':
            self.receipt['last_engine_status']=msg
            if self.autostart is not None:self.autostart.status(msg)
            results=msg.get('side_result_raw')
            # The native withdrawal case matched these engine side values to
            # the normal results UI: 2=won, 0=lost. Never infer a winner from
            # missing units, casualty counts, a pause, or a result modal alone.
            if self.receipt.get('battle_start') and not self.receipt['fault'] and msg.get('stage') in (6,7,8,9) and results in ([2,0],[0,2]):
                self.receipt['qualified_outcome']={'winner_alliance':results.index(2),'source':'engine-side-results',
                    'stage':msg['stage'],'side_result_raw':results,'result_raw':msg.get('result_raw')}
                self.receipt['phase']='finished'
            self.save()
        elif kind=='map_debug':atomic_json(self.directory/'map-debug.json',msg)
        elif kind=='control_restored':atomic_json(self.directory/'control-restoration-event.json',msg)
        elif kind=='building_debug':atomic_json(self.directory/'building-debug.json',msg)
        elif kind=='bridge_fault':self.fault('native bridge fault: '+str(msg.get('reason')))
        elif kind=='order_rejected':
            side=msg.get('owner_side')
            if side in self.by_side:
                session=self.by_side[side]
                history=getattr(session.general,'order_rejections',[])
                session.general.order_rejections=(history+[msg])[-10:]
                session._log_event('order_rejected',message=msg)
                session.replan.set()
        elif kind=='terrain' and self.started:
            terrain=TerrainMsg.model_validate(msg)
            atomic_json(self.directory/'terrain.json',msg)
            for session in self.sessions:
                session.start.terrain=terrain.model_copy(deep=True)
                session.start.briefing=None
                session._log_event('terrain',terrain=msg)
        elif kind=='crossings' and self.started:
            links=Crossings.model_validate(msg).links
            atomic_json(self.directory/'crossings.json',msg)
            for session in self.sessions:
                session.start.crossings=[dict(c) for c in links]
                session.start.briefing=None
                session._log_event('crossings',links=links)
        elif kind=='buildings' and self.started:
            from rome_ai.siege import locate
            items=Buildings.model_validate(msg).items
            atomic_json(self.directory/'buildings.json',msg)
            for session in self.sessions:
                session.start.buildings,_=locate(items,None)
                session.start.town_graph=None;session.start.briefing=None
                session._log_event('buildings',items=items,position_source='Alexander building+0x30/0x38')
        elif kind=='streets' and self.started:
            instances=Streets.model_validate(msg).instances
            atomic_json(self.directory/'streets.json',msg)
            for session in self.sessions:
                session.start.streets=[dict(i) for i in instances]
                session.start.town_graph=None;session.start.briefing=None
                session._log_event('streets',instances=instances)
        elif kind=='walls_raw' and self.started:
            platforms=WallsRaw.model_validate(msg).platforms
            atomic_json(self.directory/'walls-raw.json',msg)
            for session in self.sessions:
                session.start.wall_platforms=[dict(p) for p in platforms]
                session.start.town_graph=None;session.start.briefing=None
                session._log_event('walls_raw',platforms=platforms)
        elif kind=='building_status' and self.started:
            items=BuildingStatus.model_validate(msg).items
            for session in self.sessions:
                for bid,hp,max_hp,flag,*gate in items:
                    b=session.start.buildings.get(bid)
                    if b:
                        b.damage,b.max_hp,b.flag=hp,max_hp,flag
                        b.open,b.owner=(gate+[-1,-1])[:2]
                session._log_event('building_status',items=items)
        elif kind=='battle_end':
            await self.stop_sessions();self.started=False
            self.receipt.update(phase='ended',engine_end=msg);self.save()

    async def stop_sessions(self):
        tasks=[s.planner for s in self.sessions if s.planner]
        for s in self.sessions:s.stop()
        if tasks:await asyncio.gather(*tasks,return_exceptions=True)
        for s in self.sessions:
            close=getattr(s.general,'close',None)
            if close:await close()

    async def run(self,reader):
        try:
            while line:=await reader.readline():
                await self.message(json.loads(line))
            if self.started:self.fault('bridge disconnected during active spectator battle')
        except asyncio.CancelledError:raise
        except Exception as error:
            self.fault(type(error).__name__+': '+str(error))
            raise
        finally:
            await self.stop_sessions()
            self.watch.close()
            if self.receipt['phase'] not in ('ended','finished','failed'):
                self.receipt.update(phase='disconnected',ended_at=time.time());self.save()
