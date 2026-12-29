#!/usr/bin/env python3
"""Watch one private model campaign closely, one line per event worth a look.

    watch_campaign.py NAME [--gap 60]

NAME is the run name given to run_campaign.py (runtime/battle-ai/NAME-start.json, NAME.log).
Prints: faction turns slower than --gap seconds, the stretch since the last faction turn when it
grows past twice --gap, dialogs during Eleutheroi's native turn other than routine battles,
finished rounds, errors in the driver log, and the driver's end. Read-only; exits with the driver.
"""
import argparse,json,os,subprocess,sys,time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'battle-ai'/'src'))
from eb_ai.storage.session_store import stream_records
ROUTINE={('prebattle_auto_resolve_button',),('post_battle_confirm',),('prebattle_auto_resolve_button','prebattle_fight_button')}


def main():
    parser=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('name');parser.add_argument('--gap',type=float,default=60)
    args=parser.parse_args()
    start=json.loads((ROOT/'runtime/battle-ai'/(args.name+'-start.json')).read_text())
    case=Path(start['run']);log=ROOT/'runtime/battle-ai'/(args.name+'.log');unit='eb-ai-driver-'+args.name
    transport=case/'campaign-transport'
    def emit(*a):print(time.strftime('%H:%M:%S'),*a,flush=True)
    pos=lpos=0;last=time.time();label='start';warned=0;seen=set();sent={};rounds=set()
    while True:
        active=subprocess.run(['systemctl','--user','is-active','--quiet',unit]).returncode==0
        if log.exists():
            with log.open() as f:f.seek(lpos);data=f.read();lpos=f.tell()
            for line in data.splitlines():
                if line.startswith('Model faction'):
                    gap=time.time()-last
                    if gap>args.gap:emit(f'slow: {gap:.0f}s from "{label}" to "{line}"')
                    last=time.time();label=line;warned=0
                elif 'Error' in line or 'Traceback' in line or line.startswith('{"phase"'):emit('log:',line[:300])
        for pos,r in stream_records(transport,pos):
                m=r['message']
                if 'sent_at' in r:sent[m.get('request')]=m
                elif m.get('type')=='campaign_encounter' and m.get('choices'):
                    q=sent.get(m.get('request'),{});key=(q.get('serial'),tuple(m['choices']))
                    if q.get('faction')==20 and key not in seen and tuple(m['choices']) not in ROUTINE:
                        seen.add(key);emit(f"Eleutheroi-turn dialog, turn {q.get('turn')}: {m['choices']}")
        for name in os.listdir(case):
            if name.startswith('campaign-round-') and name.endswith('-audit.json') and name not in rounds:rounds.add(name);emit('round done:',name)
        idle=time.time()-last
        if active and idle>args.gap*2*(warned+1):warned+=1;emit(f'no new faction turn for {idle:.0f}s after "{label}"')
        if not active:emit('driver stopped');return
        time.sleep(2)


if __name__=='__main__':main()
