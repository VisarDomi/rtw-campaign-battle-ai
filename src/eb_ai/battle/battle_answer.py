"""Battle answers as edits of the current plan, not a rewrite from scratch.

The upstream Plan is a full replacement every few seconds. Written in full
(and, for Codex, with every optional field spelled out as null) a plan is
~6 KB of JSON; one schema slip and the CLI makes the model write all of it
again. Here the model names the groups of its current plan that carry on
unchanged and writes only new or changed groups; omitted fields take the
Plan's defaults. The result is merged into an ordinary upstream Plan, so the
executor, reflexes and reports are unchanged.
"""
from __future__ import annotations
import copy
import json

from typing import get_args
from pydantic import BaseModel,Field,ValidationError

from rome_ai.plan import GroupOrder,Plan,Reflex,ReflexOrderType,RouteRequest,Task,UnitGroup

CURRENT_PLAN='YOUR CURRENT PLAN'

ANSWER_FORMAT=('\n\nANSWER FORMAT (edits of your current plan): put the name of every group of YOUR CURRENT PLAN '
    'that should carry on exactly as it is in keep (a kept group also keeps its progress: fired reflexes stay '
    'fired, a flank attack under way carries on). In groups, write only new groups and groups you change '
    '(a group with the name of a current group replaces it; a unit you put in a new or changed group leaves '
    'its old group). Current groups that are neither kept nor rewritten are dismissed. With no current plan, '
    'every group goes in groups. Leave out every optional field you do not need: it takes its default. '
    'unit_groups left out keeps the current ones. intent and note are always required: intent at most 20 words, note at most 15 words. '
    'Put every conditional or timed reaction in reflexes (use event.type="after" for timed steps); never emit lookahead. '
    'Keep reflex targets and conditions concise and omit every field equal to its default. '
    'If an order or tool you need does not exist, say what you would want in tool_requests (it is collected for the developers).\n')


REFLEX_ORDER_TYPES=set(get_args(ReflexOrderType))
TASKS=set(get_args(Task))
DIRECTIONS=('front','left','right','rear')


