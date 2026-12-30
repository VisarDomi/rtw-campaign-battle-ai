"""Subscription-backed battle decisions via Codex, without coding tools/agents.

The upstream Plan, battlefield descriptions and tactical executor are reused.
The CLI receives text game state only and returns schema-constrained JSON. It
cannot issue game orders itself; the existing executor validates/translates it.
"""
from __future__ import annotations
import asyncio
import copy
import json
import logging
from pathlib import Path
import shutil
import time
import uuid

from rome_ai.general import _ensure_briefing,_user_message
from rome_ai.plan import Plan
from eb_ai.battle.briefing import system_prompt
from eb_ai.storage.receipt import atomic_json
from eb_ai.transport.codex_transport import request_json,close_process
from eb_ai.transport.model_choice import backend,binary,request_timeout
from eb_ai.battle.battle_answer import ANSWER_FORMAT,BattleAnswer,compact_schema,merge,normalize_answer_payload
from eb_ai.battle import battle_objective

log=logging.getLogger(__name__)


def strict_schema(schema=None):
    result=copy.deepcopy(Plan.model_json_schema() if schema is None else schema)
    def visit(value):
        if isinstance(value,dict):
            value.pop('default',None)
            if value.get('type')=='object':
                value['additionalProperties']=False
                value['required']=list(value.get('properties',{}))
            for item in value.values():visit(item)
        elif isinstance(value,list):
            for item in value:visit(item)
    visit(result)
    return result


