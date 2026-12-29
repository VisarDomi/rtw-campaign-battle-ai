"""Ancillaries: effects and exclusions from EB's export_descr_ancillaries.txt, and the transfers to offer.

A general's ancillaries move to another general of the same stack as the player drags them onto his icon
(the user, 2026-12-15); the engine's own transfer (bridge transfer_ancillary -> 0x5A6E44) refuses a full
receiver (8), a duplicate, a faction-excluded one and any exclusion clash. The harness offers only transfers
those rules allow, so the models can make good generals (faction leader and heir first).
"""
MAX_ANCILLARIES=8


def parse(raw:str)->dict:
    """name -> {'effects': {attribute: value}, 'excluded': [...], 'exclude_cultures': [...], 'unique': bool}."""
    out={};current=None
    for line in raw.splitlines():
        text=line.split(';',1)[0].strip()
        if not text:continue
        word,_,rest=text.partition(' ');rest=rest.strip()
        if word=='Ancillary' and rest:
            current={'effects':{},'excluded':[],'exclude_cultures':[],'unique':False};out[rest]=current
        elif current is None:continue
        elif word=='Effect':
            parts=rest.split()
            if len(parts)==2:
                try:current['effects'][parts[0]]=current['effects'].get(parts[0],0)+int(parts[1])
                except ValueError:pass
        elif word=='ExcludedAncillaries':current['excluded']=[x.strip() for x in rest.split(',') if x.strip()]
        elif word=='ExcludeCultures':current['exclude_cultures']=[x.strip() for x in rest.split(',') if x.strip()]
        elif word=='Unique':current['unique']=True
    return out


def describe(name:str,reference:dict)->str:
    entry=(reference or {}).get(name)
    if not entry or not entry['effects']:return name
    return name+' ('+', '.join(f"{k} {'+' if v>0 else ''}{v}" for k,v in entry['effects'].items())+')'


def clashes(name:str,held:list,reference:dict)->bool:
    """True when the receiver's ancillaries and this one exclude each other (either side's list)."""
    entry=(reference or {}).get(name) or {}
    for other in held:
        if other in entry.get('excluded',[]) or name in ((reference or {}).get(other) or {}).get('excluded',[]):return True
    return False


def transfers(characters:list,reference:dict)->list:
    """(giver, receiver, ancillary) for own named generals in the same stack where the engine's rules allow it."""
    # A general who joined another's stack reports no army of his own (army_identity 0) but stands on the leader's
    # tile, as do generals in one settlement's garrison (2026-12-15, cheap-ancillary-4r-v1): group by tile; the
    # engine still checks the stack itself.
    out=[];stacks={}
    for c in characters:
        if isinstance(c.get('ancillaries'),list) and c.get('kind')==5 and c.get('x') is not None:stacks.setdefault((c['x'],c['y']),[]).append(c)
    for members in stacks.values():
        for giver in members:
            for receiver in members:
                if giver is receiver or len(receiver['ancillaries'])>=MAX_ANCILLARIES:continue
                for name in giver['ancillaries']:
                    if name in receiver['ancillaries'] or clashes(name,receiver['ancillaries'],reference):continue
                    out.append((giver,receiver,name))
    return out
