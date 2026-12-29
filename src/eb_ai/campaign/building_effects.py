"""Measured building effects (battle-ai/tools/building_effects.py collects the samples from finished runs):
the median change of a settlement's own native rows when a building completed, net of the same faction's
settlements that completed nothing that turn. Frozen into each session's building reference at creation."""
import json
import os
import statistics

SAMPLES=os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),'..','..','runtime','battle-ai','building-effect-samples.jsonl'))
MIN_SAMPLES=3


def summarize(path=SAMPLES):
    table={}
    if os.path.exists(path):
        with open(path) as stream:
            for line in stream:
                try:s=json.loads(line)
                except ValueError:continue
                if s.get('empty'):continue
                entry=table.setdefault(f"{s['type']} {s['level']}",{})
                for k,v in s['net_change'].items():entry.setdefault(k,[]).append(v)
    out={}
    for name,rows in sorted(table.items()):
        effect={}
        for k,values in rows.items():
            if len(values)<MIN_SAMPLES:continue
            m=statistics.median(values)
            if k=='order':
                if m:effect['public_order_points']=round(m,1)
            elif abs(m)>=0.01:effect[k+'_change_percent']=round(100*m,1)
        out[name]={'samples':max(len(v) for v in rows.values()) if rows else 0,**({'measured':effect} if effect else {})}
    return {'v':1,'scope':'Median change of a settlement\'s own native rows from the turn before a building completed to the turn after, '
            'net of the same faction\'s settlements that completed nothing that turn; same owner and tax level; single completions. '
            'Effects need at least '+str(MIN_SAMPLES)+' samples.','effects':out}
