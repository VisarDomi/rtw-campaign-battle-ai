"""Private faction reports and subscription decisions for native negotiations."""
import asyncio
import json
import time
from typing import Literal
import uuid
from types import SimpleNamespace
from pydantic import BaseModel,Field
from eb_ai.battle.codex_general import CodexGeneral,strict_schema
from eb_ai.transport.codex_transport import request_json
from eb_ai.transport.model_choice import CAMPAIGN_MODEL,CAMPAIGN_EFFORT,scheduled_campaign_model


def scheduled_general():
    model,effort,_=scheduled_campaign_model()
    return {'model':model,'effort':effort}
from eb_ai.storage.receipt import atomic_json
from eb_ai.storage.session_store import schema_file


def public_own_report(faction,packets):
    required=('cities','armies','characters','vision','structures','diplomacy','leader_traits','nearby_targets')
    if any(key not in packets for key in required):raise ValueError('Complete own-faction negotiation report required')
    for packet in packets.values():
        if packet.get('faction',faction)!=faction:raise ValueError('Negotiation report contains another faction\'s own observations')
    def scrub(value):
        if isinstance(value,dict):return {k:scrub(v) for k,v in value.items() if not k.endswith('identity')}
        if isinstance(value,list):return [scrub(v) for v in value]
        return value
    report={key:scrub({k:v for k,v in packets[key].items() if k not in ('type','request','ok')}) for key in required}
    cities={c['identity']:c for c in packets['cities'].get('cities',[])}
    characters={c['identity']:c for c in packets['characters'].get('characters',[])}
    armies={a['identity']:a for a in packets['armies'].get('armies',[])}
    for raw,army in zip(packets['armies'].get('armies',[]),report['armies'].get('armies',[])):
        city=cities.get(raw.get('garrison_city_identity'));commander=characters.get(raw.get('commander_identity'))
        if city:army['location']={'kind':'city_garrison','city':city['name'],'x':city['x'],'y':city['y']}
        elif raw.get('fort_garrison'):army['location']={'kind':'fort_garrison','x':raw['fort_x'],'y':raw['fort_y']}
        elif commander:army['location']={'kind':'fleet' if commander['kind']==3 else 'with_commander','x':commander['x'],'y':commander['y']}
        else:army['location']={'kind':'unresolved'}
        if commander:army['commander']={'character_id':commander['id'],'name':commander['name']}
        for raw_unit,unit in zip(raw['units'],army['units']):
            bodyguard=characters.get(raw_unit.get('general_record_identity'))
            if bodyguard:unit['bodyguard_for']={'character_id':bodyguard['id'],'name':bodyguard['name']}
    for raw,character in zip(packets['characters'].get('characters',[]),report['characters'].get('characters',[])):
        army=armies.get(raw.get('army_identity'))
        if army:character['leading_army_id']=army['id']
        character.pop('move_candidates',None)
    # Drop raw fog-of-war tile runs (~32 KB) and raw city ledger arrays from diplomacy prompts while preserving
    # every own-faction diplomatic fact (settlement summary, armies, relations, visible contacts).
    if isinstance(report.get('vision'),dict):
        for raw_key in ('runs','fog_runs','terrain_runs','tiles'):report['vision'].pop(raw_key,None)
    if isinstance(report.get('cities'),dict) and isinstance(report['cities'].get('cities'),list):
        from eb_ai.campaign.view import _city
        report['cities']['cities']=[_city(c,faction) if isinstance(c,dict) and ('ledger_lines' in c or 'buildings' in c) else c for c in report['cities']['cities']]
    return report


def response_context(*,faction,code,label,proposer,turn,terms,packets,objective,year=None,season=None,faction_reference=None):
    report=public_own_report(faction,packets)
    leader=report['leader_traits'];traits=leader.get('traits') or {}
    return {'mode':'npc-negotiation-response','faction':faction,'faction_code':code,'faction_name':label,
        'turn':turn,'year':year,'season':season,'proposer':proposer,'offered_terms':terms,'own_observations':report,
        'faction_reference':faction_reference or [],
        'long_term_victory':{**objective,'runtime_leader_trait_observed':bool(leader.get('phase')=='observed' and
            traits.get(objective['trait'],{}).get('level',0)>0),'victory_achieved':None},
        'knowledge_rule':'These are only your faction\'s own observations. Unknown foreign strength or ownership remains unknown. No proposer private report is supplied.'}


class TreatyResponse(BaseModel):
    choice:Literal['accept','reject','counter']
    counter_option:str=Field(description='With counter: one of counter_options; otherwise none')
    message:str=Field(max_length=400,description='Words for the proposer (they read it; it may persuade, it binds nothing)')
    private_reason:str=Field(min_length=1,max_length=600)
    note:str=Field(max_length=1000,description='Private note for this faction; never disclose its hidden observations to the proposer.')