def normalize_answer_payload(payload):
    """Repair common schema slips in a model's edit answer before strict validation, reporting each change.
    Unknown reflex order types are dropped instead of failing the whole plan (two failed plans hand the army to
    native AI): DeepSeek none wrote order.type='attack_from' on a reflex."""
    notes=[]
    if not isinstance(payload,dict):return payload,notes
    payload=copy.deepcopy(payload)
    def fix_target(reflex,field,where):
        target=reflex.get(field)
        if not isinstance(target,dict):return
        kind=target.get('kind')
        if kind not in ('self','any','units','groups'):
            if isinstance(kind,str) and kind.strip():
                notes.append(where+': '+field+'.kind '+repr(kind)+' treated as a group name')
                target['kind']='groups';target.setdefault('groups',[kind.strip()])
            else:
                # Missing/invalid kind: default 'any' (the model meant all of that side)
                target['kind']='any'
                notes.append(where+': '+field+'.kind '+repr(kind)+' replaced by "any"')
        if isinstance(target.get('groups'),str):
            target['groups']=[target['groups']]
            notes.append(where+': '+field+'.groups string wrapped in a list')
        if isinstance(target.get('units'),int) and not isinstance(target.get('units'),bool):
            target['units']=[target['units']]
            notes.append(where+': '+field+'.units number wrapped in a list')
    def fix_reflex(reflex,where):
        if not isinstance(reflex,dict):return reflex
        for field in ('ally_target','enemy_target'):fix_target(reflex,field,where)
        event=reflex.get('event')
        if isinstance(event,dict):
            etype=event.get('type')
            if isinstance(etype,str):
                low=etype.strip().lower()
                if low=='enemy_routed':
                    event['type']='routed';event.setdefault('side','enemy')
                    notes.append(where+': event.type "enemy_routed" treated as "routed" (side=enemy)')
                elif low=='ally_routed':
                    event['type']='routed';event.setdefault('side','ally')
                    notes.append(where+': event.type "ally_routed" treated as "routed" (side=ally)')
                elif low.startswith('routed:') or low.startswith('routed '):
                    event['type']='routed'
                    if 'side' not in event:
                        event['side']='ally' if 'ally' in low or 'own' in low else 'enemy'
                    notes.append(where+': event.type '+repr(etype)+' treated as "routed" (side='+str(event['side'])+')')
        order=reflex.get('order')
        if not isinstance(order,dict):return reflex
        kind=order.get('type')
        if kind not in REFLEX_ORDER_TYPES:
            alias={'attack_from':'attack','charge':'attack','pursue':'attack','counterattack':'attack',
                   'intercept':'attack','engage':'attack','retreat':'withdraw','flee':'withdraw',
                   'guard':'hold','stand':'hold','defend':'hold','stop':'hold'}.get(
                kind.strip().lower() if isinstance(kind,str) else kind)
            if alias:
                order['type']=alias
                if alias=='attack' and order.get('attack_from') not in DIRECTIONS:order.pop('attack_from',None)
                notes.append(where+': order.type '+repr(kind)+' treated as '+repr(alias))
                kind=alias
            else:
                notes.append(where+': ignored unknown order.type '+repr(kind))
                return None
        if kind in ('attack','move','fall_back','hold','halt','withdraw'):
            if order.get('attack_from') not in (None,)+DIRECTIONS:
                order.pop('attack_from',None)
                notes.append(where+': ignored invalid attack_from')
        if 'target_point' in order and order['target_point'] is not None:
            tp=order['target_point']
            if not (isinstance(tp,list) and len(tp)==2 and all(isinstance(v,(int,float)) and not isinstance(v,bool) for v in tp)):
                order.pop('target_point',None)
                notes.append(where+': ignored malformed target_point '+repr(tp)[:60])
        if isinstance(event,dict) and 'zone' in event and event['zone'] is not None:
            z=event['zone']
            if not (isinstance(z,list) and len(z)==3 and all(isinstance(v,(int,float)) and not isinstance(v,bool) for v in z)):
                event.pop('zone',None)
                notes.append(where+': ignored malformed zone '+repr(z)[:60])
        try:Reflex.model_validate(reflex)
        except Exception as exc:
            notes.append(where+': ignored invalid reflex: '+str(exc)[:180]);return None
        return reflex
    if not isinstance(payload.get('intent'),str):
        payload['intent']='';notes.append('intent missing/not a string: defaulted to empty')
    if 'note' in payload and payload.get('note') is None:
        payload['note']='';notes.append('note null: defaulted to empty')
    if 'keep' in payload and payload.get('keep') is None:
        payload['keep']=[];notes.append('keep null: defaulted to []')
    elif isinstance(payload.get('keep'),str):
        payload['keep']=[payload['keep']];notes.append('keep string wrapped in a list')
    if isinstance(payload.get('keep'),list):
        cleaned=[k for k in payload['keep'] if isinstance(k,str) and k.strip()]
        if len(cleaned)!=len(payload['keep']):payload['keep']=cleaned
    if 'groups' in payload and payload.get('groups') is None:
        payload['groups']=[];notes.append('groups null: defaulted to []')
    for field,limit in (('intent',180),('note',140)):
        value=payload.get(field)
        if isinstance(value,str) and len(value)>limit:
            payload[field]=value[:limit];notes.append(field+' shortened to '+str(limit)+' chars')
    groups=payload.get('groups')
    if isinstance(groups,list):
        for gi,group in enumerate(groups):
            if not isinstance(group,dict):continue
            name=str(group.get('name') or '#'+str(gi))
            if isinstance(group.get('unit_ids'),int) and not isinstance(group.get('unit_ids'),bool):
                group['unit_ids']=[group['unit_ids']];notes.append('group '+name+': unit_ids number wrapped in a list')
            elif isinstance(group.get('unit_ids'),str) and group['unit_ids'].strip().lstrip('-').isdigit():
                group['unit_ids']=[int(group['unit_ids'])];notes.append('group '+name+': unit_ids numeric string wrapped in a list')
            if group.get('task') not in TASKS:
                raw_task=group.get('task')
                task_alias={'attack_from':'attack','hold':'halt','stop':'halt'}.get(raw_task)
                if not task_alias and isinstance(raw_task,str):
                    low=raw_task.lower()
                    task_alias='attack' if 'attack' in low or 'charge' in low else 'move' if 'move' in low else 'halt'
                task_alias=task_alias or 'halt'
                notes.append('group '+name+': task '+repr(raw_task)+' treated as '+repr(task_alias))
                group['task']=task_alias
            if group.get('attack_from') not in (None,)+DIRECTIONS:
                group['attack_from']='front'
                notes.append('group '+name+': invalid attack_from replaced by front')
            # Guard 2D coordinates (v23 f2-t40-13: target_point=[19.0] passed Pydantic list[float] and
            # crashed rome_ai/executor.py:_target_xy with IndexError).
            def is_xy(pt):
                return isinstance(pt,list) and len(pt)==2 and all(isinstance(v,(int,float)) and not isinstance(v,bool) for v in pt)
            if group.get('target_point') is not None and not is_xy(group['target_point']):
                notes.append('group '+name+': dropped malformed target_point '+repr(group['target_point'])[:60]+' (needs [x, y])')
                group.pop('target_point',None)
            if isinstance(group.get('waypoints'),list):
                good_wp=[p for p in group['waypoints'] if is_xy(p)]
                if len(good_wp)!=len(group['waypoints']):
                    notes.append('group '+name+': dropped '+str(len(group['waypoints'])-len(good_wp))+' malformed waypoint(s)')
                    if good_wp:group['waypoints']=good_wp
                    else:group.pop('waypoints',None)
            if isinstance(group.get('positions'),list):
                if not all(is_xy(p) for p in group['positions']):
                    notes.append('group '+name+': dropped malformed positions (each needs [x, y])')
                    group.pop('positions',None)
            if group.get('task')=='withdraw':
                # Withdrawing units must leave the map cleanly: keep_range_m, engage_within_m,
                # skirmish=True, and reflexes/lookahead reflexes override Withdraw with in-map Move
                # orders and trap units at the red line (observed live in v21 f0-t19-7 for 10+ min).
                stripped=[]
                for k in ('keep_range_m','engage_within_m'):
                    if group.get(k) is not None:group.pop(k,None);stripped.append(k)
                if group.get('reflexes'):group.pop('reflexes',None);stripped.append('reflexes')
                if isinstance(group.get('lookahead'),list):
                    la=[e for e in group['lookahead'] if not (isinstance(e,dict) and e.get('reflex'))]
                    if len(la)!=len(group['lookahead']):group['lookahead']=la;stripped.append('lookahead reflexes')
                if group.get('skirmish') is True:group['skirmish']=False;stripped.append('skirmish=true')
                if stripped:notes.append('group '+name+': cleared '+', '.join(stripped)+' on withdraw so units leave the map cleanly')
            reflexes=group.get('reflexes')
            if isinstance(reflexes,list):
                kept=[]
                for ri,reflex in enumerate(reflexes):
                    fixed=fix_reflex(reflex,'reflex '+name+'['+str(ri)+']')
                    if fixed is not None:kept.append(fixed)
                group['reflexes']=kept
            lookahead=group.pop('lookahead',None)
            if isinstance(lookahead,list) and lookahead:
                if group.get('task')!='withdraw':
                    existing=group.get('reflexes') if isinstance(group.get('reflexes'),list) else []
                    seen={json.dumps(r,sort_keys=True,separators=(',',':')) for r in existing if isinstance(r,dict)}
                    promoted=0;dups=0
                    for li,entry in enumerate(lookahead[:3]):
                        if isinstance(entry,dict) and isinstance(entry.get('reflex'),dict):
                            fixed=fix_reflex(entry['reflex'],'lookahead '+name+'['+str(li)+']')
                            if fixed is not None:
                                key=json.dumps(fixed,sort_keys=True,separators=(',',':'))
                                if key in seen:dups+=1
                                else:existing.append(fixed);seen.add(key);promoted+=1
                    if existing:group['reflexes']=existing
                    if promoted:notes.append('lookahead '+name+': promoted '+str(promoted)+' reflex(es) into reflexes')
                    if dups:notes.append('lookahead '+name+': dropped '+str(dups)+' entries duplicating a reflex')
                notes.append('lookahead '+name+': dropped unused lookahead prose')
            # Salvage optional field slips (e.g. DeepSeek emitted keep_range_m: "]"): drop/reset the invalid
            # optional field or reflex entry with a note instead of failing the whole plan.
            for _ in range(12):
                try:GroupOrder.model_validate(group);break
                except ValidationError as exc:
                    changed=False
                    for err in exc.errors():
                        loc=err.get('loc') or ()
                        if len(loc)>=2 and loc[0] in ('reflexes','lookahead') and isinstance(loc[1],int):
                            key,idx=loc[0],loc[1];items=group.get(key)
                            if isinstance(items,list) and 0<=idx<len(items):
                                notes.append('group '+name+': dropped invalid '+str(key)+' entry '+str(idx)+': '+str(err.get('msg'))[:100])
                                del items[idx];changed=True
                        elif loc and loc[0] not in ('name','unit_ids','task') and loc[0] in group:
                            field=loc[0]
                            notes.append('group '+name+': removed invalid field '+str(field)+' = '+repr(group.get(field))[:60]+' ('+str(err.get('msg'))[:80]+')')
                            group.pop(field,None);changed=True
                    if not changed:break
        # Drop placeholder groups with missing or empty unit_ids (v22 f17-t19-3: {'name':'withdrawal','task':'halt'}).
        cleaned_groups=[]
        for gi,group in enumerate(groups):
            if not isinstance(group,dict):cleaned_groups.append(group);continue
            uids=group.get('unit_ids')
            if not isinstance(uids,list) or not uids:
                gname=str(group.get('name') or '#'+str(gi))
                notes.append('group '+gname+': dropped group with missing/empty unit_ids')
                continue
            cleaned_groups.append(group)
        groups=cleaned_groups
        # Deduplicate unit_ids across groups in the same answer (26/1041 plans in v18 round 4 placed
        # the same unit in two groups, causing conflicting executor orders). Later group wins, matching merge().
        claimed=set();deduped=[]
        for group in reversed(groups):
            if not isinstance(group,dict) or not isinstance(group.get('unit_ids'),list):
                deduped.append(group);continue
            uids=group['unit_ids']
            kept_idx=[i for i,u in enumerate(uids) if u not in claimed]
            if len(kept_idx)!=len(uids):
                gname=str(group.get('name') or '?')
                dups=[u for u in uids if u in claimed]
                notes.append('group '+gname+': removed duplicate unit_ids '+str(dups)+' already claimed by a later group')
                if not kept_idx:
                    notes.append('group '+gname+': dropped empty group after deduplication')
                    continue
                group['unit_ids']=[uids[i] for i in kept_idx]
                if isinstance(group.get('positions'),list) and len(group['positions'])==len(uids):
                    group['positions']=[group['positions'][i] for i in kept_idx]
            claimed.update(group['unit_ids'])
            deduped.append(group)
        deduped.reverse()
        payload['groups']=deduped
    unit_groups=payload.get('unit_groups')
    if isinstance(unit_groups,list):
        cleaned_ug=[]
        for ui,ug in enumerate(unit_groups):
            if not isinstance(ug,dict) or not isinstance(ug.get('name'),str) or not ug['name'].strip():
                notes.append('unit_groups['+str(ui)+']: dropped malformed entry')
                continue
            units=ug.get('units')
            if units is None:
                ug['units']=[]
                notes.append('unit_groups '+ug['name']+': normalized null units to []')
            elif isinstance(units,int) and not isinstance(units,bool):
                ug['units']=[units]
                notes.append('unit_groups '+ug['name']+': wrapped scalar units into list')
            elif isinstance(units,list):
                valid=[u for u in units if isinstance(u,int) and not isinstance(u,bool)]
                if len(valid)!=len(units):
                    ug['units']=valid
                    notes.append('unit_groups '+ug['name']+': dropped non-integer unit ids')
            else:
                ug['units']=[]
                notes.append('unit_groups '+ug['name']+': normalized invalid units to []')
            cleaned_ug.append(ug)
        payload['unit_groups']=cleaned_ug
    return payload,notes


