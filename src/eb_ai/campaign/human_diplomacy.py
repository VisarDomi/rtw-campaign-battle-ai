"""The human seat's diplomacy, one turn delayed (the user, 2026-12-15).

A model cannot answer inside the engine's synchronous proposal call, so diplomacy with the human takes turns:

- The human proposes terms (in the native scroll). The first time, it is a request: the receiving faction answers
  "we will answer next season" and nothing is applied (bridge: the request is recorded).
- In its own turn that faction's model decides: accept, reject, or a counter-offer. The answer is registered in the
  bridge with a message.
- When the human proposes the same terms again, the registered answer is the engine's answer (accepted terms are
  applied natively; the message is the reply shown in the scroll). A counter is registered as "accept these other
  terms": proposing them concludes at once.
- A model may approach the human: its diplomat opens talks, its model chooses terms and a message, and the offer is
  registered the same way; the human accepts it by proposing those terms, or ignores it.

So the human only offers (and, by offering registered terms, accepts); every answer is native. Terms are keyed by the
selected native rows (type, side, value, value2) as the bridge records them (`human_terms_signature`).
In private all-model runs the original human's seat is played by its model, which uses exactly this path.
"""
import asyncio
import time
import uuid
from eb_ai.campaign.diplomacy import (TERMS,SIDE,flip,term_options,responder_view,term_key,own_settlement_targets,amount_term,DiplomacyGeneral,ProposalGeneral,scheduled_general,
    response_context,read_own_packets,envoy_influence,leader_influence,select_terms,close_negotiation,formal_effects,proposal_mask,proposal_terms,resolve_option,decide_talk)
from eb_ai.storage.receipt import atomic_json

NATIVE={0:'Alliance',1:'Ceasefire',2:'Military access',3:'Trade rights',4:'Attack faction',5:'Give region',6:'Single payment',
        7:'Regular tribute',8:'Not to attack',9:'Map information',10:'Bribe',11:'Become protectorate'}
VALID_TURNS=2 # a registered answer is good for the next two turns of the human


def parse(signature):
    out=[]
    for item in signature.split(','):
        t,side,value,value2=(int(x) for x in item.split('.'))
        out.append({'type':t,'side':side,'value':value,'value2':value2})
    return out


def signature_of(codes):
    """The bridge signature (human_terms_signature) of terms proposed by the human: simple terms are type + 16 * side;
    amount terms carry their amount, turns or map region."""
    items=[]
    for c in codes:
        if isinstance(c,str):
            t=amount_term(c)
            if t['kind']=='payment':items.append(f"6.{t['side']}.{t['amount']}.-1")
            elif t['kind']=='tribute':items.append(f"7.{t['side']}.{t['amount']}.{t['turns']}")
            else:items.append(f"5.{t['side']}.{t['region']}.-1")
        else:items.append(f'{c%SIDE}.{c//SIDE}.-1.-1')
    return ','.join(sorted(items))


def region_names(packets):
    """Map region -> settlement name from a faction's own settlements and the ones it sees."""
    names={c.get('region_id'):c['name'] for c in (packets.get('cities') or {}).get('cities',[]) if c.get('region_id') is not None}
    for t in (packets.get('nearby_targets') or {}).get('targets',[]):
        if t.get('kind')=='city' and t.get('region') is not None:names.setdefault(t['region'],t['name'])
    return names


def describe(signature,viewer,names=None):
    """Each term in words, from the human's side (viewer 'human') or from the receiving faction's side ('model');
    names (map region -> settlement) turn a region term into its settlement."""
    words=[]
    for term in parse(signature):
        code=term['type']+SIDE*term['side']
        if term['value']==-1 and term['value2']==-1 and code in TERMS:
            words.append(TERMS[code if viewer=='human' else flip(code)][1])
        elif term['type']==5 and names and term['value'] in names:
            human_gives=term['side']==0
            name=names[term['value']].replace('_',' ')
            words.append((('We give them ' if human_gives else 'They give us ') if viewer=='human' else ('They give us ' if human_gives else 'We give them '))+name)
        else:
            amount='' if term['value']<0 else ' '+str(term['value'])
            giver='the human' if term['side']==0 else 'you' if viewer=='model' else 'them'
            words.append(NATIVE.get(term['type'],'term '+str(term['type']))+amount+' (from '+giver+')')
    return words


def sanitize(text):
    return ''.join(c if 32<=ord(c)<127 and c not in '"\\' else ' ' for c in (text or ''))[:299]