class TreatyProposal(BaseModel):
    choice:str=Field(description='One of the supplied options (their ids); walk_away proposes nothing')
    message:str=Field(max_length=400,description='Words for the other ruler (they read it; it may persuade, it binds nothing)')
    private_reason:str=Field(min_length=1,max_length=600)


class CounterReply(BaseModel):
    choice:Literal['accept','reject']
    private_reason:str=Field(min_length=1,max_length=600)


TREATY_TEXT_LIMITS={'message':400,'note':1000,'private_reason':600}


def validate_treaty(model,text,receipt=None):
    """Validate a treaty model, clamping overlong prose fields and normalizing null optional fields
    instead of failing the campaign (DeepSeek sent counter_option:null on reject and >400-char messages)."""
    payload=json.loads(text)
    truncated=[];normalized=[]
    if isinstance(payload,dict):
        if isinstance(payload.get('choice'),str):
            choice=payload['choice'].strip()
            # accept/reject/counter are fixed words; proposal option ids carry settlement names (Sucum-Murgi)
            # and must keep their case to match the offered option exactly.
            if model is not TreatyProposal:choice=choice.lower()
            if choice!=payload['choice']:payload['choice']=choice;normalized.append('choice')
        if payload.get('counter_option') is None:
            payload['counter_option']='none';normalized.append('counter_option')
        elif not isinstance(payload.get('counter_option'),str):
            payload['counter_option']=str(payload['counter_option']);normalized.append('counter_option')
        for field in ('message','note'):
            if payload.get(field) is None:
                payload[field]='';normalized.append(field)
        if payload.get('private_reason') in (None,''):
            payload['private_reason']='not stated';normalized.append('private_reason')
        for field,limit in TREATY_TEXT_LIMITS.items():
            value=payload.get(field)
            if isinstance(value,str) and len(value)>limit:
                payload[field]=value[:limit];truncated.append(field)
    result=model.model_validate(payload)
    if receipt is not None:
        if truncated:receipt['truncated_fields']=truncated
        if normalized:receipt['normalized_fields']=normalized
    return result


# Diplomacy is a short talk (the user, 2026-12-15): an offer, at most one counter-offer, a final yes or no, all in the
# proposer's turn; the agreed terms then go through the game's own negotiation, so the engine applies them.
# A term is the native row's type plus 16 for the other side's list (what the proposer asks of them). Native types
# (strat.txt order, rows read in cheap-diplotalk-2r-v9): 0 alliance, 1 ceasefire, 2 military access, 3 trade rights,
# 4 attack faction, 5 give region, 6 single payment, 7 tribute, 9 map information, 10 bribe, 11 protectorate.
# Types 4-7 and 10 carry amounts or regions and are not offered yet.
SIDE=16
TERMS={0:('alliance','Alliance'),1:('ceasefire','Ceasefire'),3:('trade_rights','Trade rights'),
       2:('grant_military_access','Military access for them in our lands'),2+SIDE:('ask_military_access','Military access for us in their lands'),
       9:('give_map','Our map information to them'),9+SIDE:('ask_map','Their map information to us'),
       11:('become_their_protectorate','We become their protectorate'),11+SIDE:('become_our_protectorate','They become our protectorate')}
COMBINATIONS=(('ceasefire_and_trade_rights',(1,3)),('alliance_and_trade_rights',(0,3)),('exchange_maps',(9,9+SIDE)))
# The user (2026-12-15): no influence threshold on any term; the envoy's influence is shown as weight only. Which
# terms exist is the engine's: protectorate only at war (for the losing side), military access only between allies,
# alliance only where relations allow it.
# The engine itself adds "Name your price to our reasonable demands" (type 12) when a proposal only asks, and then
# offers "Accept or we will attack" (type 8); both are admitted by the bridge as part of such a demand.
# Terms with an amount (set through the proposal's stock setters, bridge diplomacy_set_amount) are strings:
#   'payment|side|amount', 'tribute|side|amount|turns', 'region|side|settlement_identity|region|name';
# side 0: the proposer gives. Offered amounts are a few round sums the proposer can pay.
PAYMENTS=(1000,2500,5000,10000)
TRIBUTES=((250,10),(500,10))
PRICES=(5000,10000,20000)


def term_code(row):return row['type']+SIDE*(1 if row['side_raw'] else 0)


def amount_term(term):
    parts=term.split('|');kind=parts[0];side=int(parts[1])
    if kind=='payment':return {'kind':kind,'side':side,'amount':int(parts[2])}
    if kind=='tribute':return {'kind':kind,'side':side,'amount':int(parts[2]),'turns':int(parts[3])}
    return {'kind':kind,'side':side,'identity':int(parts[2]),'region':int(parts[3]),'name':parts[4]}


