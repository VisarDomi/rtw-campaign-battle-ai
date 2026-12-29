"""Stops the harness cannot explain end the run with their evidence.

Every slow stage, stall or refusal is a bug until its cause is known (docs/campaign-harness-issues.md,
"Backstops"). A wait that ends because nothing changes is a normal outcome only when the stop has a cause the
engine is known to produce, named with its evidence; anything else raises UnexplainedStop, so the run stops at
the moment the evidence is still in the game instead of carrying on past an unknown state.
"""
import json

# The engine stops a moving army or agent next to another faction's army or settlement (zone of control): the
# diplomat at Damaskos (2026-12-16, turn 61, an Eleutheroi army two tiles away), the join beside Damaskos
# (cheap-natural-x15, turn 255, the city one tile away).
ZONE_OF_CONTROL_TILES=2
# A step costs at least this many movement points; less left means the mover is out of movement for the turn
# (cheap-natural-x15 turn 255: two tiles cost 40.7 of 80).
MIN_STEP_POINTS=10


class UnexplainedStop(RuntimeError):
    def __init__(self,what,evidence):
        self.what=what;self.evidence=evidence
        super().__init__(what+'; the cause is not one the harness knows, so the run stops here for its root cause. Evidence: '+
                         json.dumps(evidence,sort_keys=True,default=str)[:6000])


def distance(a,b):
    return max(abs(a[0]-b[0]),abs(a[1]-b[1]))


def foreign_beside(contacts,x,y,own_faction,exclude=(),reach=ZONE_OF_CONTROL_TILES):
    """Other factions' armies and settlements the faction sees within reach of (x,y)."""
    return [{'kind':t.get('kind'),'faction':t.get('faction'),'name':t.get('name'),'x':t['x'],'y':t['y'],'tiles':distance((t['x'],t['y']),(x,y))}
            for t in contacts if t.get('kind') in ('army','city') and t.get('faction')!=own_faction and 'x' in t
            and (t.get('faction'),t.get('id')) not in exclude and distance((t['x'],t['y']),(x,y))<=reach]


def stop_cause(mover,contacts,own_faction,start=None,exclude=()):
    """The known cause of a mover that stopped short with nothing left queued, or None.
    mover: the character as read now (x, y, movement); start: (x, y, movement) before the order."""
    if mover is None or mover.get('x') is None:return None
    beside=foreign_beside(contacts,mover['x'],mover['y'],own_faction,exclude)
    if beside:return {'cause':'zone-of-control','beside':beside}
    if (mover.get('movement') or 0)<MIN_STEP_POINTS:
        return {'cause':'movement-spent','movement':mover.get('movement')}
    return None


def mover_evidence(mover,start=None):
    keys=('id','identity','name','x','y','movement','moving','route_points','route_destination','queued_route_segments',
          'queued_route_destination','native_order_type','order_idle')
    return {'now':{k:(mover or {}).get(k) for k in keys} if mover else None,'start':start}