class BattleAnswer(BaseModel):
    intent:str=Field(description='One short sentence (at most 20 words): the overall idea of the plan')
    note:str=Field(default='',description='A short note (at most 15 words) to yourself for your next plans')
    keep:list[str]=Field(default_factory=list,description='Names of groups of YOUR CURRENT PLAN that carry on unchanged')
    groups:list[GroupOrder]=Field(default_factory=list,description='New or changed groups only')
    unit_groups:list[UnitGroup]|None=Field(default=None,description='Named sets of units for reflex targets; left out = keep the current ones')
    route_requests:list[RouteRequest]|None=None
    tool_requests:list[str]|None=Field(default=None,description='Optional: a tool or order you wished you had for this '
        'situation, one short sentence each (reviewed by the developers; it does nothing now)')


def compact_schema(model=BattleAnswer):
    """JSON schema with only the truly required fields required: optional
    fields are left out of the answer rather than written as null."""
    schema=copy.deepcopy(model.model_json_schema())
    def visit(value):
        if isinstance(value,dict):
            value.pop('default',None);value.pop('title',None)
            if value.get('type')=='object':value['additionalProperties']=False
            for item in value.values():visit(item)
        elif isinstance(value,list):
            for item in value:visit(item)
    visit(schema)
    defs=schema.get('$defs')
    if isinstance(defs,dict):
        go=defs.get('GroupOrder')
        if isinstance(go,dict) and isinstance(go.get('properties'),dict):
            go['properties'].pop('lookahead',None)
        defs.pop('Lookahead',None)
    return schema