def term_label(term):
    if not isinstance(term,str):return TERMS[term][1]
    t=amount_term(term);us=t['side']==0
    if t['kind']=='payment':return ('We pay them ' if us else 'They pay us ')+str(t['amount'])
    if t['kind']=='tribute':return ('We pay them ' if us else 'They pay us ')+str(t['amount'])+' a turn for '+str(t['turns'])+' turns'
    return ('We give them ' if us else 'They give us ')+t['name'].replace('_',' ')


def flip(term):
    """The same term seen from the other faction: what one side gives, the other receives."""
    if isinstance(term,str):
        parts=term.split('|');parts[1]=str(1-int(parts[1]));return '|'.join(parts)
    return term if term%SIDE in (0,1,3) else term+SIDE if term<SIDE else term-SIDE


def term_key(terms):return sorted(str(t) for t in terms)


def term_id(term):
    if not isinstance(term,str):return TERMS[term][0]
    t=amount_term(term);us=t['side']==0
    if t['kind']=='payment':return ('pay_them_' if us else 'they_pay_')+str(t['amount'])
    if t['kind']=='tribute':return ('tribute_to_them_' if us else 'tribute_from_them_')+str(t['amount'])+'x'+str(t['turns'])
    return ('give_' if us else 'take_')+t['name']


def responder_view(option):
    """An option named and described from the receiving faction's side."""
    combination=next((name for name,terms in COMBINATIONS if term_key(terms)==term_key(option['terms'])),None)
    return {'id':combination or '+'.join(term_id(flip(c)) for c in option['terms']),'terms':list(option['terms']),
            'labels':[term_label(flip(c)) for c in option['terms']]}


def term_options(quote,envoy_influence=None,*,money=None,settlements=()):
    """The talk's options: the engine's legal simple terms and combinations, and amount terms (payments both ways,
    tribute, a ceasefire with a payment, buying a visible settlement of theirs) the proposer can afford."""
    def offerable(row):
        if not row.get('legal') or row.get('selected_raw'):return False
        # The stock scroll names an already-active treaty's row "Cancel ..." (e.g. trade rights
        # displayed as "Cancel trade rights"); offering that as the positive term would toggle it
        # off. Only new or changed terms are offered here.
        return not str(row.get('label') or '').strip().lower().startswith('cancel ')
    available={term_code(t):t for t in quote['terms'] if offerable(t)}
    legal=set(available)&set(TERMS)
    out=[{'id':'walk_away','terms':[]}]
    def add(terms,name=None):
        out.append({'id':name or '+'.join(term_id(t) for t in terms),'terms':list(terms),'labels':[term_label(t) for t in terms]})
    for name,terms in [(TERMS[c][0],(c,)) for c in sorted(legal)]+list(COMBINATIONS):
        if set(terms)<=legal:add(terms,name)
    if money is None:return out
    affordable=[a for a in PAYMENTS if a<=money]
    for amount in affordable:add(['payment|0|'+str(amount)])
    for amount in PAYMENTS[:3]:add(['payment|1|'+str(amount)])
    for amount,turns in TRIBUTES:
        if amount*turns<=money*2:add(['tribute|0|'+str(amount)+'|'+str(turns)])
        add(['tribute|1|'+str(amount)+'|'+str(turns)])
    if 1 in legal:
        for amount in affordable[:3]:add([1,'payment|0|'+str(amount)])
        for amount in PAYMENTS[:2]:add([1,'payment|1|'+str(amount)])
    for identity,region,name in list(settlements)[:3]:
        for price in PRICES:
            if price<=money:add(['region|1|'+str(identity)+'|'+str(region)+'|'+name,'payment|0|'+str(price)],'buy_'+name+'_for_'+str(price))
    return out


def proposal_mask(quote):
    """The proposal's term types as the bridge counts them: selected rows plus the amounts set in the proposal."""
    types={t['type'] for t in quote['terms'] if t['selected_raw']};a=quote.get('amounts') or {}
    if a.get('payment_from_proposer') or a.get('payment_from_other'):types.add(6)
    if a.get('tribute_from_proposer') or a.get('tribute_from_other'):types.add(7)
    if a.get('regions_from_proposer') or a.get('regions_from_other'):types.add(5)
    return sum(1<<t for t in types)


def proposal_terms(quote):
    """What the proposal holds, for records: the selected rows and the amounts."""
    out=[{'type':t['type'],'side':t['side_raw'],'label':t['label']} for t in quote['terms'] if t['selected_raw'] and not 5<=t['type']<=7]
    a=quote.get('amounts') or {}
    for side,key in ((0,'proposer'),(1,'other')):
        if a.get('payment_from_'+key):out.append({'type':6,'side':side,'amount':a['payment_from_'+key],'label':'Single payment'})
        if a.get('tribute_from_'+key):out.append({'type':7,'side':side,'amount':a['tribute_from_'+key],'turns':a.get('tribute_turns_'+key),'label':'Regular tribute'})
        for region in a.get('regions_from_'+key) or []:out.append({'type':5,'side':side,'region':region,'label':'Give region'})
    return out


