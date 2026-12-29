#!/usr/bin/env python3
"""Measured building effects from campaign runs: a settlement's own native rows before and after a building
completes (eb_ai/campaign_ledger.py rows, read at consecutive turn starts of its owner).

For each completed building (a new type, or a type one level up) the relative change of each income row and the
change of public order are taken minus the median change of the same faction's settlements that completed nothing
that turn (growth, tax and trade changes every settlement saw). Only settlements with an unchanged owner and tax
level, and a single completion, count.

    building_effects.py --collect     append samples of sessions not collected yet (run_campaign.py does this
                                      before session retention prunes them)
    building_effects.py [--json OUT]  summarize every collected sample
"""
import argparse
import glob
import json
import os
import statistics
import sys

sys.path.insert(0,os.path.join(os.path.dirname(os.path.abspath(__file__)),'..'))
from eb_ai.campaign.ledger import LINES,ORDER_RAISING,ORDER_LOWERING  # noqa: E402
from eb_ai.campaign.building_effects import SAMPLES,summarize  # noqa: E402

ROOT=os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),'..','..'))
ROWS=('farms','taxes','mining','trade')


def turn_states(session):
    """(faction, turn) -> state-0 of that turn (the turn-start read)."""
    out={}
    import sys
    sys.path.insert(0,os.path.join(ROOT,'battle-ai'))
    from eb_ai.storage.session_store import glob_documents
    for _,state in glob_documents(os.path.join(session,'campaign-controller'),'faction-*/turn-*/state-0.json'):
        state=state.get('state') or state
        faction,turn=state.get('faction'),state.get('turn')
        if isinstance(faction,int) and isinstance(turn,int):out[(faction,turn)]=state
    return out


def city_rows(city):
    lines=city.get('ledger_lines');order=city.get('order_lines')
    if not (isinstance(lines,list) and len(lines)==len(LINES)):return None
    rows=dict(zip(LINES,lines))
    if isinstance(order,list) and len(order)==len(ORDER_RAISING+ORDER_LOWERING):
        rows['order']=5*(sum(order[:len(ORDER_RAISING)])-sum(order[len(ORDER_RAISING):]))
    rows['tax']=city.get('tax_level_raw')
    return rows


def levels(city):
    return {b['type']:b.get('level') for b in city.get('buildings') or [] if isinstance(b,dict) and 'type' in b}


def session_samples(session):
    """One sample per single completion, its row changes net of the same faction-turn's control."""
    states=turn_states(session);built=[];control={}
    for (faction,turn),before in states.items():
        after=states.get((faction,turn+1))
        if after is None:continue
        now={c.get('identity'):c for c in after.get('cities') or []}
        for city in before.get('cities') or []:
            later=now.get(city.get('identity'))
            if later is None or later.get('name')!=city.get('name'):continue
            a,b=city_rows(city),city_rows(later)
            if a is None or b is None or a['tax']!=b['tax']:continue
            change={k:(b[k]-a[k])/a[k] for k in ROWS if a[k]>0}
            if 'order' in a and 'order' in b:change['order']=b['order']-a['order']
            old,new=levels(city),levels(later)
            done=[(t,lv) for t,lv in new.items() if t not in old or (isinstance(lv,int) and isinstance(old[t],int) and lv>old[t])]
            if len(done)==1:built.append(((faction,turn),done[0],city.get('name'),change))
            elif not done:control.setdefault((faction,turn),[]).append(change)
    out=[]
    for key,(kind,level),name,change in built:
        others=control.get(key) or []
        net={}
        for k,v in change.items():
            ref=[c[k] for c in others if k in c]
            net[k]=round(v-(statistics.median(ref) if ref else 0),4)
        out.append({'session':os.path.basename(session),'faction':key[0],'turn':key[1],'city':name,'type':kind,'level':level,
                    'controls':len(others),'net_change':net})
    return out


def collect():
    seen=set()
    if os.path.exists(SAMPLES):
        for line in open(SAMPLES):
            try:seen.add(json.loads(line)['session'])
            except (ValueError,KeyError):pass
    from session_retention import loaded_sessions
    loaded=loaded_sessions();added=0
    with open(SAMPLES,'a') as f:
        for session in sorted(glob.glob(os.path.join(ROOT,'runtime','battle-ai','sessions','*'))):
            name=os.path.basename(session)
            if name in seen or not os.path.exists(os.path.join(session,'campaign-controller')):continue
            if name in loaded or '*' in loaded:continue  # its game unit is still loaded: collect once it has finished
            rows=session_samples(session)
            # A session without ledger rows still gets a marker so it is not read again.
            for row in rows or [{'session':name,'empty':True}]:f.write(json.dumps(row,separators=(',',':'))+'\n')
            added+=len(rows)
        f.flush();os.fsync(f.fileno())
    return added


def main():
    parser=argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--collect',action='store_true')
    parser.add_argument('--json')
    args=parser.parse_args()
    if args.collect:
        print(json.dumps({'samples_added':collect(),'file':SAMPLES}));return
    text=json.dumps(summarize(),indent=1,ensure_ascii=False)
    if args.json:
        with open(args.json,'w') as f:f.write(text+'\n')
    print(text)


if __name__=='__main__':
    main()