def merge(previous:Plan|None,answer:BattleAnswer):
    """The full Plan this answer stands for, and notes about parts of it that were ignored."""
    notes=[]
    current={group.name:group for group in (previous.groups if previous else [])}
    new_names={group.name for group in answer.groups}
    moved={unit for group in answer.groups for unit in group.unit_ids}
    groups=[]
    for name in dict.fromkeys(answer.keep):
        if name in new_names:continue
        group=current.get(name)
        if group is None:
            notes.append('keep: '+json.dumps(name)+' is not a group of your current plan; ignored');continue
        if moved & set(group.unit_ids):
            # A reassigned unit leaves its kept group; a free formation keeps its other points.
            keep=[i for i,unit in enumerate(group.unit_ids) if unit not in moved]
            if not keep:continue
            data=group.model_dump()
            data['unit_ids']=[group.unit_ids[i] for i in keep]
            if group.positions is not None and len(group.positions)==len(group.unit_ids):
                data['positions']=[group.positions[i] for i in keep]
            group=GroupOrder.model_validate(data)
        groups.append(group)
    groups.extend(answer.groups)
    unit_groups=answer.unit_groups if answer.unit_groups is not None else (previous.unit_groups if previous else None)
    plan=Plan(intent=answer.intent,note=answer.note,groups=groups,unit_groups=unit_groups,route_requests=answer.route_requests)
    return plan,notes


def current_plan(report):
    """The current plan shown in a battle report (None before the first plan)."""
    at=report.find(CURRENT_PLAN)
    if at<0:return None
    start=report.find('{',at)
    data,_=json.JSONDecoder().raw_decode(report[start:])
    data.setdefault('note','')
    return Plan.model_validate(data)