def resolve_option(desired_terms,options):
    """Diagnostic replay: {'option': id} names one of this talk's options (amount terms name settlements found only
    now); an id not offered proposes nothing."""
    if isinstance(desired_terms,dict):return next((o['terms'] for o in options if o['id']==desired_terms.get('option')),[])
    return desired_terms


def own_settlement_targets(packets,peer):
    """The other faction's settlements this faction currently sees (identity, map region, name)."""
    return [(t['identity'],t['region'],t['name']) for t in (packets.get('nearby_targets') or {}).get('targets',[])
            if t.get('kind')=='city' and t.get('faction')==peer and t.get('region') is not None]


class DiplomacyGeneral(CodexGeneral):
    def __init__(self,**kwargs):
        super().__init__(**kwargs);self.schema=schema_file(self.directory,strict_schema(TreatyResponse.model_json_schema()))

    async def choose(self,context):
        call=self.directory/uuid.uuid4().hex;call.mkdir();instructions=call/'instructions.txt'
        schema=strict_schema(TreatyResponse.model_json_schema())
        self.schema=schema_file(self.directory,schema)
        instructions.write_text('You are the ruler of the stated NPC faction in Europa Barbarorum, responding to a diplomatic proposal. '
            'Return TreatyResponse JSON only. No tools, files, commands, coding or images. '
            'Choose accept or reject for exactly the offered terms, or counter once with one of counter_options (the proposer then accepts or rejects it; there is no further round). '
            'Do not invent payments, promises or other clauses; your message is words only and binds nothing. '
            'The proposer\'s message and the envoy\'s influence are given: an influential envoy speaks with more weight, but judge the terms by your own interests. '
            'Use only your supplied own-faction observations, current formal relations and known contacts. '
            'Unknown enemy strength is unknown, not zero. The proposer\'s private state is not supplied. '
            'Maximize your eventual chance of fulfilling the supplied faction victory conditions. '
            'Consider survival, economy, military position and future expansion; a temporary peace can serve a long-term war goal. '
            'Every term label is written from your side (what you give, what you receive). Respect the actual meaning of each offered term. '
            'Your reason and note are private and will not be sent to the proposer. Do not give strategic orders for the human player. '
            'If choice_feedback is present, it says why your previous answer was rejected: correct it using only the offered ids.')
        atomic_json(call/'own-negotiation-report.json',context)
        began=time.monotonic();receipt={'phase':'requesting','model':self.model,'effort':self.effort,
            'faction':context['faction'],'turn':context['turn']};atomic_json(call/'receipt.json',receipt)
        try:
            text,usage=await request_json(self,call,instructions,json.dumps(context,separators=(',',':'),allow_nan=False))
            receipt.update(model=getattr(self,'last_model',self.model),effort=getattr(self,'last_effort',self.effort))
            if getattr(self,'last_failover',None):receipt['failover']=self.last_failover
            try:response=validate_treaty(TreatyResponse,text,receipt)
            except ValueError as error:raise TreatyChoiceError('Invalid TreatyResponse: '+str(error)) from error
            if response.choice=='counter' and response.counter_option not in [o['id'] for o in context.get('counter_options',[])]:
                raise TreatyChoiceError('Unoffered counter option '+str(response.counter_option),choice=response.counter_option)
            receipt.update(phase='validated',seconds=time.monotonic()-began,choice=response.choice,usage=usage)
            atomic_json(call/'receipt.json',receipt);return response
        except BaseException as error:
            receipt.update(phase='cancelled' if isinstance(error,asyncio.CancelledError) else 'failed',
                seconds=time.monotonic()-began,error=type(error).__name__+': '+str(error))
            atomic_json(call/'receipt.json',receipt);await self.close();raise


class TreatyChoiceError(ValueError):
    """The model answered a talk with an option id or schema not offered in this talk's report."""
    def __init__(self,message,choice=None):
        super().__init__(message);self.choice=choice


async def decide_talk(controller,general,report):
    """Ask one diplomacy model; if its answer names an unoffered/invalid option, ask once more with
    the rejection in choice_feedback instead of ending the campaign (v15o: model chose the unlisted
    combination ceasefire+they_pay_5000). The first failed call's receipt remains in its call dir."""
    try:return await controller.decide(general,report)
    except TreatyChoiceError as error:
        retry=dict(report)
        retry['choice_feedback']=str(error)+'; choose exactly one offered id from this report.'
        if error.choice is not None:retry['previous_choice']=error.choice
        return await controller.decide(general,retry)