class CodexGeneral:
    rules=''
    strategy=''

    def __init__(self,model='gpt-6-luna',effort='low',directory=Path('runtime/battle-ai/commander'),timeout=None,directive='',objective=None,allow_failover=True,session_key=None):
        self.backend=backend(model)
        self.opencode_http=self.backend=='opencode'
        self.bin=binary(model)
        if not self.bin and not self.opencode_http:raise RuntimeError({'claude-code':'Claude Code','opencode':'OpenCode'}.get(self.backend,'Codex')+' CLI is not installed')
        self.model=model;self.effort=effort;self.timeout=timeout or request_timeout(model,effort);self.proc=None
        self.allow_failover=allow_failover;self.last_model=model;self.last_effort=effort;self.last_failover=[]
        # OpenCode Go models use the direct HTTP transport (stable session header + effort "none" + no CLI startup).
        # A per-instance key keeps one battle's commander calls on the same conversation; CampaignGeneral overrides it per faction.
        self._explicit_session_key=session_key is not None
        self.session_key=session_key or ('commander:'+str(model))
        self.directive=directive
        # Codex needs every field required; the other backends answer with
        # edits of the current plan in a compact schema (battle_answer.py).
        self.answer_format='full' if self.backend=='codex' else 'edit'
        self.answer_notes=[]
        # The campaign's objective for this battle (battle_objective.py) and
        # the men each unit had when first seen, for the per-report status.
        self.objective=objective;self.start_units={}
        self.can_issue_withdrawal=False;self.can_attack_buildings=False;self.withdrawal_permissions={};self.order_rejections=[]
        self.directory=Path(directory).absolute();self.directory.mkdir(parents=True,exist_ok=True)
        from eb_ai.storage.session_store import schema_file
        self.schema=schema_file(self.directory,strict_schema() if self.answer_format=='full' else compact_schema())

    async def close(self):
        await close_process(self)

    async def plan(self,start,state,previous):
        _ensure_briefing(start,state)
        call=self.directory/uuid.uuid4().hex;call.mkdir()
        instructions=call/'instructions.txt'
        retreat=('Behave as a general: try to win, but preserve the surviving force by ordering a real withdrawal '
                 'when the battle is desperate and further fighting is pointless. Do not endlessly kite after deciding the battle is lost. '
                 'Do not declare a balanced, largely intact army defeated merely because it faces pikes or walls. '
                 'First use support, positioning, available siege equipment and defensive terrain. '
                 'Retreat should follow substantial losses or a concrete untenable position, rather than fear of the enemy roster. '
                 'task=withdraw is supported only for units explicitly permitted in the report. '
                 'If the engine forbids withdrawal (including an army caught after a prior campaign retreat), fight; '
                 'do not fake an escape by walking off the map. '
                 if self.can_issue_withdrawal else 'Withdrawal is not qualified by this connected bridge. Do not request it. ')
        instructions.write_text(system_prompt(self.rules,start.briefing,self.strategy,edit_answers=self.answer_format=='edit')+
            '\n\nYou command only alliance '+str(start.ai_alliance)+' inside Europa Barbarorum. '
            'Return the battle Plan JSON only, written as compact minified JSON with no prose or markdown. No computer tools, files, commands or coding work. '
            'Battle time is elapsed simulation time, never a countdown or a decision deadline. '
            'No remaining battle time has been supplied; do not invent one. '
            'An issued plan is intent, not proof of execution: use reported unit actions and actual building health. '
            'Do not call a gate weakened unless its reported health has fallen. '
            'The Alexander adapter supports move, attack and halt. '+retreat+
            'To move onto a town square without backing off, use task=move, target_point=[px,py] (or path ending at P), skirmish=false, and omit keep_range_m and engage_within_m; once on the square, task=halt with skirmish=false and fire_at_will=true holds in place while shooting nearby foes. '
            'To disengage a unit from melee (e.g. cavalry cycle-charging), order task=move away (>20 m) with run=true; the executor automatically repeats the break-off order until the unit frees itself. '+
            ('Attack enemy gates, walls and towers with task=attack_building, target_building and their actual building ID. '
             'A move point beside a gate only positions a unit; it does not order a ram to attack. '
             'A ram carrier may operate its existing ram by attacking a gate. Set skirmish=false and '
             'fire_at_will=false for its operating group. Protect the approach with the rest of the army. '
             'You may divide the army into independent approaches and assign different gates or wall sections '
             'when terrain, available equipment and force balance justify it. Use move waypoints to stage '
             'an approach, then attack_building on the intended target; do not assume one group must use the nearest gate. '
             if self.can_attack_buildings else 'Do not request building attacks. ')+
            'Adding, picking up or dropping siege equipment is unqualified; do not request drop_equipment. '
            'Rally and abilities other than reported phalanx/schiltrom toggles are unavailable.\n'+
            ('\nCommander objective for this session: '+self.directive+'\n' if self.directive else '')+
            battle_objective.instructions(self.objective)+
            (ANSWER_FORMAT if self.answer_format=='edit' else ''))
        prompt=_user_message(start,state,previous)
        if prompt.startswith('Battle time '):prompt=prompt.replace('Battle time ','Elapsed battle time ',1)
        if self.can_issue_withdrawal:
            permissions={u.id:self.withdrawal_permissions.get(u.id) for u in state.units if u.alliance==start.ai_alliance}
            vals=set(permissions.values())
            if vals=={True}:prompt+='\nENGINE WITHDRAWAL PERMISSION: all units allowed\n'
            elif vals=={False}:prompt+='\nENGINE WITHDRAWAL PERMISSION: all units forbidden\n'
            elif vals=={None}:prompt+='\nENGINE WITHDRAWAL PERMISSION: all units unknown (not permission)\n'
            else:prompt+='\nENGINE WITHDRAWAL PERMISSION (true=allowed, false=forbidden, null=unknown; unknown is not permission): '+json.dumps(permissions)+'\n'
        if self.order_rejections:prompt+='\nRecent native order refusals: '+json.dumps(self.order_rejections[-10:])+'\n'
        if self.objective is not None:
            for unit in state.units:self.start_units.setdefault(unit.id,(unit.soldiers,unit.alliance))
            prompt+=battle_objective.status(self.objective,self.start_units,state,start.ai_alliance,start,getattr(self,'attack_progress',None),
                                            plaza_hold_s=getattr(self,'plaza_hold_s',0.0))
        if self.answer_notes:prompt+='\nParts of your last answer that were ignored: '+'; '.join(self.answer_notes)+'\n'
        (call/'battle-report.txt').write_text(prompt)
        began=time.monotonic();receipt={'model':self.model,'effort':self.effort,'battle_time':state.t,'phase':'requesting'}
        atomic_json(call/'receipt.json',receipt)
        text=None
        try:
            text,usage=await request_json(self,call,instructions,prompt)
            receipt.update(seconds=time.monotonic()-began,exit_code=getattr(self.proc,'returncode',0),
                           model=getattr(self,'last_model',self.model),effort=getattr(self,'last_effort',self.effort))
            if getattr(self,'last_failover',None):receipt['failover']=self.last_failover
            if usage is not None:self.last_usage=usage;receipt['usage']=usage
            if self.answer_format=='edit':
                payload,slips=normalize_answer_payload(json.loads(text))
                answer=BattleAnswer.model_validate(payload)
                result,self.answer_notes=merge(previous,answer)
                if slips:self.answer_notes=[*slips,*self.answer_notes]
                receipt.update(answer_bytes=len(text),kept=len(result.groups)-len(answer.groups),written=len(answer.groups),
                               ignored=self.answer_notes)
                if slips:receipt['normalized_answer']=slips
                if answer.tool_requests:
                    receipt['tool_requests']=answer.tool_requests
                    with (self.directory/'tool-requests.jsonl').open('a') as wishes:
                        wishes.write(json.dumps({'at':time.time(),'battle_time':state.t,'model':self.model,'effort':self.effort,
                                                 'goal':self.objective.goal if self.objective else None,'requests':answer.tool_requests})+'\n')
            else:
                result=Plan.model_validate_json(text)
            note_forbidden=[];building_notes=[]
            resolver=None
            if any(g.task=='attack_building' for g in result.groups) and self.can_attack_buildings:
                from eb_ai.battle.executor import AlexanderExecutor
                resolver=AlexanderExecutor(start)
            for group in result.groups:
                if group.task=='withdraw':
                    forbidden=[u for u in group.unit_ids if not (self.can_issue_withdrawal and self.withdrawal_permissions.get(u) is True)]
                    if forbidden:
                        group.task='halt'
                        note_forbidden.append('withdraw not permitted for unit(s) '+str(forbidden)+'; halted instead')
                elif group.task=='attack_building':
                    reason=None
                    if not self.can_attack_buildings:reason='building attacks unavailable'
                    elif resolver is not None and resolver._building(group.target_building) is None:reason='unknown building target '+str(group.target_building)
                    if reason:
                        group.task='halt'
                        building_notes.append(reason+'; halted instead')
            if note_forbidden or building_notes:
                notes_out=note_forbidden+building_notes
                self.order_rejections=(self.order_rejections+[{'reason':n} for n in notes_out])[-10:]
                self.answer_notes=[*self.answer_notes,*notes_out]
            receipt.update(phase='validated',groups=len(result.groups))
            atomic_json(call/'receipt.json',receipt)
            log.info('%s/%s plan in %.2fs: %s',self.model,self.effort,receipt['seconds'],result.intent)
            return result
        except BaseException as error:
            receipt.update(phase='cancelled' if isinstance(error,asyncio.CancelledError) else 'failed',
                           seconds=time.monotonic()-began,error=type(error).__name__+': '+str(error))
            if text is not None:receipt['raw_answer']=str(text)[:4000]
            atomic_json(call/'receipt.json',receipt)
            await self.close()
            raise
        finally:
            if self.proc is not None and self.proc.returncode is not None:self.proc=None
