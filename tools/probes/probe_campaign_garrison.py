#!/usr/bin/env python3
import argparse,asyncio,hashlib,json,os,struct,subprocess,sys,time
from pathlib import Path
root=Path(__file__).resolve().parents[2];sys.path.insert(0,str(root/'battle-ai'))
from eb_ai.runtime.session import start,stop,properties
from eb_ai.storage.receipt import atomic_json
from eb_ai.campaign.client import CampaignClient
from eb_ai.campaign.controller import CampaignController
from eb_ai.campaign.bootstrap import load_campaign
from eb_ai.campaign.validation import end_human_turn

def inspect(r):
 state=properties(r['unit']);pids=[]
 if state.get('InvocationID')!=r['invocation'] or state.get('ActiveState')!='active':raise RuntimeError('Wrong invocation')
 for line in subprocess.check_output(['wmctrl','-lp'],text=True).splitlines():
  x=line.split(None,4)
  if len(x)==5 and x[4]=='Rome: Total War - Alexander' and state['ControlGroup'] in Path('/proc',x[2],'cgroup').read_text():pids.append(int(x[2]))
 if len(pids)!=1:raise RuntimeError('Wrong native window')
 fd=os.open('/proc/'+str(pids[0])+'/mem',os.O_RDONLY);pidfd=os.pidfd_open(pids[0])
 def raw(a,n):return os.pread(fd,n,a)
 def u(a):return struct.unpack('<I',raw(a,4))[0]
 try:
  campaign=u(u(0x27381f0));faction=u(campaign+0x22c);selector=u(0x2738480);city=u(selector+0x16c);army=u(city+0x40)
  if u(city+0x194)!=faction or u(army+0x54)!=faction:raise RuntimeError('Unowned selected garrison')
  count=u(army+0x64)
  if not 1<count<=20:raise RuntimeError('Expected multiple units')
  units=[u(u(army+0x5c)+i*4) for i in range(count)];cards=[];count=u(selector+0x3c)
  if count>256:raise RuntimeError('Unbounded card list')
  for i in range(count):
   card=u(u(selector+0x34)+4*i);data=raw(card,0x314);words=struct.unpack('<'+str(len(data)//4)+'I',data)
   cards.append({'card':card,'vtable':words[0],'flags':data[0x28],'type':words[0x30],'unit_matches':[{'offset':hex(j*4),'unit':v} for j,v in enumerate(words) if v in units],'words_300_3a0':[hex(v) for v in words[0xc0:0xe8]]})
  return {'faction':u(faction+0xa0),'selected_city':city,'army':army,'unit_identities':units,'all_card_count':count,'selected_card_count':u(selector+0x18),'selected_cards':[u(u(selector+0x10)+4*i) for i in range(min(20,u(selector+0x18)))],'cards':cards}
 finally:os.close(fd);os.close(pidfd)

async def main(args):
 r=start(root/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=600,control=False,port=7778,mode='sp',campaign_observe=True,campaign_factions='all-npc',autoresolve_all=True,test_human_turns=1,reject_player_family=True)
 binding=root/'runtime/battle-ai/garrison-selection-qualified-probe-start.json';atomic_json(binding,r);case=Path(r['run']);result={'phase':'running','model_calls':0,'scope':'Owned garrison-view/card selection only; no army movement or model calls','unit':r['unit'],'invocation':r['invocation']};auto=None
 d=json.loads((root/'runtime/battle-ai/development-state.json').read_text());d.update(updated_at=time.time(),active_case=r['run'],unit=r['unit'],invocation=r['invocation'],execution_session=None,cleanup_confirmed=False,current_test={'milestone':'garrison-card-readonly-probe','seconds':600,'replay_after_reboot':False});atomic_json(root/'runtime/battle-ai/development-state.json',d)
 print(json.dumps({'case':r['run'],'binding':str(binding)}),flush=True)
 try:
  seed=args.seed;data=seed.read_bytes();result['seed_sha256']=hashlib.sha256(data).hexdigest();(case/'mutable/EB/saves/AI_cards.sav').write_bytes(data)
  async with asyncio.timeout(480),CampaignClient(r,case/'campaign-transport') as client:
   auto=asyncio.create_task(client.autoresolve_unmanaged_battles());await load_campaign(client,binding,'AI_cards.sav',root/'battle-ai/tools/start_campaign.py')
   while not client.campaign_state:await asyncio.sleep(.1)
   state=client.campaign_state;await end_human_turn(client,human=state['faction'],turn=state['turn'],expected_count=1,limit=1,receipt_path=case/'blocked-player-end.json')
   controller=CampaignController(client,case/'probe-controller',turn_seconds=60)
   while True:
    context=await asyncio.wait_for(client.ready.get(),120)
    if not context.get('managed'):continue
    await controller.await_interactive_map(context)
    if context['faction']!=args.faction:await controller.execute(context,{'kind':'end_turn'});continue
    city=next(c for c in (await client.request(context,'cities'))['cities'] if c['garrison_units']>1)
    await client.request(context,'select_city',city=city['id']);await asyncio.sleep(.5)
    result['wrong_identity_refusal']=await client.request(context,'open_garrison',city=city['id'],identity=city['identity']^4,require_ok=False)
    if result['wrong_identity_refusal'].get('invoked'):raise RuntimeError('Unowned garrison view invoked')
    result['view_request']=await client.request(context,'open_garrison',city=city['id'],identity=city['identity'],require_ok=False)
    if not result['view_request'].get('ok'):raise RuntimeError('Native garrison tab unavailable')
    await asyncio.sleep(.5)
    result['city']=city;result['before']=inspect(r)
    result['native_before']=await client.request(context,'garrison_selection',city=city['id'])
    before=result['native_before']
    result['select_request']=await client.request(context,'select_garrison_all',city=city['id'],identity=city['identity'],army_identity=before['army_identity'],from_selected_count=before['selected_count'],require_ok=False)
    if not result['select_request'].get('ok'):raise RuntimeError('Native select-all refused')
    await asyncio.sleep(.5)
    result['after']=inspect(r);result['native_after']=await client.request(context,'garrison_selection',city=city['id'])
    selected=result['native_after']
    if set(selected['units'])!=set(result['before']['unit_identities']) or len(selected['units'])!=len(result['before']['unit_identities']):raise RuntimeError('Selected units do not exactly match owned garrison')
    result['refusals']=[]
    base={'city':city['id'],'identity':city['identity'],'army_identity':selected['army_identity'],'from_selected_count':selected['selected_count']}
    for change in [{'identity':city['identity']^4},{'army_identity':selected['army_identity']^4},{'from_selected_count':0}]:
     refused=await client.request(context,'select_garrison_all',require_ok=False,**(base|change));result['refusals'].append(refused)
     if refused.get('ok') or refused.get('invoked'):raise RuntimeError('Invalid garrison selection invoked')
    unchanged=await client.request(context,'garrison_selection',city=city['id'])
    if unchanged['units']!=selected['units']:raise RuntimeError('Refused selection changed the selected unit set')
    result['phase']='selection-qualified';break
 except BaseException as error:result.update(phase='failed',error=type(error).__name__+': '+str(error))
 finally:
  if auto:auto.cancel();await asyncio.gather(auto,return_exceptions=True)
  atomic_json(case/'garrison-cards.json',result);result['cleanup_confirmed']=stop(expected_unit=r['unit'],expected_invocation=r['invocation'])['cleanup_confirmed'];atomic_json(case/'garrison-cards.json',result)
 print(json.dumps({k:result.get(k) for k in ['phase','error','cleanup_confirmed']}),flush=True)
 return 0 if result['phase']=='selection-qualified' and result['cleanup_confirmed'] else 1
if __name__=='__main__':
 parser=argparse.ArgumentParser(description='Bounded private garrison-card and stock selection qualification; no army orders or model calls.')
 parser.add_argument('--seed',type=Path,required=True);parser.add_argument('--dll',type=Path,required=True);parser.add_argument('--faction',type=int,choices=range(1,20),default=5)
 sys.exit(asyncio.run(main(parser.parse_args())))