class ProposalGeneral(CodexGeneral):
    async def choose(self,context):
        call=self.directory/uuid.uuid4().hex;call.mkdir();instructions=call/'instructions.txt'
        schema=strict_schema(TreatyProposal.model_json_schema())
        self.schema=schema_file(self.directory,schema)
        allowed_choices={x['id'] for x in context['options']}
        instructions.write_text('You rule only the stated NPC faction in Europa Barbarorum. Return TreatyProposal JSON only. '
            'You are the PROPOSER who sent your envoy to open talks with the other ruler; they have NOT made an offer yet — YOU are choosing what to propose. Never reply as if they sent an empty offer. '
            'No tools, commands, files or invented terms. Choose exactly one supplied option from options[].id, or walk_away only if no listed agreement serves your interests, '
            'and write a short message to the other ruler (words only; it binds nothing). They may accept, reject or counter once; you then accept or reject their counter. '
            'Use only your own supplied observations and the long-term faction victory objective. Unknown foreign strength remains unknown. '
            'Temporary peace or trade may support later expansion. Your reason stays private. Do not control the human player. '
            'If choice_feedback is present, it says why your previous choice was rejected: return only one offered options[].id exactly.')
        atomic_json(call/'own-proposal-report.json',context);began=time.monotonic()
        receipt={'phase':'requesting','model':self.model,'effort':self.effort,'faction':context['faction'],'turn':context['turn']};atomic_json(call/'receipt.json',receipt)
        try:
            text,usage=await request_json(self,call,instructions,json.dumps(context,separators=(',',':'),allow_nan=False))
            receipt.update(model=getattr(self,'last_model',self.model),effort=getattr(self,'last_effort',self.effort))
            if getattr(self,'last_failover',None):receipt['failover']=self.last_failover
            try:result=validate_treaty(TreatyProposal,text,receipt)
            except ValueError as error:raise TreatyChoiceError('Invalid TreatyProposal: '+str(error)) from error
            if result.choice not in allowed_choices:
                canonical=next((option for option in allowed_choices if option.lower()==result.choice.lower()),None)
                if canonical is not None:result.choice=canonical;receipt['normalized_fields']=sorted(set(receipt.get('normalized_fields',[])+['choice_case']))
            if result.choice not in allowed_choices:
                raise TreatyChoiceError('Unoffered diplomatic option '+str(result.choice),choice=result.choice)
            receipt.update(phase='validated',choice=result.choice,seconds=time.monotonic()-began,usage=usage);atomic_json(call/'receipt.json',receipt);return result
        except BaseException as error:
            receipt.update(phase='cancelled' if isinstance(error,asyncio.CancelledError) else 'failed',seconds=time.monotonic()-began,error=type(error).__name__+': '+str(error));atomic_json(call/'receipt.json',receipt);await self.close();raise


class CounterGeneral(CodexGeneral):
    async def choose(self,context):
        call=self.directory/uuid.uuid4().hex;call.mkdir();instructions=call/'instructions.txt'
        self.schema=schema_file(self.directory,strict_schema(CounterReply.model_json_schema()))
        instructions.write_text('You rule only the stated NPC faction in Europa Barbarorum. Your proposal was answered with a counter-offer. '
            'Return CounterReply JSON only: accept or reject exactly the counter-offered terms; there is no further round. '
            'Use only your own supplied observations and your long-term victory objective; their message binds nothing. Your reason stays private. '
            'If choice_feedback is present, it says why your previous answer was rejected: correct it.')
        atomic_json(call/'own-counter-report.json',context);began=time.monotonic()
        receipt={'phase':'requesting','model':self.model,'effort':self.effort,'faction':context['faction'],'turn':context['turn']};atomic_json(call/'receipt.json',receipt)
        try:
            text,usage=await request_json(self,call,instructions,json.dumps(context,separators=(',',':'),allow_nan=False))
            receipt.update(model=getattr(self,'last_model',self.model),effort=getattr(self,'last_effort',self.effort))
            if getattr(self,'last_failover',None):receipt['failover']=self.last_failover
            try:result=validate_treaty(CounterReply,text,receipt)
            except ValueError as error:raise TreatyChoiceError('Invalid CounterReply: '+str(error)) from error
            receipt.update(phase='validated',choice=result.choice,seconds=time.monotonic()-began,usage=usage);atomic_json(call/'receipt.json',receipt);return result
        except BaseException as error:
            receipt.update(phase='cancelled' if isinstance(error,asyncio.CancelledError) else 'failed',seconds=time.monotonic()-began,error=type(error).__name__+': '+str(error));atomic_json(call/'receipt.json',receipt);await self.close();raise


def formal_effects(codes,row,own_cities=None):
    """What the own relation row shows for each accepted term: True/False where the row has a field for it,
    None where it has none (map information, payments) or the field's direction is not yet established. A region
    the proposer receives is checked against its own settlements when they are given."""
    out={}
    for code in codes:
        if isinstance(code,str):
            t=amount_term(code)
            out[code]=(t['name'] in own_cities)==(t['side']==1) if t['kind']=='region' and own_cities is not None else None
        elif code==1:out[code]=row['state']!='war'
        elif code==0:out[code]=row['state']=='alliance'
        elif code==3:out[code]=bool(row['trade_rights'])
        elif code in (2,2+SIDE):out[code]=True if row.get('military_access') else None
        elif code==11+SIDE:out[code]=True if row.get('our_protectorate') else None
        elif code==11:out[code]=True if row.get('protectorate_of') else None
        else:out[code]=None
    return out


