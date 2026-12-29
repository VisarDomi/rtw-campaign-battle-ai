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
  return {'faction':u(faction+0xa0),'selected_city':city,'army':army,'diplomacy_raw':[{'faction':j,'words':[u(campaign+0x540+(u(faction+0xa0)*21+j)*0x74+k*4) for k in range(4)]} for j in range(21) if j!=u(faction+0xa0)],'unit_identities':units,'unit_movement_raw':{str(unit):struct.unpack('<f',raw(unit+0x27c,4))[0] for unit in units},'all_card_count':count,'selected_card_count':u(selector+0x18),'selected_cards':[u(u(selector+0x10)+4*i) for i in range(min(20,u(selector+0x18)))],'cards':cards}
 finally:os.close(fd);os.close(pidfd)

async def main(args):
 r=start(root/'runtime/battle-ai/images/live-v1/RomeTW-ALX.exe',args.dll,seconds=600,control=False,port=7778,mode='sp',campaign_observe=True,campaign_factions='all-npc',autoresolve_all=True,test_human_turns=1,reject_player_family=True)
 binding=root/'runtime/battle-ai/knowledge-maintenance-v4-probe-start.json';atomic_json(binding,r);case=Path(r['run']);result={'phase':'running','model_calls':0,'scope':'Private diplomacy/visibility audit, native friendly merging and disband; no model calls','unit':r['unit'],'invocation':r['invocation']};auto=None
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
    result['diplomacy']=await client.request(context,'diplomacy')
    result['visibility_audit']=await client.request(context,'visibility_audit')
    result['contacts']=await client.request(context,'nearby_targets')
    if not all(v['state_unchanged'] for v in result['visibility_audit']['viewers']):raise RuntimeError('Observer changed native knowledge')
    if not sum(v['own_field_actors_on_map'] for v in result['visibility_audit']['viewers']):raise RuntimeError('Map-proxy character binding has no positive field actor')
    atomic_json(case/'knowledge-maintenance.json',result)
    city=next(c for c in (await client.request(context,'cities'))['cities'] if c['garrison_units']>3)
    await client.request(context,'select_city',city=city['id']);await asyncio.sleep(.5)
    result['wrong_identity_refusal']=await client.request(context,'open_garrison',city=city['id'],identity=city['identity']^4,require_ok=False)
    if result['wrong_identity_refusal'].get('invoked'):raise RuntimeError('Unowned garrison view invoked')
    result['view_request']=await client.request(context,'open_garrison',city=city['id'],identity=city['identity'],require_ok=False)
    if not result['view_request'].get('ok'):raise RuntimeError('Native garrison tab unavailable')
    await asyncio.sleep(.5)
    result['city']=city;result['before']=inspect(r)
    for relation in result['diplomacy']['relations']:
     rawrow=next(row['words'] for row in result['before']['diplomacy_raw'] if row['faction']==relation['faction'])
     if relation['state']!={0:'alliance',200:'peace',600:'war'}[rawrow[1]] or relation['trade_rights']!=bool(rawrow[2]&1) or relation['military_access']!=bool(rawrow[2]&2) or relation['met']!=bool(rawrow[3]&1):raise RuntimeError('Independent own diplomatic matrix mismatch')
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
    result['army_inventory_before']=await client.request(context,'armies')
    result['characters_before']=await client.request(context,'characters')
    vision=await client.request(context,'vision');grid=[]
    for value,length in vision['runs']:grid.extend([value]*length)
    actors=[c for c in result['characters_before']['characters'] if c['x']==city['x'] and c['y']==city['y'] and c['kind']==5]
    actor=next((c for c in actors if c['id']==city.get('governor',{}).get('character_id')),actors[0] if actors else None)
    if actor is None:raise RuntimeError('No owned general for bounded movement comparison')
    candidates=[p for p in actor['move_candidates'] if grid[p['y']*vision['width']+p['x']]==2]
    target=min(candidates,key=lambda p:(abs(p['x']-city['x'])+abs(p['y']-city['y']),p['x'],p['y']))
    result['target']=target
    units=next(a['units'] for a in result['army_inventory_before']['armies'] if a['identity']==selected['army_identity'])
    kept=[i for i,u in enumerate(units) if not u['general_record_identity']][-2:]
    if len(kept)!=2:raise RuntimeError('Need two ordinary units to retain')
    mask=sum(1<<i for i in range(len(units)) if i not in kept);result['unit_mask']=mask;result['kept_unit_identities']=[units[i]['identity'] for i in kept]
    quote=await client.request(context,'garrison_move_options',city=city['id']);result['movement_quote']=quote
    expected=hashlib.sha256(struct.pack('<'+'I'*len(units),*[u['identity'] for u in units])).hexdigest()
    if expected!=quote['roster_sha256']:raise RuntimeError('Independent roster hash mismatch')
    arguments={'unit_mask':mask,'roster_sha256':quote['roster_sha256'],'city':city['id'],'identity':city['identity'],'army_identity':selected['army_identity'],'unit_count':selected['unit_count'],'allow_empty_city':False,'x':target['x'],'y':target['y']}
    result['movement_guard_refusals']=[]
    for change in [{'unit_mask':(1<<len(units))-1,'allow_empty_city':False},{'roster_sha256':'0'*64},{'unit_mask':1<<len(units)},{'army_identity':selected['army_identity']^4},{'unit_count':0},{'x':1.5},{'x':city['x'],'y':city['y']}]:
     refused=await client.request(context,'move_garrison',require_ok=False,**(arguments|change));result['movement_guard_refusals'].append(refused)
     if refused.get('ok') or refused.get('invoked'):raise RuntimeError('Invalid group move invoked')
    result['move_request']=await client.request(context,'move_garrison',require_ok=False,**arguments)
    if not result['move_request'].get('ok'):raise RuntimeError('Native group movement refused; no replay')
    wanted=set(result['before']['unit_identities'])-set(result['kept_unit_identities']);observations=[];deadline=time.monotonic()+60;match=None
    while time.monotonic()<deadline:
     inventory=await client.request(context,'armies');characters=await client.request(context,'characters');cities=await client.request(context,'cities')
     armies=[a for a in inventory['armies'] if {u['identity'] for u in a['units']}==wanted]
     moved=[c for c in characters['characters'] if armies and c.get('army_identity')==armies[0]['identity'] and (c['x'],c['y'])==(target['x'],target['y'])]
     observations.append({'army_count':len(inventory['armies']),'matching_armies':len(armies),'matching_characters':len(moved)})
     if moved:
      result['army_inventory_after']=inventory;result['characters_after']=characters;result['cities_after']=cities;match=moved[0];break
     await asyncio.sleep(.2)
    result['observations']=observations
    if match is None:raise RuntimeError('Native unit group did not reach the requested tile; no replay')
    before_units={u['identity']:u['campaign_soldiers'] for a in result['army_inventory_before']['armies'] for u in a['units']}
    after_units={u['identity']:u['campaign_soldiers'] for a in result['army_inventory_after']['armies'] for u in a['units']}
    if before_units!=after_units:raise RuntimeError('Native group movement changed the owned troop census')
    old_actor=next((c for c in result['characters_before']['characters'] if c['identity']==match['identity']),None)
    result['movement_points']={'before':old_actor.get('movement') if old_actor else None,'after':match['movement'],'same_native_character':old_actor is not None}
    if old_actor is None or not 0<=match['movement']<old_actor['movement']:raise RuntimeError('Exact movement-point consumption remains unqualified')
    if next(c for c in result['cities_after']['cities'] if c['identity']==city['identity'])['garrison_units']!=2:raise RuntimeError('Exact two-unit garrison was not retained')
    before_mp={u['identity']:u['movement_points'] for a in result['army_inventory_before']['armies'] for u in a['units']}
    after_mp={u['identity']:u['movement_points'] for a in result['army_inventory_after']['armies'] for u in a['units']}
    result['unit_movement']={str(i):{'before':before_mp[i],'after':after_mp[i],'selected':i in wanted,'independent_before_raw':result['before']['unit_movement_raw'][str(i)]} for i in result['before']['unit_identities']}
    for identity,values in result['unit_movement'].items():
     if values['before'] is None or values['after'] is None or abs(values['before']-values['independent_before_raw'])>.0006:raise RuntimeError('Native per-unit movement field not independently qualified')
     if values['selected']:
      if not 0<=values['after']<values['before']:raise RuntimeError('Selected unit movement budget did not decrease')
     elif values['before']!=values['after']:raise RuntimeError('Retained garrison movement budget changed')
    atomic_json(case/'knowledge-maintenance.json',result)
    first_actor=match;first_ids=wanted
    # Free the single southern exit before testing a second extraction.
    choices=[p for p in first_actor['move_candidates'] if (p['x'],p['y'])!=(city['x'],city['y']) and abs(p['x']-city['x'])+abs(p['y']-city['y'])>1]
    choices.sort(key=lambda p:(p['x']!=first_actor['x'],p['y']))
    result['clear_exit_attempts']=[];moved_exit=None
    for destination in choices:
     reply=await client.request(context,'move_character',character=first_actor['id'],identity=first_actor['identity'],**{k:destination[k] for k in ('x','y')},require_ok=False)
     result['clear_exit_attempts'].append({'destination':destination,'reply':reply})
     if reply.get('ok'):moved_exit=destination;break
     if reply.get('invoked'):raise RuntimeError('Unconfirmed exit-clearance move; no replay')
    if moved_exit is None:raise RuntimeError('No legal field-army exit-clearance route')
    deadline=time.monotonic()+45
    while time.monotonic()<deadline:
     fresh=(await client.request(context,'characters'))['characters'];current=next(c for c in fresh if c['identity']==first_actor['identity'])
     if (current['x'],current['y'])==(moved_exit['x'],moved_exit['y']):first_actor=current;break
     await asyncio.sleep(.2)
    else:raise RuntimeError('Exit-clearance move did not arrive; no replay')
    fresh_city=next(c for c in (await client.request(context,'cities'))['cities'] if c['identity']==city['identity'])
    await client.request(context,'select_city',city=fresh_city['id']);await asyncio.sleep(.2)
    await controller.await_interactive_map(context)
    await client.request(context,'open_garrison',city=fresh_city['id'],identity=city['identity']);await asyncio.sleep(.3)
    quote=await client.request(context,'garrison_move_options',city=fresh_city['id'])
    inventory=await client.request(context,'armies');remaining=next(a for a in inventory['armies'] if a.get('garrison_city_identity')==city['identity'])
    second_id=remaining['units'][0]['identity'];second_target=min(quote['targets'],key=lambda p:abs(p['x']-first_actor['x'])+abs(p['y']-first_actor['y']))
    result['second_split']=await client.request(context,'move_garrison',city=fresh_city['id'],identity=city['identity'],army_identity=remaining['identity'],unit_count=len(remaining['units']),unit_mask=1,roster_sha256=quote['roster_sha256'],allow_empty_city=False,**second_target)
    deadline=time.monotonic()+45;second_actor=None
    while time.monotonic()<deadline:
     inventory=await client.request(context,'armies');characters=await client.request(context,'characters')
     field=next((a for a in inventory['armies'] if {u['identity'] for u in a['units']}=={second_id} and not a.get('garrison_city_identity')),None)
     second_actor=next((c for c in characters['characters'] if field and c.get('army_identity')==field['identity'] and (c['x'],c['y'])==(second_target['x'],second_target['y'])),None)
     if second_actor:break
     await asyncio.sleep(.2)
    if not second_actor:raise RuntimeError('Second native field split did not arrive; no replay')
    first_actor=next(c for c in characters['characters'] if c['identity']==first_actor['identity'])
    result['join_before']={'source':second_actor,'target':first_actor,'units':sorted(first_ids|{second_id})}
    await client.request(context,'select_character',character=second_actor['id']);await asyncio.sleep(.1)
    result['join']=await client.request(context,'join_army',character=second_actor['id'],identity=second_actor['identity'],target=first_actor['id'],target_identity=first_actor['identity'],require_ok=False)
    if not result['join'].get('ok'):raise RuntimeError('Native friendly join refused; no replay')
    deadline=time.monotonic()+45;merged=None
    while time.monotonic()<deadline:
     inventory=await client.request(context,'armies')
     merged=next((a for a in inventory['armies'] if {u['identity'] for u in a['units']}==first_ids|{second_id}),None)
     if merged:break
     await asyncio.sleep(.2)
    if merged is None:raise RuntimeError('Friendly group merge effect not confirmed; no replay')
    result['merged_army']=merged
    atomic_json(case/'knowledge-maintenance.json',result)
    remaining=next(a for a in inventory['armies'] if a.get('garrison_city_identity')==city['identity'])
    disband=await client.request(context,'disband_options',army_identity=remaining['identity']);result['disband_quote']=disband
    chosen=next((u for u in disband['options'] if u['enabled']),None)
    if chosen is None:raise RuntimeError('No native eligible retained garrison unit')
    protected=await client.request(context,'disband_options',army_identity=merged['identity'])
    bodyguard=next((u for u in protected['options'] if u['validation']==2),None)
    if bodyguard:
     result['protected_bodyguard_refusal']=await client.request(context,'disband_unit',army_identity=merged['identity'],identity=bodyguard['identity'],roster_sha256=protected['roster_sha256'],require_ok=False)
     if result['protected_bodyguard_refusal'].get('invoked'):raise RuntimeError('Named bodyguard was disbanded')
    await client.request(context,'select_city',city=city['id']);await asyncio.sleep(.2)
    await controller.await_interactive_map(context)
    await client.request(context,'open_garrison',city=city['id'],identity=city['identity']);await asyncio.sleep(.3)
    before_delete={u['identity']:u['campaign_soldiers'] for a in inventory['armies'] for u in a['units']};result['disband_before']=before_delete
    result['disband']=await client.request(context,'disband_unit',army_identity=remaining['identity'],identity=chosen['identity'],roster_sha256=disband['roster_sha256'],require_ok=False)
    if not result['disband'].get('ok'):raise RuntimeError('Native unit disband effect refused/uncertain; no replay')
    after_delete=await client.request(context,'armies');actual={u['identity']:u['campaign_soldiers'] for a in after_delete['armies'] for u in a['units']}
    expected=dict(before_delete);expected.pop(chosen['identity'])
    if actual!=expected:raise RuntimeError('Disband changed more than the exact selected unit')
    result['disband_after']=after_delete;result['phase']='knowledge-maintenance-qualified';break
 except BaseException as error:result.update(phase='failed',error=type(error).__name__+': '+str(error))
 finally:
  if auto:auto.cancel();await asyncio.gather(auto,return_exceptions=True)
  atomic_json(case/'knowledge-maintenance.json',result);result['cleanup_confirmed']=stop(expected_unit=r['unit'],expected_invocation=r['invocation'])['cleanup_confirmed'];atomic_json(case/'knowledge-maintenance.json',result)
 print(json.dumps({k:result.get(k) for k in ['phase','error','cleanup_confirmed']}),flush=True)
 return 0 if result['phase']=='knowledge-maintenance-qualified' and result['cleanup_confirmed'] else 1
if __name__=='__main__':
 parser=argparse.ArgumentParser(description='Bounded private diplomacy/visibility, military merge and native disband qualification; no model calls.')
 parser.add_argument('--seed',type=Path,required=True);parser.add_argument('--dll',type=Path,required=True);parser.add_argument('--faction',type=int,choices=range(1,20),default=5)
 sys.exit(asyncio.run(main(parser.parse_args())))
