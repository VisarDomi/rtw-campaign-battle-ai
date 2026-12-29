import json
import unittest
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock
from eb_ai.campaign.diplomacy import public_own_report,response_context,TreatyResponse,own_diplomatic_history
from eb_ai.campaign.checkpoint import checkpoint_memories
from eb_ai.campaign.controller import CampaignController


class NegotiationPrivacyTests(unittest.TestCase):
    def test_private_notes_stay_with_the_owner_and_exclude_unsaved_tail(self):
        good={'id':'saved','owner':19,'turn':29,'native_state_verified':True,'note':'Private recovery plan'}
        other={**good,'id':'other','owner':6,'note':'Proposer private plan'}
        tail={**good,'id':'tail','turn':30,'note':'Unsaved future plan'}
        history=own_diplomatic_history([good],[good,other],19)
        self.assertEqual(history,[good])
        memories=checkpoint_memories({'turns':[],'diplomatic_records':[good,other,tail]},30)
        self.assertEqual(memories[19]['diplomatic_history'],[good])
        self.assertEqual(memories[6]['diplomatic_history'],[other])

    def packets(self):
        result={k:{'type':'transport','request':'opaque','ok':True,'faction':19}
            for k in ('cities','armies','characters','vision','structures','diplomacy','leader_traits','nearby_targets')}
        result['cities']['cities']=[{'identity':100,'name':'Taras','x':114,'y':119}]
        result['armies']['armies']=[{'identity':200,'units':[{'identity':300,'type':'Pikes','campaign_soldiers':120,'general_record_identity':400}]}]
        result['nearby_targets']['targets']=[{'identity':500,'faction':6,'units':None}]
        result['leader_traits'].update(phase='observed',traits={'Victory':{'level':1,'points':1}})
        return result

    def test_report_keeps_actual_own_units_and_unknown_enemy_strength_without_pointers(self):
        report=public_own_report(19,self.packets())
        self.assertEqual(report['armies']['armies'][0]['units'][0],{'type':'Pikes','campaign_soldiers':120})
        self.assertIsNone(report['nearby_targets']['targets'][0]['units'])
        self.assertNotIn('request',report['cities']);self.assertNotIn('identity',report['cities']['cities'][0])

    def test_wrong_faction_and_missing_observations_are_refused(self):
        packets=self.packets();packets['vision']['faction']=6
        with self.assertRaises(ValueError):public_own_report(19,packets)

    def test_army_location_and_commander_links_survive_pointer_removal(self):
        packets=self.packets();packets['armies']['armies'][0].update(id=0,garrison_city_identity=100,commander_identity=400)
        packets['characters']['characters']=[{'identity':400,'id':3,'name':'Pyrrhos','kind':5,'x':114,'y':119,'army_identity':200}]
        report=public_own_report(19,packets);army=report['armies']['armies'][0]
        self.assertEqual(army['location'],{'kind':'city_garrison','city':'Taras','x':114,'y':119})
        self.assertEqual(army['commander'],{'character_id':3,'name':'Pyrrhos'})
        self.assertEqual(army['units'][0]['bodyguard_for'],{'character_id':3,'name':'Pyrrhos'})
        self.assertEqual(report['characters']['characters'][0]['leading_army_id'],0)
        packets=self.packets();del packets['armies']
        with self.assertRaises(ValueError):public_own_report(19,packets)

    def test_response_has_own_goal_and_only_accept_reject_choices(self):
        context=response_context(faction=19,code='thrace',label='Epeiros',proposer={'faction':6},turn=28,
            terms=[{'type':1,'label':'Ceasefire'}],packets=self.packets(),objective={'trait':'Victory'})
        self.assertTrue(context['long_term_victory']['runtime_leader_trait_observed'])
        self.assertNotIn('proposer_private_state',context)
        with self.assertRaises(ValueError):TreatyResponse(choice='give_money',private_reason='Invented order',note='')


class DiplomacyCatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_native_npc_counterparties_and_fresh_terms_are_offered(self):
        actor={'id':1,'identity':11,'name':'Aulus','kind':2,'x':108,'y':125,'movement':224,
            'leading_units':0,'move_candidates':[],'queued_route_segments':0}
        target={'kind':'city','faction':19,'id':2,'identity':22,'name':'Taras','x':114,'y':119,'units':None}
        values={'cities':{'money':1000,'cities':[]},'armies':{'armies':[]},'characters':{'characters':[actor]},
            'nearby_targets':{'observation':'Actual native perceived contacts','targets':[target,{**target,'faction':0},{**target,'faction':20}]},
            'diplomacy':{'relations':[{'faction':19,'state':'war','trade_rights':False}]}}
        client=SimpleNamespace(record={},model_diplomacy_supported=True,diplomacy_supported=True,
            campaign_state={'human_faction':0},request=AsyncMock())
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(client,Path(directory),turn_seconds=60)
            controller.rpc=AsyncMock(side_effect=lambda context,action,**fields:values[action])
            public,actions=await controller.catalog({'faction':6,'turn':28},[],'',set())
            offers=[a for a in actions.values() if a['kind']=='diplomacy']
            self.assertEqual(len(offers),1);self.assertEqual(offers[0]['target']['faction'],19)
            self.assertIsNone(offers[0]['desired_terms'])
            self.assertTrue(any('(war)' in a['description'] for a in public['actions'] if a['id'].startswith('diplomacy')))
            actor['queued_route_segments']=1
            _,actions=await controller.catalog({'faction':6,'turn':28},[],'',set())
            self.assertFalse(any(a['kind']=='diplomacy' for a in actions.values()))
            actor['queued_route_segments']=0;values['diplomacy']['relations'][0]['state']='peace'
            public,actions=await controller.catalog({'faction':6,'turn':28},[],'',set())
            self.assertTrue(any('(peace)' in a['description'] for a in public['actions'] if a['id'].startswith('diplomacy')))
        client.request.assert_not_awaited()


class NegotiationTalkTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_counter_offer_accepted_by_the_proposer_is_what_the_engine_applies(self):
        from eb_ai.campaign import diplomacy as cd
        terms={1:{'type':1,'legal':True,'selected_raw':0,'side_raw':0,'row_identity':11,'list':0,'label':'Ceasefire'},
               3:{'type':3,'legal':True,'selected_raw':0,'side_raw':0,'row_identity':13,'list':0,'label':'Trade rights'}}
        status={'sequence':1,'binding_accepted':True,'decision':0};relations={'state':'war','trade_rights':False,'military_access':False,'protectorate_of':False,'our_protectorate':False}
        sent=[]
        def packets(faction):
            p=NegotiationPrivacyTests.packets(None)
            for v in p.values():v['faction']=faction
            p['characters']['characters']=[{'identity':77,'name':'Envoy','attributes':{'influence':6}}]
            return p
        async def request(context,action,**kw):
            if action=='diplomacy_state':return {'participant_ids':[6,19],'mode':1,'root_identity':1,'proposal_sha256':'x','terms':[dict(t) for t in terms.values()]}
            if action=='diplomacy_click_term':terms[kw['term_type']]['selected_raw']^=1;return {'ok':True}
            if action=='submit_diplomacy_model_reply':
                sent.append((kw['term_mask'],kw['choice']));status.update(sequence=2,decision=4 if kw['choice']=='accept' else 3)
                if kw['choice']=='accept':relations['trade_rights']=bool(kw['term_mask']&8);relations['state']='peace' if kw['term_mask']&2 else relations['state']
                return {'ok':True,'invoked':True}
            if action=='diplomacy_model_status':return dict(status)
            if action=='diplomacy':return {'ok':True,'relations':[{'faction':19,**relations}]}
            if action=='close_diplomacy':return {'ok':True}
            if action=='ui_state':return {'ok':True,'roots':[]}
            return {'ok':True,**packets(kw.get('observe_faction',6))[action]}
        decisions={cd.ProposalGeneral:cd.TreatyProposal(choice='ceasefire_and_trade_rights',message='Peace and trade.',private_reason='r'),
                   cd.DiplomacyGeneral:cd.TreatyResponse(choice='counter',counter_option='trade_rights',message='Trade only.',private_reason='r',note=''),
                   cd.CounterGeneral:cd.CounterReply(choice='accept',private_reason='r')}
        seen={};keys={}
        async def decide(general,report):seen[type(general)]=report;keys[type(general)]=general.session_key;return decisions[type(general)]
        with tempfile.TemporaryDirectory() as directory:
            controller=SimpleNamespace(client=SimpleNamespace(request=request,campaign_state={'human_faction':0}),directory=Path(directory),
                labels={},factions={6:{'id':6,'name':'macedon'},19:{'id':19,'name':'thrace'}},
                objectives={'macedon':{'trait':'Victory'},'thrace':{'trait':'Victory'}},decide=decide,diplomatic_records=[])
            outcome=await cd.negotiate(controller,{'faction':6,'turn':3,'serial':5},envoy=77)
        self.assertEqual(sent,[(8,'accept')])
        self.assertTrue(outcome['treaty_accepted']);self.assertTrue(relations['trade_rights']);self.assertEqual(relations['state'],'war')
        self.assertEqual(seen[cd.DiplomacyGeneral]['proposer_message'],'Peace and trade.')
        self.assertEqual(seen[cd.DiplomacyGeneral]['envoy_influence'],6)
        self.assertEqual([o['id'] for o in seen[cd.DiplomacyGeneral]['counter_options']],['ceasefire','trade_rights'])
        self.assertEqual(seen[cd.CounterGeneral]['their_message'],'Trade only.')
        self.assertEqual({r['owner'] for r in controller.diplomatic_records},{6,19})
        self.assertEqual(keys,{cd.ProposalGeneral:'diplomacy-proposal',cd.DiplomacyGeneral:'diplomacy-response',cd.CounterGeneral:'diplomacy-counter'})

    def test_active_treaty_cancel_rows_are_not_offered_as_positive_terms(self):
        from eb_ai.campaign import diplomacy as cd
        quote={'terms':[
            {'type':1,'side_raw':0,'legal':True,'selected_raw':0,'row_identity':10,'label':'Ceasefire'},
            {'type':3,'side_raw':0,'legal':True,'selected_raw':0,'row_identity':11,'label':'Cancel trade rights'},
        ]}
        ids={o['id'] for o in cd.term_options(quote,envoy_influence=1)}
        self.assertIn('ceasefire',ids);self.assertNotIn('trade_rights',ids)
        self.assertNotIn('ceasefire_and_trade_rights',ids)

    def test_terms_follow_the_engine_rows_with_no_influence_threshold_and_amounts_are_offered(self):
        from eb_ai.campaign import diplomacy as cd
        row=lambda t,side:{'type':t,'side_raw':side,'legal':True,'selected_raw':0}
        quote={'terms':[row(0,0),row(1,0),row(3,0),row(9,0),row(9,1),row(11,1),row(4,0),row(10,0)]}
        low={o['id'] for o in cd.term_options(quote,envoy_influence=1)}
        high={o['id'] for o in cd.term_options(quote,envoy_influence=6)}
        self.assertEqual(low,high);self.assertIn('alliance',low);self.assertIn('become_our_protectorate',low)
        rich=cd.term_options(quote,envoy_influence=1,money=6000,settlements=[(123,37,'Chalkis')])
        ids={o['id'] for o in rich}
        self.assertIn('pay_them_5000',ids);self.assertNotIn('pay_them_10000',ids);self.assertIn('they_pay_2500',ids)
        self.assertIn('ceasefire+pay_them_1000',ids);self.assertIn('buy_Chalkis_for_5000',ids);self.assertNotIn('buy_Chalkis_for_10000',ids)
        buy=next(o for o in rich if o['id']=='buy_Chalkis_for_5000')
        self.assertEqual(buy['labels'],['They give us Chalkis','We pay them 5000'])
        self.assertEqual(cd.responder_view(buy)['labels'],['We give them Chalkis','They pay us 5000'])
        self.assertEqual(cd.formal_effects(buy['terms'],{'state':'peace','trade_rights':False},{'Chalkis','Athenai'})[buy['terms'][0]],True)
        self.assertEqual(cd.proposal_mask({'terms':[{'type':1,'selected_raw':1}],'amounts':{'payment_from_proposer':1000,'regions_from_other':[37]}}),(1<<1)|(1<<6)|(1<<5))
        self.assertEqual(cd.formal_effects([0,3,25],{'state':'alliance','trade_rights':True}),{0:True,3:True,25:None})

    def test_the_responder_reads_each_term_from_its_own_side(self):
        from eb_ai.campaign import diplomacy as cd
        view=cd.responder_view({'id':'become_our_protectorate','terms':[27]})
        self.assertEqual(view['id'],'become_their_protectorate');self.assertEqual(view['labels'],['We become their protectorate'])
        self.assertEqual(cd.responder_view({'id':'give_map','terms':[9]})['labels'],['Their map information to us'])
        self.assertEqual(cd.responder_view({'id':'exchange_maps','terms':[9,25]})['id'],'exchange_maps')
        self.assertEqual(cd.responder_view({'id':'ceasefire','terms':[1]})['id'],'ceasefire')