def envoy_influence(packets,identity):
    """The negotiating character's influence, from the proposer's own characters read."""
    for c in (packets.get('characters') or {}).get('characters',[]):
        if identity is not None and c.get('identity')==identity:return (c.get('attributes') or {}).get('influence')
    return None


def leader_influence(packets):
    for c in (packets.get('characters') or {}).get('characters',[]):
        if c.get('faction_leader'):return (c.get('attributes') or {}).get('influence')
    return None


async def read_own_packets(client,context,*,peer=None):
    actions=('cities','armies','characters','vision','structures','diplomacy','leader_traits','nearby_targets')
    extra={'observe_faction':peer} if peer is not None else {}
    include_zero={'include_moves':0} if getattr(client,'batch_options_supported',False) else {}
    replies=await asyncio.gather(*(client.request(context,action,**extra,**(include_zero if action=='characters' else {})) for action in actions))
    return dict(zip(actions,replies))


def own_diplomatic_history(previous,records,faction):
    result={}
    for record in [*previous,*records]:
        if record['owner']==faction:result[record['id']]=record
    return list(result.values())[-24:]


async def close_negotiation(client,context,quote,*,allow_turn_advance=False):
    peer=quote['participant_ids'][1]
    result=await client.request(context,'close_diplomacy',root_identity=quote['root_identity'],mode=quote['mode'],target_faction=peer)
    async with asyncio.timeout(15):
        while True:
            ui=await client.request(context,'ui_state',require_ok=not allow_turn_advance)
            if not ui.get('ok') and allow_turn_advance and not ui.get('invoked') and any(ui.get(k)!=context[v] for k,v in (('faction_before','faction'),('turn_before','turn'),('serial','serial')) if k in ui):return {**result,'turn_advanced':True}
            if not ui.get('ok'):raise RuntimeError('Negotiation close read refused without turn advancement')
            if not any(r['name']=='diplomacy_scroll' for r in ui['roots']):return result
            await asyncio.sleep(.1)
    return result


async def select_terms(client,context,quote,desired_terms):
    """Click each simple term's native row, then set each amount term through the proposal's stock setters; None
    (after clearing the rows clicked) when one is not offered or the engine refuses an amount."""
    async def clear(quote):
        for selected in [t for t in quote['terms'] if t['selected_raw']]:
            await client.request(context,'diplomacy_click_term',root_identity=quote['root_identity'],mode=quote['mode'],row_identity=selected['row_identity'],list=selected['list'],term_type=selected['type'],selected=selected['selected_raw'])
            quote=await client.request(context,'diplomacy_state')
        return None
    for value in [t for t in desired_terms if not isinstance(t,str)]:
        if value not in TERMS:raise ValueError('Unknown treaty term '+str(value))
        row=next((t for t in quote['terms'] if term_code(t)==value and t['legal'] and not t['selected_raw']),None)
        if row is None:return await clear(quote)
        await client.request(context,'diplomacy_click_term',root_identity=quote['root_identity'],mode=quote['mode'],row_identity=row['row_identity'],list=row['list'],term_type=row['type'],selected=row['selected_raw'])
        quote=await client.request(context,'diplomacy_state')
        if not any(term_code(t)==value and t['selected_raw'] for t in quote['terms']):raise RuntimeError('Ordinary treaty term click did not reach its native selected state; no replay')
    for value in [t for t in desired_terms if isinstance(t,str)]:
        t=amount_term(value)
        fields={'amount':t.get('amount',0),'turns':t.get('turns',0)} if t['kind']!='region' else {'settlement_identity':t['identity']}
        reply=await client.request(context,'diplomacy_set_amount',root_identity=quote['root_identity'],term=t['kind'],side=t['side'],require_ok=False,**fields)
        if not reply.get('ok'):
            if reply.get('invoked') is False or 'refused' in str(reply.get('reason')):
                # Nothing proposed: the amounts already set are discarded with the closed negotiation.
                return await clear(await client.request(context,'diplomacy_state'))
            raise RuntimeError('Amount term needs reconciliation: '+str(reply.get('reason')))
        quote=await client.request(context,'diplomacy_state')
    return quote


