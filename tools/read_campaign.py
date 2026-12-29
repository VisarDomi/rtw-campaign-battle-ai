#!/usr/bin/env python3
"""One read-only campaign snapshot from an exact owned private game."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'src'))
from eb_ai.runtime.session import properties,boot_binding
from eb_ai.campaign.state import snapshot,UnstableCampaignState
from eb_ai.campaign.script import snapshot as script_snapshot
from eb_ai.storage.receipt import atomic_json


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--details',action='store_true',help='Also record all faction army strengths and city queues for round-to-round analysis')
    parser.add_argument('--script',action='store_true',help='Independently audit the compiled EBscript and native scheduler')
    parser.add_argument('--leader-traits',action='store_true',help='Candidate independent current-leader trait audit; does not alter the army/city snapshot schema')
    parser.add_argument('--controller-policies',action='store_true',help='Independently audit native controller types and city automation without issuing orders')
    args=parser.parse_args();record=json.loads(args.session.read_text());run=Path(record['run'])
    output=args.output.absolute()
    if not output.is_relative_to(run) or output.resolve()!=output:raise RuntimeError('Output must stay inside the owned run')
    before=properties(record['unit'])
    if before.get('ActiveState')!='active' or before.get('InvocationID')!=record['invocation']:
        raise RuntimeError('The exact game invocation is not active')
    if record.get('boot',{}).get('id',boot_binding()['id'])!=boot_binding()['id']:
        raise RuntimeError('Session belongs to another boot')
    if hashlib.sha256(Path(record['image']).read_bytes()).hexdigest()!=record['image_sha256']:
        raise RuntimeError('Session image pin changed')
    candidates=[]
    for line in subprocess.check_output(['wmctrl','-lp'],text=True).splitlines():
        parts=line.split(None,4)
        if len(parts)==5 and parts[4]=='Rome: Total War - Alexander':
            pid=int(parts[2])
            if before['ControlGroup'] in Path(f'/proc/{pid}/cgroup').read_text():candidates.append(pid)
    if len(candidates)!=1:raise RuntimeError('Expected exactly one owned native game window')
    pid=candidates[0];pidfd=os.pidfd_open(pid);memory=None
    try:
        memory=os.open(f'/proc/{pid}/mem',os.O_RDONLY)
        for attempt in range(3):
            try:
                value=snapshot(lambda address,count:os.pread(memory,count,address),details=args.details)
                if value is None:raise RuntimeError('Campaign is not loaded; no campaign audit is qualified')
                break
            except UnstableCampaignState:
                if attempt==2:raise
                time.sleep(.05)
        after=properties(record['unit'])
        if select.select([pidfd],[],[],0)[0] or any(after.get(k)!=before.get(k) for k in ('InvocationID','ControlGroup','ActiveState')):
            raise RuntimeError('Game identity changed during the read')
        receipt={'scope':'read-only candidate campaign boundary; no orders','unit':record['unit'],
                 'invocation':record['invocation'],'native_pid':pid,'recorded_at':time.time(),'snapshot':value,'read_attempts':attempt+1}
        if args.script:receipt['background_script']=script_snapshot(lambda a,n:os.pread(memory,n,a))
        if args.leader_traits:
            import re
            from eb_ai.campaign.objectives import decode,code
            from eb_ai.campaign.leaders import snapshot as leaders_snapshot
            sys.path.insert(0,str(Path(record['project_root'])/'scripts'))
            from core import resolve
            packet=json.loads((Path(record['model_data'])/'data/campaign-objectives.json').read_text())
            source=packet['sources']['traits'];data=resolve(Path(record['game_root']),source['path']).read_bytes()
            if hashlib.sha256(data).hexdigest()!=source['sha256']:raise RuntimeError('Leader trait definitions changed from the frozen campaign packet')
            known=set(re.findall(r'^Trait\s+(\w+)',code(decode(data)),re.M))
            receipt['leaders']=leaders_snapshot(lambda a,n:os.pread(memory,n,a),known_traits=known)
            receipt['leaders']['definitions_sha256']=source['sha256']
            if (receipt['leaders']['turn'],receipt['leaders']['current_faction'])!=(value['turn'],value['current_faction']):
                raise UnstableCampaignState('Campaign boundary changed between independent army and leader observations')
        if args.controller_policies:
            from eb_ai.campaign.policies import snapshot as policy_snapshot
            receipt['controller_policies']=policy_snapshot(lambda a,n:os.pread(memory,n,a))
            if (receipt['controller_policies']['turn'],receipt['controller_policies']['current_faction'])!=(value['turn'],value['current_faction']):
                raise UnstableCampaignState('Policy and army audit boundaries differ')
        final=properties(record['unit'])
        if select.select([pidfd],[],[],0)[0] or any(final.get(k)!=before.get(k) for k in ('InvocationID','ControlGroup','ActiveState')):
            raise RuntimeError('Game identity changed before publishing the complete audit')
        atomic_json(output,receipt);print(json.dumps(receipt))
    finally:
        if memory is not None:os.close(memory)
        os.close(pidfd)


if __name__=='__main__':main()