class HumanDiplomacyTests(unittest.IsolatedAsyncioTestCase):
    """The human seat's diplomacy is one turn delayed: request, the model's answer in its turn, the answer applied."""
    def bridge(self):
        # A minimal stand-in for the bridge's delayed path (observed_diplomacy_policy's human branch).
        state={'requests':[],'answers':[],'applied':0,'policy':0,'relations':{'state':'war','trade_rights':False},'turn':4,'selected':set()}
        rows=[{'type':1,'side_raw':0,'legal':True,'row_identity':11,'list':0,'label':'Ceasefire'},
              {'type':9,'side_raw':0,'legal':True,'row_identity':19,'list':0,'label':'Map information'},
              {'type':9,'side_raw':1,'legal':True,'row_identity':29,'list':0,'label':'Map information'}]
        def quote():return {'participant_ids':[0,16],'mode':1,'root_identity':1,'proposal_sha256':'x',
            'terms':[{**r,'selected_raw':int(r['row_identity'] in state['selected'])} for r in rows]}
        def signature():return ','.join(sorted(f"{r['type']}.{r['side_raw']}.-1.-1" for r in rows if r['row_identity'] in state['selected']))
        async def request(context,action,**kw):
            if action=='diplomacy_state':return quote()
            if action=='diplomacy_click_term':state['selected']^={kw['row_identity']};return {'ok':True}
            if action=='diplomacy_policy_status':return {'sequence':state['policy']}
            if action=='human_diplomacy_requests':return {'ok':True,'answers_applied':state['applied'],'requests':list(state['requests']),'answers':[dict(a) for a in state['answers']]}
            if action=='register_human_diplomacy_answer':
                state['answers']=[a for a in state['answers'] if not (a['target']==kw['target_faction'] and a['signature']==kw['signature'])]
                state['answers'].append({'target':kw['target_faction'],'signature':kw['signature'],'turn':kw['answer_turn'],'decision':4 if kw['choice']=='accept' else 3,'used':False})
                return {'ok':True}
            if action=='probe_offer_diplomacy':
                state['policy']+=1;sig=signature()
                answer=next((a for a in state['answers'] if a['target']==16 and a['signature']==sig and not a['used']),None)
                if answer:
                    answer['used']=True;state['applied']+=1
                    if answer['decision']==4 and '1.0.-1.-1' in sig:state['relations']['state']='peace'
                else:state['requests'].append({'sequence':len(state['requests'])+1,'source':0,'target':16,'turn':context['turn'],'signature':sig})
                state['selected']=set();return {'ok':True,'invoked':True}
            if action=='diplomacy':return {'ok':True,'relations':[{'faction':16,'military_access':False,'protectorate_of':False,'our_protectorate':False,**state['relations']}]}
            if action=='close_diplomacy':return {'ok':True}
            if action=='ui_state':return {'ok':True,'roots':[]}
            p=NegotiationPrivacyTests.packets(None)
            for v in p.values():v['faction']=context['faction']
            p['characters']['characters']=[{'identity':77,'name':'Envoy','attributes':{'influence':5}}]
            return {'ok':True,**p[action]}
        return state,request

    def controller(self,directory,request,decisions):
        from eb_ai.campaign.human_diplomacy import HumanDiplomacy
        async def decide(general,report):return decisions.pop(0)
        controller=SimpleNamespace(client=SimpleNamespace(request=request,campaign_state={'human_faction':0},model_diplomacy_supported=True),
            directory=Path(directory),labels={},factions={0:{'id':0,'name':'romans_julii'},16:{'id':16,'name':'egypt'}},
            objectives={'romans_julii':{'trait':'Victory'},'egypt':{'trait':'Victory'}},decide=decide,diplomatic_records=[])
        controller.human_diplomacy=HumanDiplomacy(controller);return controller

    async def test_request_then_the_models_answer_then_the_same_proposal_concludes(self):
        from eb_ai.campaign import diplomacy as cd
        state,request=self.bridge()
        with tempfile.TemporaryDirectory() as directory:
            controller=self.controller(directory,request,[
                cd.TreatyProposal(choice='ceasefire',message='Let us stop.',private_reason='r'),
                cd.TreatyResponse(choice='accept',counter_option='none',message='Agreed, for now.',private_reason='r',note=''),
                cd.TreatyProposal(choice='ceasefire',message='As agreed.',private_reason='r')])
            first=await cd.negotiate(controller,{'faction':0,'turn':4,'serial':1},envoy=77)
            self.assertTrue(first['request_recorded']);self.assertEqual(state['relations']['state'],'war')
            answered=await controller.human_diplomacy.answer_requests({'faction':16,'turn':4,'serial':2})
            self.assertEqual(answered[0]['choice'],'accept');self.assertEqual(state['answers'][0]['decision'],4)
            second=await cd.negotiate(controller,{'faction':0,'turn':5,'serial':3},envoy=77)
        self.assertTrue(second['treaty_accepted']);self.assertEqual(state['relations']['state'],'peace')

    async def test_a_counter_is_registered_as_terms_the_human_can_conclude_and_a_model_offer_is_seen_from_the_human_side(self):
        from eb_ai.campaign import diplomacy as cd
        from eb_ai.campaign.human_diplomacy import signature_of
        state,request=self.bridge()
        with tempfile.TemporaryDirectory() as directory:
            controller=self.controller(directory,request,[
                cd.TreatyProposal(choice='ceasefire',message='Peace?',private_reason='r'),
                cd.TreatyResponse(choice='counter',counter_option='exchange_maps',message='Maps first.',private_reason='r',note='')])
            await cd.negotiate(controller,{'faction':0,'turn':4,'serial':1},envoy=77)
            await controller.human_diplomacy.answer_requests({'faction':16,'turn':4,'serial':2})
            decisions={a['signature']:a['decision'] for a in state['answers']}
            self.assertEqual(decisions,{signature_of([1]):3,signature_of([9,25]):4})
            self.assertIn('We would accept instead',controller.human_diplomacy.answers[(16,signature_of([1]))]['message'])
        from eb_ai.campaign.human_diplomacy import describe
        # Egypt gives its maps (its side 0) = the human asks for their maps (human side 1).
        self.assertEqual(describe(signature_of([25]),'human'),['Their map information to us'])
        self.assertEqual(describe('6.0.2000.-1','model'),['Single payment 2000 (from the human)'])