async def negotiate(controller,context,*,desired_terms=None,allow_turn_advance=False,envoy=None):
    """One NPC-to-NPC talk: an offer with a message, the other model's accept, reject or one counter-offer, the
    proposer's final yes or no; the agreed terms then go through the native negotiation. Each model sees only its
    own report, the other's words and the envoy's influence."""
    client=controller.client;directory=controller.directory/'negotiations'/uuid.uuid4().hex
    quote=await client.request(context,'diplomacy_state');source,peer=quote['participant_ids']
    human=(client.campaign_state or {}).get('human_faction')
    if source!=context['faction'] or peer==20 or peer==source or quote['mode']!=1:raise RuntimeError('Exact private NPC-to-NPC draft required')
    if human is not None and human in (source,peer):
        # Diplomacy with the human seat is one turn delayed (campaign_human_diplomacy).
        from eb_ai.campaign.human_diplomacy import human_seat_negotiate,offer_to_human
        handler=human_seat_negotiate if source==human else offer_to_human
        return await handler(controller,context,quote,desired_terms=desired_terms,envoy=envoy,allow_turn_advance=allow_turn_advance)
    directory.mkdir(parents=True)
    reference=[{'id':f['id'],'engine_code':f['name'],'name':controller.labels.get(f['name'].upper(),f['name'])} for f in controller.factions.values()]
    outcome={'ok':True,'invoked':False,'target_faction':peer,'proposed_terms':[],'treaty_accepted':False}
    atomic_json(directory/'operation.json',{'phase':'draft','context':context,'peer':peer,'desired_terms':desired_terms})
    atomic_json(directory/'native-terms.json',quote['terms'])
    own=controller.factions[source];other=controller.factions[peer]
    label=lambda f:controller.labels.get(f['name'].upper(),f['name'])
    # Read both factions' own reports concurrently in one frame dispatch while the scroll is active.
    packets,early_peer_packets=await asyncio.gather(read_own_packets(client,context),read_own_packets(client,context,peer=peer))
    influence=envoy_influence(packets,envoy)
    options=term_options(quote,influence,money=(packets.get('cities') or {}).get('money'),settlements=own_settlement_targets(packets,peer));message=''
    talk={'envoy_influence':influence,'offer':None,'reply':None,'counter':None,'final':None}
    desired_terms=resolve_option(desired_terms,options)
    if desired_terms is None:
        report=response_context(faction=source,code=own['name'],label=label(own),
            proposer={'faction':peer,'name':label(other)},turn=context['turn'],
            year=context.get('year'),season=context.get('season'),terms=[],packets=packets,objective=controller.objectives[own['name']],faction_reference=reference)
        report.update(mode='npc-negotiation-proposal',options=options,envoy_influence=influence,your_leader_influence=leader_influence(packets))
        general=ProposalGeneral(**scheduled_general(),directory=directory/'proposer-model',session_key='diplomacy-proposal')
        try:proposal=await decide_talk(controller,general,report)
        finally:await general.close()
        desired_terms=next(x['terms'] for x in options if x['id']==proposal.choice);message=proposal.message
    offered=next((o for o in options if term_key(o['terms'])==term_key(desired_terms) and o['terms']),None)
    if desired_terms and offered is not None:
        # The other ruler answers before anything is selected in the native scroll.
        # Read at the start of the talk (above), while the scroll is certainly in its exact state: the read refused
        # after the proposer's model call once (2026-12-16, turn 76), and a refusal now stops the run with the
        # bridge's named condition instead of being retried.
        peer_packets=early_peer_packets
        report=response_context(faction=peer,code=other['name'],label=label(other),proposer={'faction':source,'name':label(own)},turn=context['turn'],
            year=context.get('year'),season=context.get('season'),terms=[{'term':t,'label':term_label(flip(t))} for t in offered['terms']],
            packets=peer_packets,objective=controller.objectives[other['name']],faction_reference=reference)
        counters=[responder_view(o) for o in options if o['terms'] and o['id']!=offered['id']]
        report.update(proposer_message=message,envoy_influence=influence,your_leader_influence=leader_influence(peer_packets),counter_options=counters)
        general=DiplomacyGeneral(**scheduled_general(),directory=directory/'responder-model',session_key='diplomacy-response')
        try:response=await decide_talk(controller,general,report)
        finally:await general.close()
        talk.update(offer={'option':offered['id'],'message':message},reply={'choice':response.choice,'counter_option':response.counter_option,'message':response.message})
        final_choice='accept' if response.choice=='accept' else 'reject'
        if response.choice=='counter':
            counter=next(o for o in counters if o['id']==response.counter_option)
            report=response_context(faction=source,code=own['name'],label=label(own),proposer={'faction':peer,'name':label(other)},turn=context['turn'],
                year=context.get('year'),season=context.get('season'),terms=[],packets=packets,objective=controller.objectives[own['name']],faction_reference=reference)
            own_view=next(o for o in options if term_key(o['terms'])==term_key(counter['terms']))
            report.update(mode='npc-negotiation-counter',your_offer={'id':offered['id'],'labels':offered['labels']},
                counter_offer={'id':own_view['id'],'labels':own_view['labels']},their_message=response.message)
            general=CounterGeneral(**scheduled_general(),directory=directory/'proposer-counter-model',session_key='diplomacy-counter')
            try:reply=await decide_talk(controller,general,report)
            finally:await general.close()
            talk['counter']={'option':counter['id'],'proposer_choice':reply.choice}
            if reply.choice=='accept':desired_terms=list(counter['terms']);final_choice='accept'
        talk['final']={'terms':list(desired_terms),'choice':final_choice}
        atomic_json(directory/'talk.json',{**talk,'at':time.time()})
    quote=await select_terms(client,context,quote,desired_terms)
    if quote is None:
        await close_negotiation(client,context,await client.request(context,'diplomacy_state'),allow_turn_advance=allow_turn_advance)
        outcome.update(reason='Requested treaty terms are not currently offered; no proposal sent',proposed_term_types=list(desired_terms))
        atomic_json(directory/'operation.json',{'phase':'completed','context':context,'public_outcome':outcome});return outcome
    if not desired_terms:
        await close_negotiation(client,context,quote,allow_turn_advance=allow_turn_advance)
        outcome.update(reason='Proposer chose to leave the empty negotiation',proposer_left=True)
        atomic_json(directory/'operation.json',{'phase':'completed','context':context,'public_outcome':outcome});return outcome
    terms=proposal_terms(quote)
    response=SimpleNamespace(choice=final_choice,note=talk['reply']['message'] if talk.get('reply') else '',private_reason='talk: '+json.dumps(talk)[:550])
    before=await client.request(context,'diplomacy_model_status')
    relations_before=await client.request(context,'diplomacy')
    sent=await client.request(context,'submit_diplomacy_model_reply',root_identity=quote['root_identity'],target_faction=peer,
        term_mask=proposal_mask(quote),proposal_sha256=quote['proposal_sha256'],choice=response.choice)
    try:
      async with asyncio.timeout(60):
        while True:
            status=await client.request(context,'diplomacy_model_status')
            if status.get('receiver_skips',0)>before.get('receiver_skips',0):
                raise RuntimeError('The receiver had no native diplomacy manager and the proposal went unanswered (receiver_skips); no replay')
            if status['sequence']>before['sequence']:
                if not status['binding_accepted'] or status['decision']!=(4 if response.choice=='accept' else 3):raise RuntimeError('Frozen receiver model reply was not admitted; no replay')
                break
            await asyncio.sleep(.1)
    except TimeoutError:
        raise RuntimeError('No native answer to the submitted proposal within 60 s (model status sequence unchanged); no replay') from None
    relations=await client.request(context,'diplomacy');row=next(r for r in relations['relations'] if r['faction']==peer)
    regions=any(isinstance(t,str) and t.startswith('region|') for t in desired_terms)
    own_cities={c['name'] for c in (await client.request(context,'cities'))['cities']} if regions and response.choice=='accept' else None
    verified=formal_effects(desired_terms,row,own_cities) if response.choice=='accept' else {}
    if any(v is False for code,v in verified.items() if code in (0,1,3) or (isinstance(code,str) and code.startswith('region|'))):raise RuntimeError('Accepted native treaty did not reach its actual formal state: '+str(verified))
    if response.choice=='reject':
        old=next(r for r in relations_before['relations'] if r['faction']==peer)
        if any(row[k]!=old[k] for k in ('state','trade_rights','military_access','protectorate_of','our_protectorate')):raise RuntimeError('Rejected native treaty changed formal terms')
    completed=await client.request(context,'diplomacy_state');closed=await close_negotiation(client,context,completed,allow_turn_advance=allow_turn_advance)
    after=await client.request(context,'diplomacy',require_ok=not allow_turn_advance)
    if after.get('ok') and after['relations']!=relations['relations']:raise RuntimeError('Closing completed conversation changed treaty state')
    if not after.get('ok') and not (allow_turn_advance and (closed.get('turn_advanced') or any(after.get(k)!=context[v] for k,v in (('faction_before','faction'),('turn_before','turn'),('serial','serial')) if k in after))):raise RuntimeError('Completed negotiation state became unavailable without verified turn advancement')
    for owner in (peer,source):
        controller.diplomatic_records.append({'id':directory.name+'-'+str(owner),'owner':owner,'turn':context['turn'],'proposer':source,'peer':peer,
            'terms':terms,'choice':response.choice,'talk':talk,'native_state_verified':True})
    outcome.update(invoked=sent.get('invoked',False),proposed_terms=terms,treaty_accepted=response.choice=='accept',
        proposed_term_types=list(desired_terms),formal_effects=verified,
        reason='The receiving NPC model '+response.choice+'ed the frozen proposal; native treaty state verified')
    atomic_json(directory/'operation.json',{'phase':'completed','context':context,'public_outcome':outcome,'binding':status})
    return outcome