class HumanDiplomacy:
    """Requests, answers and offers between the human seat and the model factions, kept in the session and in the
    diplomatic records (so a continuation re-registers the answers that are still open)."""

    def __init__(self,controller):
        self.controller=controller;self.requests={};self.answers={};self.registered=set();self.pending_messages={};self.restored=False

    @property
    def path(self):return self.controller.directory/'human-diplomacy.json'

    def save(self):atomic_json(self.path,{'requests':list(self.requests.values()),'answers':list(self.answers.values())})

    def restore(self,records):
        for record in records:
            answer=record.get('human_diplomacy_answer')
            if answer:self.answers.setdefault((answer['target'],answer['signature']),dict(answer))

    def open_answers(self,turn,target=None):
        return [a for a in self.answers.values() if not a.get('used') and a['answer_turn']+VALID_TURNS>=turn and (target is None or a['target']==target)]

    async def sync(self,context,*,prefetched_state=None):
        """Register every open answer in the bridge (once per game process) and take in new requests and uses."""
        client=self.controller.client
        if not getattr(client,'model_diplomacy_supported',False):return
        if not self.restored:self.restore(self.controller.diplomatic_records);self.restored=True
        state=prefetched_state if prefetched_state is not None else await client.request(context,'human_diplomacy_requests',require_ok=False)
        if not state.get('ok'):raise RuntimeError('The bridge refused the human seat\'s diplomacy requests: '+str(state.get('reason')))
        for used in state.get('answers',[]):
            known=self.answers.get((used['target'],used['signature']))
            if known and used.get('used') and not known.get('used'):known['used']=True;known['used_turn']=context['turn']
        for request in state.get('requests',[]):
            key=(request['target'],request['turn'],request['signature'])
            if key not in self.requests:self.requests[key]={**request,'answered':False,'message':self.pending_messages.pop((request['target'],request['signature']),'')}
        for answer in self.open_answers(context['turn']):
            key=(answer['target'],answer['signature'],answer['choice'],answer['answer_turn'])
            if key in self.registered:continue
            # The bridge's flat JSON reader holds 127 characters per string: the message goes in three parts, and
            # a request it cannot read gets no reply at all (2026-12-15, cheap-humandiplo-3r-v2: a 140-character
            # message timed out).
            text=sanitize(answer.get('message'));parts={'message':text[:120],'message1':text[120:240],'message2':text[240:299]}
            if len(answer['signature'])>120:raise RuntimeError('A human-seat answer signature is over the bridge\'s 120 characters: '+answer['signature'])
            reply=await client.request(context,'register_human_diplomacy_answer',target_faction=answer['target'],answer_turn=answer['answer_turn'],
                signature=answer['signature'],choice=answer['choice'],require_ok=False,**parts)
            if not reply.get('ok'):raise RuntimeError('The bridge refused a human-seat diplomacy answer: '+str(reply.get('reason')))
            self.registered.add(key)
        self.save()

    def remember_message(self,target,signature,message):
        """The human seat's own words with a request (the stand-in model writes one; a human at the screen does not)."""
        self.pending_messages[(target,signature)]=message

    def add_answer(self,*,target,signature,choice,message,turn,kind,human,names=None):
        answer={'target':target,'signature':signature,'choice':choice,'message':sanitize(message),'answer_turn':turn,'kind':kind,
                'terms_for_human':describe(signature,'human',names),'at':time.time()}
        self.answers[(target,signature)]=answer
        for owner in (target,human):
            self.controller.diplomatic_records.append({'id':'human-'+str(target)+'-'+signature+'-'+str(turn)+'-'+str(owner),'owner':owner,'turn':turn,
                'proposer':human if kind=='answer' else target,'peer':target if kind=='answer' else human,'terms':answer['terms_for_human'],
                'choice':choice,'kind':'human_'+kind,'native_state_verified':True,'human_diplomacy_answer':answer})
        return answer

    async def answer_requests(self,context,*,prefetched_state=None):
        """At a model faction's turn: its model answers the human's requests addressed to it."""
        controller=self.controller;faction=context['faction']
        human=(getattr(controller.client,'campaign_state',None) or {}).get('human_faction')
        if human is None or faction==20 or not getattr(controller.client,'model_diplomacy_supported',False):return []
        await self.sync(context,prefetched_state=prefetched_state)
        if faction==human:return []
        waiting=[r for r in self.requests.values() if r['target']==faction and not r['answered']]
        if not waiting:return []
        packets=await read_own_packets(controller.client,context)
        relation=next((r for r in packets['diplomacy'].get('relations',[]) if r['faction']==human),{})
        own=controller.factions[faction];other=controller.factions.get(human,{'name':'human'})
        label=lambda f:controller.labels.get(f['name'].upper(),f['name'])
        reference=[{'id':f['id'],'engine_code':f['name'],'name':label(f)} for f in controller.factions.values()]
        results=[]
        for request in waiting:
            codes=[t['type']+SIDE*t['side'] for t in parse(request['signature'])]
            legal=[{'type':c%SIDE,'side_raw':c//SIDE,'legal':True,'selected_raw':0} for c in TERMS
                   if not (relation.get('state')=='war' and c%SIDE in (0,2,3))]
            counters=[responder_view(o) for o in term_options({'terms':legal},envoy_influence=None,money=10000) if o['terms'] and term_key(o['terms'])!=term_key(codes)]
            report=response_context(faction=faction,code=own['name'],label=label(own),proposer={'faction':human,'name':label(other)},turn=context['turn'],
                year=context.get('year'),season=context.get('season'),terms=[{'label':w} for w in describe(request['signature'],'model',region_names(packets))],packets=packets,
                objective=controller.objectives[own['name']],faction_reference=reference)
            report.update(mode='human-request',proposer_message=request.get('message') or '',counter_options=counters,
                how_it_works='The human ruler asked for these terms last turn. Your answer is given when they ask again: accept, reject, '
                    'or counter with other terms they can then propose and have accepted at once. Your message is shown to them.')
            directory=controller.directory/'negotiations'/('human-request-'+str(request['sequence'])+'-'+str(faction));directory.mkdir(parents=True,exist_ok=True)
            general=DiplomacyGeneral(**scheduled_general(),directory=directory/'responder-model')
            try:response=await decide_talk(controller,general,report)
            finally:await general.close()
            turn=context['turn']
            if response.choice=='counter':
                counter=next(o for o in counters if o['id']==response.counter_option)
                counter_signature=signature_of(counter['terms'])
                self.add_answer(target=faction,signature=request['signature'],choice='reject',turn=turn,kind='answer',human=human,names=region_names(packets),
                    message=response.message+' We would accept instead: '+', '.join(describe(counter_signature,'human'))+'.')
                self.add_answer(target=faction,signature=counter_signature,choice='accept',turn=turn,kind='counter',human=human,message=response.message,names=region_names(packets))
            else:
                self.add_answer(target=faction,signature=request['signature'],choice=response.choice,turn=turn,kind='answer',human=human,message=response.message,names=region_names(packets))
            request['answered']=True
            talk={'kind':'human-request','envoy_influence':None,'offer':{'option':', '.join(describe(request['signature'],'human',region_names(packets))),'message':request.get('message') or ''},
                  'reply':{'choice':response.choice,'counter_option':response.counter_option,'message':response.message},'counter':None,
                  'final':{'terms':codes,'choice':'registered for the human\'s next proposal'}}
            atomic_json(directory/'talk.json',{**talk,'at':time.time()})
            atomic_json(directory/'operation.json',{'phase':'completed','context':context,'peer':human,
                'public_outcome':{'target_faction':human,'treaty_accepted':False,'answer_registered':response.choice,'proposed_terms':[{'label':w} for w in describe(request['signature'],'model',region_names(packets))]}})
            results.append({'request':request,'choice':response.choice})
        await self.sync(context)
        return results


def faction_reference(controller):
    label=lambda f:controller.labels.get(f['name'].upper(),f['name'])
    return label,[{'id':f['id'],'engine_code':f['name'],'name':label(f)} for f in controller.factions.values()]


async def human_seat_negotiate(controller,context,quote,*,desired_terms=None,envoy=None,allow_turn_advance=False):
    """The human seat proposes (in private runs its model stands in for the human): a stock proposal, answered by
    the delayed path in the bridge. First time: a request; with a registered answer: that answer, applied natively."""
    client=controller.client;book=controller.human_diplomacy;source,peer=quote['participant_ids']
    directory=controller.directory/'negotiations'/uuid.uuid4().hex;directory.mkdir(parents=True)
    atomic_json(directory/'operation.json',{'phase':'draft','context':context,'peer':peer,'desired_terms':desired_terms});atomic_json(directory/'native-terms.json',quote['terms'])
    await book.sync(context)
    packets=await read_own_packets(client,context);influence=envoy_influence(packets,envoy)
    options=term_options(quote,influence,money=(packets.get('cities') or {}).get('money'),settlements=own_settlement_targets(packets,peer));message=''
    label,reference=faction_reference(controller);own=controller.factions[source];other=controller.factions[peer]
    standing=[{'terms':a['terms_for_human'],'their_answer':a['choice'],'kind':a['kind'],'message':a['message'],'option':next((o['id'] for o in options
        if o['terms'] and signature_of(o['terms'])==a['signature']),None)} for a in book.open_answers(context['turn'],peer)]
    outcome={'ok':True,'invoked':False,'target_faction':peer,'proposed_terms':[],'treaty_accepted':False,'delayed':True}
    desired_terms=resolve_option(desired_terms,options)
    if desired_terms is None:
        report=response_context(faction=source,code=own['name'],label=label(own),proposer={'faction':peer,'name':label(other)},turn=context['turn'],
            year=context.get('year'),season=context.get('season'),terms=[],packets=packets,objective=controller.objectives[own['name']],faction_reference=reference)
        report.update(mode='human-seat-proposal',options=options,envoy_influence=influence,your_leader_influence=leader_influence(packets),
            their_answers_and_offers=standing,how_it_works='Diplomacy with this ruler is one turn delayed. Proposing terms the first time is a request: '
            'they answer in their own turn. Propose the same terms again next turn to conclude. Terms they offered or countered with '
            '(their_answers_and_offers with answer accept) are concluded at once when you propose exactly them (option given).')
        general=ProposalGeneral(**scheduled_general(),directory=directory/'proposer-model')
        try:proposal=await decide_talk(controller,general,report)
        finally:await general.close()
        desired_terms=next(x['terms'] for x in options if x['id']==proposal.choice);message=proposal.message
    if not desired_terms or not any(term_key(o['terms'])==term_key(desired_terms) for o in options if o['terms']):
        await close_negotiation(client,context,quote,allow_turn_advance=allow_turn_advance)
        outcome.update(reason='No proposal: walked away or terms not among the legal options',proposer_left=not desired_terms,proposed_term_types=list(desired_terms or []))
        atomic_json(directory/'operation.json',{'phase':'completed','context':context,'public_outcome':outcome});return outcome
    selected=await select_terms(client,context,quote,desired_terms)
    if selected is None:
        await close_negotiation(client,context,await client.request(context,'diplomacy_state'),allow_turn_advance=allow_turn_advance)
        outcome.update(reason='Requested treaty terms are not currently offered; no proposal sent',proposed_term_types=list(desired_terms))
        atomic_json(directory/'operation.json',{'phase':'completed','context':context,'public_outcome':outcome});return outcome
    quote=selected;signature=signature_of(desired_terms);book.remember_message(peer,signature,message)
    terms=proposal_terms(quote)
    before=await client.request(context,'diplomacy_policy_status');ledger=await client.request(context,'human_diplomacy_requests')
    sent=await client.request(context,'probe_offer_diplomacy',root_identity=quote['root_identity'],target_faction=peer,
        term_mask=proposal_mask(quote),require_ok=False)
    if not sent.get('ok'):
        if sent.get('invoked'):raise RuntimeError('Human-seat proposal needs reconciliation; no replay')
        raise RuntimeError('Native human-seat proposal refused: '+str(sent.get('reason')))
    try:
        async with asyncio.timeout(60):
            while (await client.request(context,'diplomacy_policy_status'))['sequence']<=before['sequence']:await asyncio.sleep(.1)
    except TimeoutError:raise RuntimeError('No native answer to the human-seat proposal within 60 s; no replay') from None
    after=await client.request(context,'human_diplomacy_requests')
    applied=after['answers_applied']>ledger['answers_applied']
    relations=await client.request(context,'diplomacy');row=next(r for r in relations['relations'] if r['faction']==peer)
    if applied:
        answer=next((a for a in after['answers'] if a['target']==peer and a['signature']==signature and a['used']),None)
        if answer is None:raise RuntimeError('A registered answer was applied but not for these terms; reconcile')
        choice='accept' if answer['decision']==4 else 'reject'
        verified=formal_effects(desired_terms,row) if choice=='accept' else {}
        if any(v is False for code,v in verified.items() if code in (0,1,3)):raise RuntimeError('Accepted native treaty did not reach its actual formal state: '+str(verified))
        outcome.update(invoked=True,treaty_accepted=choice=='accept',formal_effects=verified,answer=choice,
            reason='Their registered answer was applied natively: '+choice)
    else:
        if not any(r['target']==peer and r['signature']==signature and r['turn']==context['turn'] for r in after['requests']):
            raise RuntimeError('Human-seat proposal was neither answered nor recorded as a request; reconcile')
        outcome.update(invoked=True,request_recorded=True,reason='Request recorded: they answer in their own turn; propose the same terms next turn')
    await book.sync(context)
    completed=await client.request(context,'diplomacy_state');await close_negotiation(client,context,completed,allow_turn_advance=allow_turn_advance)
    outcome.update(proposed_terms=terms,proposed_term_types=list(desired_terms))
    talk={'kind':'human-seat','envoy_influence':influence,'offer':{'option':', '.join(describe(signature,'human',region_names(packets))),'message':message},
          'reply':{'choice':outcome.get('answer','request recorded'),'counter_option':'none','message':''},'counter':None,
          'final':{'terms':list(desired_terms),'choice':outcome.get('answer','request')}}
    atomic_json(directory/'talk.json',{**talk,'at':time.time()})
    for owner in (peer,source):
        controller.diplomatic_records.append({'id':directory.name+'-'+str(owner),'owner':owner,'turn':context['turn'],'proposer':source,'peer':peer,
            'terms':terms,'choice':outcome.get('answer','request'),'talk':talk,'native_state_verified':True})
    atomic_json(directory/'operation.json',{'phase':'completed','context':context,'public_outcome':outcome})
    return outcome


async def offer_to_human(controller,context,quote,*,desired_terms=None,envoy=None,allow_turn_advance=False):
    """A model faction approaches the human: its model chooses terms and a message; the offer is registered so the
    human concludes it by proposing exactly those terms. Nothing is proposed natively now."""
    client=controller.client;book=controller.human_diplomacy;source,peer=quote['participant_ids']
    directory=controller.directory/'negotiations'/uuid.uuid4().hex;directory.mkdir(parents=True)
    atomic_json(directory/'operation.json',{'phase':'draft','context':context,'peer':peer,'desired_terms':desired_terms});atomic_json(directory/'native-terms.json',quote['terms'])
    packets=await read_own_packets(client,context);influence=envoy_influence(packets,envoy)
    options=term_options(quote,influence,money=(packets.get('cities') or {}).get('money'),settlements=own_settlement_targets(packets,peer));message=''
    label,reference=faction_reference(controller);own=controller.factions[source];other=controller.factions[peer]
    desired_terms=resolve_option(desired_terms,options)
    if desired_terms is None:
        report=response_context(faction=source,code=own['name'],label=label(own),proposer={'faction':peer,'name':label(other)},turn=context['turn'],
            year=context.get('year'),season=context.get('season'),terms=[],packets=packets,objective=controller.objectives[own['name']],faction_reference=reference)
        report.update(mode='offer-to-human',options=options,envoy_influence=influence,your_leader_influence=leader_influence(packets),
            how_it_works='This ruler is human. Your offer and message are put to them; they conclude it by proposing exactly these terms '
                'in one of their next two turns, or ignore it.')
        general=ProposalGeneral(**scheduled_general(),directory=directory/'proposer-model')
        try:proposal=await decide_talk(controller,general,report)
        finally:await general.close()
        desired_terms=next(x['terms'] for x in options if x['id']==proposal.choice);message=proposal.message
    await close_negotiation(client,context,quote,allow_turn_advance=allow_turn_advance)
    outcome={'ok':True,'invoked':False,'target_faction':peer,'treaty_accepted':False,'delayed':True,'proposed_term_types':list(desired_terms or [])}
    if not desired_terms or not any(term_key(o['terms'])==term_key(desired_terms) for o in options if o['terms']):
        outcome.update(reason='No offer: walked away or terms not among the legal options',proposer_left=not desired_terms)
    else:
        # The human's proposal of these terms, from the human's side: what this faction gives, the human receives.
        signature=signature_of([flip(c) for c in desired_terms])
        book.add_answer(target=source,signature=signature,choice='accept',turn=context['turn'],kind='offer',human=peer,message=message,names=region_names(packets))
        await book.sync(context)
        outcome.update(invoked=True,offer_registered=describe(signature,'human',region_names(packets)),reason='Offer registered: the human concludes it by proposing these terms')
        atomic_json(directory/'talk.json',{'at':time.time(),'kind':'offer-to-human','envoy_influence':influence,'offer':{'option':', '.join(describe(signature,'human',region_names(packets))),'message':message},
            'reply':{'choice':'offer registered','counter_option':'none','message':''},'counter':None,'final':{'terms':list(desired_terms),'choice':'offer'}})
    atomic_json(directory/'operation.json',{'phase':'completed','context':context,'public_outcome':outcome})
    return outcome