class AmountTermTests(unittest.IsolatedAsyncioTestCase):
    async def test_simple_rows_are_clicked_then_amounts_set_and_a_refused_amount_proposes_nothing(self):
        from eb_ai.campaign import diplomacy as cd
        state={'selected':set(),'amounts':{},'calls':[]}
        rows=[{'type':1,'side_raw':0,'legal':True,'row_identity':11,'list':0,'label':'Ceasefire'}]
        async def request(context,action,**kw):
            state['calls'].append(action)
            if action=='diplomacy_state':
                return {'root_identity':1,'mode':1,'amounts':dict(state['amounts']),'terms':[{**r,'selected_raw':int(r['row_identity'] in state['selected'])} for r in rows]}
            if action=='diplomacy_click_term':state['selected']^={kw['row_identity']};return {'ok':True}
            if action=='diplomacy_set_amount':
                if kw['term']=='region':return {'ok':False,'invoked':True,'reason':'stock setter refused the amount term (ownership or bounds)'}
                state['amounts']['payment_from_proposer' if kw['side']==0 else 'payment_from_other']=kw['amount'];return {'ok':True,'invoked':True}
        client=SimpleNamespace(request=request);context={'faction':15}
        quote=await cd.select_terms(client,context,await request(context,'diplomacy_state'),[1,'payment|0|1000'])
        self.assertEqual(quote['amounts'],{'payment_from_proposer':1000});self.assertEqual(cd.proposal_mask(quote),(1<<1)|(1<<6))
        self.assertEqual([t['type'] for t in cd.proposal_terms(quote)],[1,6])
        state.update(selected=set(),amounts={})
        refused=await cd.select_terms(client,context,await request(context,'diplomacy_state'),[1,'region|1|77|37|Chalkis','payment|0|5000'])
        self.assertIsNone(refused);self.assertEqual(state['selected'],set())


