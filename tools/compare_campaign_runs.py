#!/usr/bin/env python3
"""Settlements per faction at the same turns across retained private runs.

Reads only the audits each run already wrote (native-turn-N-audit.json from
the native-AI control driver, campaign-initial/round-N audits from the model
driver). Usage: compare_campaign_runs.py LABEL=SESSION_DIR [LABEL=DIR ...]
A label may list several directories joined by '+' (one lineage in episodes).
"""
import argparse
import glob
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'src'))
from eb_ai.campaign.factions import FACTIONS


def audits(directory):
    """turn -> {faction id: settlements}"""
    result={}
    for path in glob.glob(str(Path(directory)/'*audit*.json')):
        try:value=json.loads(Path(path).read_text())
        except (OSError,ValueError):continue
        value=value.get('snapshot',value)
        if 'factions' not in value or 'turn' not in value:continue
        result[value['turn']]={f['id']:f['settlements'] for f in value['factions']}
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runs',nargs='+')
    parser.add_argument('--json',type=Path)
    args=parser.parse_args();runs={}
    for item in args.runs:
        label,_,paths=item.partition('=')
        merged={}
        for path in paths.split('+'):merged.update(audits(path))
        runs[label]=merged
    turns=sorted(set.intersection(*(set(r) for r in runs.values())))
    report={'turns':turns,'runs':{}}
    for label,data in runs.items():
        rows={}
        for turn in turns:
            counts=data[turn]
            rows[turn]={'human_arche':counts.get(0),'playable_npc_total':sum(v for k,v in counts.items() if k not in (0,20)),
                'eleutheroi':counts.get(20),'by_faction':{FACTIONS[k][1] if k<20 else 'Eleutheroi':v for k,v in sorted(counts.items())}}
        report['runs'][label]=rows
    for turn in turns:
        print('turn',turn)
        for label in runs:
            row=report['runs'][label][turn]
            print('  %-12s Arche %3s  other playable %4s  Eleutheroi %4s'%(label,row['human_arche'],row['playable_npc_total'],row['eleutheroi']))
    if args.json:args.json.write_text(json.dumps(report,indent=2)+'\n')


if __name__=='__main__':main()
