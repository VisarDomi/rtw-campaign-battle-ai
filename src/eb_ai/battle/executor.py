"""Small classic-port translations around the unchanged tactical executor."""
import math
import re
from rome_ai.executor import Executor
from rome_ai.executor import PHALANX_TOGGLE_S
from rome_ai.protocol import Attack,Move,Withdraw,SpecialAbility

MELEE_DISENGAGE_RESEND_S=2.5
MELEE_DISENGAGE_MIN_DIST_M=20.0
STUCK_MOVE_RESEND_S=12.0
STUCK_MOVE_MIN_DIST_M=10.0
STUCK_MOVE_PROGRESS_M=3.0


class AlexanderExecutor(Executor):
    def _plaza_target(self,group):
        start_map=getattr(self.start,'map',None)
        plaza=getattr(start_map,'plaza',None) if getattr(start_map,'settlement',False) else None
        if not plaza or group.task!='move':return False
        if group.target_point and len(group.target_point)>=2:
            if math.hypot(group.target_point[0]-plaza[0],group.target_point[1]-plaza[1])<=40.0:return True
        if group.path:
            last=group.path[-1]
            if last=='P':return True
            tg=getattr(self.start,'town_graph',None)
            node=(tg.nodes.get(last) if tg is not None and hasattr(tg,'nodes') else None)
            if node is not None and math.hypot(node.x-plaza[0],node.y-plaza[1])<=40.0:return True
        return False

    def _on_plaza(self,u):
        start_map=getattr(self.start,'map',None)
        plaza=getattr(start_map,'plaza',None) if getattr(start_map,'settlement',False) else None
        return bool(plaza and math.hypot(u.x-plaza[0],u.y-plaza[1])<=40.0)

    def _reflexes(self,u,g,o):
        # 0) A withdrawing unit must never be pulled back inside the map by keep_range_m/engage_within_m.
        if g.task=='withdraw' or isinstance(o,Withdraw):return o
        # 1) An attacking unit with 0 ammo cannot shoot: treat it as a melee charge so keep_range_m
        #    never makes an out-of-ammo attacker run away from its target.
        # 2) A unit explicitly ordered to move onto or halt on the town square (plaza) must not be
        #    pulled off the square by a leftover keep_range_m (v18 f9-t3-1; v22 tool_requests).
        dry_attack=g.task=='attack' and u.ammo is not None and u.ammo<=0.0
        holding_plaza=self._plaza_target(g) or (g.task=='halt' and self._on_plaza(u))
        if g.keep_range_m and (dry_attack or holding_plaza):
            g=g.model_copy(update={'keep_range_m':None,**({'melee':True} if dry_attack else {})})
        return super()._reflexes(u,g,o)

    def _modes(self,u,g,now=0.0):
        # Native skirmish mode makes a withdrawing missile unit stop crossing the red line (v21 f0-t19-7),
        # and makes a missile unit holding the town square back off the square (v22 tool_requests).
        if u.ammo is not None and g.skirmish is not False:
            if g.task=='withdraw' or (g.task=='halt' and self._on_plaza(u) and g.skirmish is None):
                g=g.model_copy(update={'skirmish':False})
        return super()._modes(u,g,now)

    def _attack(self,g,units,by_id):
        # Out-of-ammo missile/cavalry units ordered to attack must charge in melee (with intercept),
        # instead of issuing a dry ranged attack or backing off under keep_range_m.
        dry_units=[u for u in units if u.ammo is not None and u.ammo<=0.0 and not g.melee]
        if not dry_units:
            return super()._attack(g,units,by_id)
        normal_units=[u for u in units if not (u.ammo is not None and u.ammo<=0.0 and not g.melee)]
        out={}
        if normal_units:
            out.update(super()._attack(g,normal_units,by_id))
        dry_group=g.model_copy(update={'melee':True,'keep_range_m':None})
        out.update(super()._attack(dry_group,dry_units,by_id))
        return out

    def _phalanx(self,unit,group,order,by_id,now):
        # Withdraw has no `run` field. Upstream consequently treats it as a
        # standing order and re-enables walk-only formations during retreat.
        # Release the formation using the same qualified toggle as a run.
        if isinstance(order,Withdraw):
            if unit.ability_on and now-self.ability_sent.get(unit.id,-1e9)>=PHALANX_TOGGLE_S:
                self.ability_sent[unit.id]=now;self.resend_at[unit.id]=now+1
                return order,[SpecialAbility(unit=unit.id)]
            return order,[]
        return super()._phalanx(unit,group,order,by_id,now)

    def _building(self,reference):
        # Preserve upstream town_graph node-name resolution first (G1/W1/T1); if absent
        # or unresolved, fall back to native building labels (G223/W12/T50).
        if self.start.town_graph is not None:
            found=super()._building(reference)
            if found is not None:return found
        if isinstance(reference,str) and re.fullmatch(r'[GWT]\d+',reference):
            building=self.start.buildings.get(int(reference[1:]))
            if building is not None and building.label==reference:return building
        return super()._building(reference)

    def _changed(self,u,o,now):
        # 1) Melee disengage persistence: in RTW/Alexander a unit locked in melee frequently ignores a
        #    single move/withdraw click, while upstream _changed() only resends when u.action == 'idle'
        #    (observed in v21 tool_requests: cavalry #15 unable to break off).
        if u.action=='melee' and (isinstance(o,Withdraw) or (isinstance(o,Move) and math.hypot(o.x-u.x,o.y-u.y)>MELEE_DISENGAGE_MIN_DIST_M)):
            prev=self.last.get(u.id)
            if prev is not None and now-prev[1]>=MELEE_DISENGAGE_RESEND_S:
                if isinstance(o,Move):key=('move',round(o.x/10),round(o.y/10),o.run,o.facing,o.width)
                else:key=(o.cmd,*o.model_dump(exclude={'cmd','unit'}).values())
                self.last[u.id]=(key,now)
                return True
        # 2) Stuck street/pathfinder kick: when a moving unit stalls with <3 m progress for >=12 s
        #    on a Move (>10 m from target) or non-melee Attack, u.action stays 'moving' so upstream never
        #    resends (observed live in v22/v25/v26 town battles). Re-issue to re-run pathing.
        anchors=getattr(self,'_move_anchors',None)
        if anchors is None:anchors=self._move_anchors={}
        if isinstance(o,(Move,Attack)):
            anchor=anchors.get(u.id)
            if anchor is None or math.hypot(u.x-anchor[1],u.y-anchor[2])>=STUCK_MOVE_PROGRESS_M:
                anchors[u.id]=(now,u.x,u.y)
            elif u.action in ('moving','running') and not getattr(u,'engines',0) and u.category!='siege' \
                    and (isinstance(o,Attack) or math.hypot(o.x-u.x,o.y-u.y)>STUCK_MOVE_MIN_DIST_M):
                prev=self.last.get(u.id)
                if prev is not None and now-anchor[0]>=STUCK_MOVE_RESEND_S and now-prev[1]>=STUCK_MOVE_RESEND_S:
                    if isinstance(o,Move):key=('move',round(o.x/10),round(o.y/10),o.run,o.facing,o.width)
                    else:key=(o.cmd,*o.model_dump(exclude={'cmd','unit'}).values())
                    self.last[u.id]=(key,now);anchors[u.id]=(now,u.x,u.y)
                    return True
        else:
            anchors.pop(u.id,None)
        return super()._changed(u,o,now)