class TreatyTextLimitTests(unittest.TestCase):
    def test_overlong_prose_is_clamped_and_recorded_instead_of_failing_the_turn(self):
        import json
        from eb_ai.campaign import diplomacy as cd
        raw=json.dumps({'choice':'reject','counter_option':'none','message':'x'*900,
                        'private_reason':'r'*700,'note':'n'*1500})
        receipt={}
        response=cd.validate_treaty(cd.TreatyResponse,raw,receipt)
        self.assertEqual(response.choice,'reject')
        self.assertEqual(len(response.message),400)
        self.assertEqual(len(response.private_reason),600)
        self.assertEqual(len(response.note),1000)
        self.assertEqual(receipt['truncated_fields'],['message','note','private_reason'])
        proposal=cd.validate_treaty(cd.TreatyProposal,json.dumps({'choice':'ceasefire','message':'m'*401,'private_reason':'r'}))
        self.assertEqual(len(proposal.message),400)
        reply=cd.validate_treaty(cd.CounterReply,json.dumps({'choice':'accept','private_reason':'r'*700}))
        self.assertEqual(len(reply.private_reason),600)
        # Model slop: null counter_option on reject, missing note/message, uppercase/whitespace choice.
        sloppy=cd.validate_treaty(cd.TreatyResponse,json.dumps({'choice':' Reject ','counter_option':None,
            'message':None,'private_reason':'because','note':None}),receipt)
        self.assertEqual((sloppy.choice,sloppy.counter_option,sloppy.message,sloppy.note),('reject','none','',''))
        self.assertIn('counter_option',receipt['normalized_fields'])
        # Option ids keep settlement-name case (buy_Sucum-Murgi_for_10000); a case-only variant still maps.
        offer=cd.validate_treaty(cd.TreatyProposal,json.dumps({'choice':'buy_Sucum-Murgi_for_10000','message':'m','private_reason':'r'}))
        self.assertEqual(offer.choice,'buy_Sucum-Murgi_for_10000')
        self.assertEqual(cd.validate_treaty(cd.TreatyProposal,json.dumps({'choice':'Ceasefire','message':'m','private_reason':'r'})).choice,'Ceasefire')
        # An unknown choice still fails validation.
        with self.assertRaises(Exception):
            cd.validate_treaty(cd.TreatyResponse,json.dumps({'choice':'maybe','counter_option':'none',
                                                             'message':'ok','private_reason':'r','note':''}))


class TreatyChoiceRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_decide_talk_retries_once_with_feedback_and_propagates_second_failure(self):
        from eb_ai.campaign import diplomacy as cd
        seen=[]
        class Controller:
            async def decide(self,general,report):
                seen.append(report)
                if len(seen)==1:raise cd.TreatyChoiceError('Unoffered diplomatic option made_up',choice='made_up')
                return 'valid'
        result=await cd.decide_talk(Controller(),object(),{'options':[{'id':'ceasefire'}]})
        self.assertEqual(result,'valid');self.assertEqual(len(seen),2)
        self.assertNotIn('choice_feedback',seen[0])
        self.assertIn('made_up',seen[1]['choice_feedback']);self.assertEqual(seen[1]['previous_choice'],'made_up')
        class AlwaysBad:
            async def decide(self,general,report):
                raise cd.TreatyChoiceError('still bad',choice='bad')
        with self.assertRaises(cd.TreatyChoiceError):await cd.decide_talk(AlwaysBad(),object(),{'options':[]})

    async def test_proposal_general_unoffered_choice_retries_with_feedback(self):
        import tempfile
        from unittest.mock import patch
        from eb_ai.campaign import diplomacy as cd
        payloads=[{'choice':'ceasefire+they_pay_5000','message':'m','private_reason':'r'},
                  {'choice':'ceasefire','message':'m','private_reason':'r'}]
        contexts=[]
        async def fake_request(owner,call,instructions,prompt):
            return json.dumps(payloads.pop(0),separators=(',',':')), {'input_tokens':1,'output_tokens':1}
        with tempfile.TemporaryDirectory() as td,patch('eb_ai.battle.codex_general.binary',return_value='/bin/true'), \
                patch.object(cd,'request_json',side_effect=fake_request):
            general=cd.ProposalGeneral(model='opencode-go/deepseek-v4.1-flash',effort='none',directory=Path(td)/'proposer-model')
            class Controller:
                async def decide(self,general,report):
                    contexts.append(report);return await general.choose(report)
            report={'faction':0,'turn':60,'options':[{'id':'ceasefire','terms':[1]},{'id':'walk_away','terms':[]}]}
            result=await cd.decide_talk(Controller(),general,report)
            self.assertEqual(result.choice,'ceasefire')
            self.assertEqual(len(contexts),2)
            self.assertIn('ceasefire+they_pay_5000',contexts[1]['choice_feedback'])
            self.assertEqual(contexts[1]['previous_choice'],'ceasefire+they_pay_5000')
            receipts=[json.loads(p.read_text()) for p in general.directory.glob('*/receipt.json')]
            phases=sorted(r['phase'] for r in receipts)
            self.assertEqual(phases,['failed','validated'])
