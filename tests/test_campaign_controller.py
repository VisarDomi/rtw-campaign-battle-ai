import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch,AsyncMock

from eb_ai.campaign.client import CampaignClient,CampaignTransportError
from eb_ai.campaign.general import CampaignPlan, validate_actions
from eb_ai.campaign.controller import CampaignController,economy_history
from eb_ai.runtime import session


class CampaignPlanTests(unittest.TestCase):
    def test_cash_history_does_not_double_count_current_turn_purchases(self):
        prior={'turn':4,'closing_balance':1000}
        first=economy_history(600,5,prior,600);after_purchase=economy_history(600,5,prior,200)
        self.assertEqual(first['observed_between_turn_cash_change'],-400)
        self.assertEqual(after_purchase['observed_between_turn_cash_change'],-400)
        self.assertEqual(after_purchase['current_cash_after_orders'],200)

    def test_missing_or_nonconsecutive_cash_history_is_unknown(self):
        for prior in ({},{'turn':3,'closing_balance':1000},{'turn':4,'closing_balance':None}):
            self.assertIsNone(economy_history(600,5,prior,600)['observed_between_turn_cash_change'])

    def setUp(self):
        self.context={'money':100,'actions':[{'id':'recruit','cost':60},{'id':'repair','cost':60},{'id':'move'},{'id':'end_turn'}]}

    def test_only_offered_affordable_actions_and_final_end_turn(self):
        validate_actions(CampaignPlan(intent='Recruit and advance',note='',actions=['recruit','move','end_turn']),self.context)
        for actions in (['recruit','repair'],['move','move'],['end_turn','move'],['invented']):
            with self.subTest(actions=actions),self.assertRaises(ValueError):
                validate_actions(CampaignPlan(intent='',note='',actions=actions),self.context)


class EncounterTransitionTests(unittest.IsolatedAsyncioTestCase):
    async def test_forts_are_not_offered_and_a_zero_cost_tower_quote_is_kept(self):
        actor={'id':2,'identity':11,'name':'General','kind':5,'movement':0,'leading_units':1,'move_candidates':[]}
        values={'cities':{'money':100,'cities':[]},'armies':{'armies':[]},'characters':{'characters':[actor]},
            'nearby_targets':{'targets':[],'observation':'fixture'},
            'infrastructure_options':{'army_identity':50,'x':1,'y':1,'options':[{'kind':'fort','cost':0,'enabled':True},{'kind':'watchtower','cost':0,'enabled':True}]}}
        async def rpc(context,action,**kwargs):return values[action]
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(SimpleNamespace(record={},infrastructure_supported=True),Path(d)/'controller',turn_seconds=60)
            controller.rpc=rpc;state,actions=await controller.catalog({'faction':16,'turn':14},[],'',set())
        offered=[a for a in actions.values() if a['kind']=='infrastructure']
        self.assertEqual([(a['infrastructure_kind'],a['cost']) for a in offered],[('watchtower',0)])

    async def test_changed_infrastructure_quote_causes_replanning_before_mutation(self):
        client=SimpleNamespace(record={},request=AsyncMock())
        values={'characters':{'characters':[{'id':2,'identity':11}]},
            'infrastructure_options':{'army_identity':50,'x':1,'y':1,'options':[{'kind':'fort','cost':10,'enabled':True}]}}
        async def rpc(context,action,**kwargs):return values[action]
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(client,Path(d)/'controller',turn_seconds=60);controller.rpc=rpc
            result=await controller.execute({'faction':16,'turn':14},{'kind':'infrastructure','identity':11,'army_identity':50,'x':1,'y':1,'infrastructure_kind':'fort','cost':0})
        self.assertFalse(result['invoked']);client.request.assert_not_awaited()

    async def test_unconfirmed_infrastructure_effect_is_never_replayed(self):
        client=SimpleNamespace(record={},request=AsyncMock(return_value={'ok':False,'invoked':True}))
        values={'characters':{'characters':[{'id':2,'identity':11}]},
            'infrastructure_options':{'army_identity':50,'x':1,'y':1,'options':[{'kind':'fort','cost':0,'enabled':True}]}}
        async def rpc(context,action,**kwargs):return values[action]
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(client,Path(d)/'controller',turn_seconds=60);controller.rpc=rpc
            with self.assertRaisesRegex(RuntimeError,'no retry'):
                await controller.execute({'faction':16,'turn':14},{'kind':'infrastructure','identity':11,'army_identity':50,'x':1,'y':1,'infrastructure_kind':'fort','cost':0})
        self.assertEqual(client.request.await_count,1)

    async def test_reaped_model_timeout_reobserves_once_without_replaying_native_orders(self):
        general=SimpleNamespace(last_request_cleanup_confirmed=True,close=AsyncMock(),
            choose=AsyncMock(side_effect=[TimeoutError(),CampaignPlan(intent='Finish',note='Hold reserves',actions=['end_turn'])]))
        client=SimpleNamespace(record={'unit':'fixture','invocation':'epoch'},failed=asyncio.Event(),failure=None)
        context={'faction':16,'turn':12,'serial':1,'managed':True,'human_turn':False}
        with tempfile.TemporaryDirectory() as d,patch('eb_ai.campaign.controller.CampaignGeneral',return_value=general):
            controller=CampaignController(client,Path(d)/'controller',turn_seconds=60)
            controller.settle_encounter=AsyncMock(return_value=[]);controller.await_interactive_map=AsyncMock(return_value={})
            controller.catalog=AsyncMock(return_value=({'money':100,'actions':[{'id':'end_turn'}]},{'end_turn':{'kind':'end_turn'}}))
            controller.execute=AsyncMock(return_value={'ok':True,'invoked':True,'actor_balance_after':100})
            result=await controller.run_turn(context)
        self.assertEqual(general.choose.await_count,2);self.assertEqual(controller.catalog.await_count,2)
        self.assertEqual(controller.execute.await_count,1)
        self.assertEqual(result['outcomes'][0]['kind'],'model_timeout')

    async def test_observation_keeps_garrison_agents_and_contacts_without_exposing_strength(self):
        city={'id':0,'identity':123,'name':'A','x':1,'y':1,'garrison_units':1}
        values={'cities':{'money':100,'cities':[city]},
            'armies':{'city_garrisons_included':True,'armies':[{'identity':500,'garrison_city_identity':123,'units':[{'identity':7,'type':'General','campaign_soldiers':40,'general_record_identity':12}]}]},
            'characters':{'characters':[{'id':0,'identity':11,'name':'Scout','kind':0,'x':1,'y':1,'movement':0,'leading_units':0,'move_candidates':[]},
                {'id':1,'identity':12,'named_record_identity':99,'name':'General','kind':5,'x':1,'y':1,'movement':0,'leading_units':0,'move_candidates':[]}]},
            'nearby_targets':{'observation':'native visible detected cache','targets':[{'kind':'agent','faction':0,'id':1,'identity':8,'x':2,'y':2,'units':None}]},
            'vision':{'width':1,'height':1,'runs':[[2,1]]},'structures':{'forts':[],'watchtowers':[]},
            'leader_traits':{'phase':'observed','record_identity':99,'traits':{'Victory':{'level':1,'points':1}}}}
        async def rpc(context,action,**kwargs):return values[action]
        with tempfile.TemporaryDirectory() as d:
            client=SimpleNamespace(record={},vision_supported=True,leader_traits_supported=True)
            controller=CampaignController(client,Path(d)/'controller',turn_seconds=60)
            controller.objectives={'test_npc':{'trait':'Victory','required_settlements':[]}}
            controller.rpc=rpc;controller.prepare_city=AsyncMock();controller.paid_catalog=AsyncMock(return_value={'money':100,'queue_count':0,'options':[]})
            state,actions=await controller.catalog({'faction':16,'turn':12,'name':'test_npc'},[],'',set())
        self.assertEqual(state['armies'][0]['location']['kind'],'city_garrison')
        self.assertEqual(state['characters'][0]['role'],'spy')
        self.assertEqual(state['observation_coverage']['units'],1)
        self.assertEqual(state['armies'][0]['units'][0]['bodyguard_for'],{'character':1,'name':'General'})
        self.assertNotIn('identity',state['visible_contacts'][0]);self.assertIsNone(state['visible_contacts'][0]['units'])
        self.assertEqual(state['fog_of_war']['runs'],[[2,1]])
        self.assertTrue(state['long_term_victory']['runtime_leader_trait_observed'])
        self.assertNotIn('record_identity',state['long_term_victory']['current_leader_traits'])
        self.assertFalse(any(a['kind']=='attack' for a in actions.values()))

    async def test_catalog_prepares_city_once_but_reads_each_native_quote_kind(self):
        calls=[]
        async def request(context,action,**args):
            calls.append(action)
            if action=='cities':return {'money':1000,'cities':[{'id':0,'identity':123,'name':'A','x':0,'y':0,'garrison_units':0}]}
            if action=='armies':return {'armies':[]}
            if action=='characters':return {'characters':[]}
            if action=='nearby_targets':return {'targets':[],'observation':'fixture'}
            if action.endswith('_options'):return {'ok':True,'money':1000,'options':[],'queue_count':0}
            if action=='open_repair':return {'ok':False,'invoked':False}
            return {'ok':True,'invoked':True}
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(d)/'controller',turn_seconds=60)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
                await controller.catalog({'faction':16,'turn':5},[],'',set())
        for action in ('select_city','construction_automation','recruitment_automation'):
            self.assertEqual(calls.count(action),1)
        # An empty panel list may be one not filled yet: it is read again after each of PANEL_FRAMES frames.
        from eb_ai.campaign.controller import PANEL_FRAMES
        for action in ('construction_options','recruitment_options'):
            self.assertEqual(calls.count(action),PANEL_FRAMES+1)
        self.assertEqual(calls.count('retraining_options'),1)

    async def test_faction_callback_waits_for_stable_map_before_any_selection(self):
        request=AsyncMock(side_effect=[{'end_turn_ready':False},{'end_turn_ready':True},
            {'end_turn_ready':False},{'end_turn_ready':True},{'end_turn_ready':True}])
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(d)/'controller',turn_seconds=60)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
                result=await controller.await_interactive_map({'faction':16,'turn':5})
        self.assertEqual(result['observations'],5)
        self.assertTrue(all(call.args[1]=='ui_state' for call in request.await_args_list))

    async def test_panel_open_waits_for_selection_without_repeating_selection(self):
        calls=[];opens=0
        async def request(context,action,**args):
            nonlocal opens
            calls.append(action)
            if action=='open_construction':
                opens+=1;return {'ok':opens>=3,'invoked':opens>=3,'reason':'selection transition'}
            if action=='ui_state':return {'roots':[],'end_turn_ready':False}
            if action=='construction_options':return {'ok':True,'money':100,'queue_count':1,'options':[{'id':0}]}
            return {'ok':True,'invoked':True}
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(d)/'controller',turn_seconds=60)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
                result=await controller.paid_catalog({'faction':16,'turn':5},{'id':0},'build')
        self.assertEqual(result['queue_count'],1);self.assertEqual(opens,3)
        self.assertEqual(calls.count('construction_options'),1)  # a filled list is read at once, no frame wait
        self.assertEqual(calls.count('select_city'),1);self.assertEqual(calls.count('construction_automation'),1)

    async def test_panel_invocation_with_uncertain_effect_is_never_retried(self):
        calls=[]
        async def request(context,action,**args):
            calls.append(action)
            return {'ok':False,'invoked':True} if action=='open_construction' else {'ok':True}
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(d)/'controller',turn_seconds=60)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()),self.assertRaisesRegex(RuntimeError,'without a confirmed'):
                await controller.paid_catalog({'faction':16,'turn':5},{'id':0},'build')
        self.assertEqual(calls.count('open_construction'),1)

    async def test_closing_dialog_is_never_invoked_twice(self):
        responses=[{'choices':['siege_assault_button']},{'choices':['siege_assault_button']},
            {'choices':[],'pending':True},{'choices':['prebattle_auto_resolve_button']},
            {'choices':['prebattle_auto_resolve_button']},{'choices':[],'pending':False},
            {'choices':['post_battle_confirm']},{'choices':['post_battle_confirm']},
            {'choices':[],'pending':True},{'choices':[],'pending':False}]
        calls=[]
        async def request(context,action,**args):
            if action=='encounter':return responses.pop(0) if len(responses)>1 else responses[0]
            calls.append(args['choice']);return {'ok':True,'invoked':True}
        with tempfile.TemporaryDirectory() as d:
            client=SimpleNamespace(record={},request=request)
            controller=CampaignController(client,Path(d)/'controller',turn_seconds=60)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
                result=await controller.settle_encounter({'faction':9})
        self.assertEqual(calls,['siege_assault_button','prebattle_auto_resolve_button','post_battle_confirm'])
        self.assertEqual(len(result),3);self.assertEqual(len(responses),1) # read to the final quiet state

    async def test_original_human_family_offer_is_rejected_in_a_model_owned_turn(self):
        responses=[{'choices':['player_family_reject']},{'choices':[],'pending':False}];calls=[]
        async def request(context,action,**args):
            if action=='encounter':return responses.pop(0) if len(responses)>1 else responses[0]
            calls.append(args['choice']);return {'ok':True,'invoked':True}
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(d)/'controller',turn_seconds=60)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
                result=await controller.settle_encounter({'faction':0})
        self.assertEqual(calls,['player_family_reject']);self.assertEqual(len(result),1)

    async def test_heir_order_is_verified_by_the_next_character_inventory(self):
        before=[{'id':3,'identity':30,'named_record_identity':31,'name':'Young','heir_eligible':True,'faction_heir':False}]
        after=[{**before[0],'faction_heir':True}]
        with tempfile.TemporaryDirectory() as d:
            client=SimpleNamespace(record={},request=AsyncMock(return_value={'ok':True,'invoked':True}))
            controller=CampaignController(client,Path(d)/'controller',turn_seconds=60)
            controller.rpc=AsyncMock(side_effect=[{'characters':before},{'characters':after}])
            result=await controller.execute({'faction':0},{'kind':'heir','identity':30,'named_record_identity':31,'name':'Young'})
        self.assertEqual(result['new_heir'],'Young')
        client.request.assert_awaited_once_with({'faction':0},'set_heir',character=3,identity=30,named_record_identity=31,require_ok=False)
        with tempfile.TemporaryDirectory() as d:
            client=SimpleNamespace(record={},request=AsyncMock(return_value={'ok':True,'invoked':True}))
            controller=CampaignController(client,Path(d)/'controller',turn_seconds=60)
            controller.rpc=AsyncMock(side_effect=[{'characters':before},{'characters':before}])
            with self.assertRaisesRegex(RuntimeError,'not observed'):await controller.execute({'faction':0},{'kind':'heir','identity':30,'named_record_identity':31,'name':'Young'})

    async def test_idle_native_map_returns_without_inventing_a_choice(self):
        request=AsyncMock(return_value={'choices':[],'pending':False})
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(d)/'controller',turn_seconds=60)
            self.assertEqual(await controller.settle_encounter({'faction':9}),[])
        request.assert_awaited_once_with({'faction':9},'encounter')

    async def test_battle_owner_waits_through_empty_gap_until_delayed_occupation_and_map_return(self):
        responses=[{'choices':['post_battle_confirm'],'pending':True,'map_ready':False},
            {'choices':[],'pending':False,'map_ready':False},
            {'choices':['loot_settlement_occupy_button'],'pending':True,'map_ready':False},
            {'choices':[],'pending':False,'map_ready':False},
            {'choices':[],'pending':False,'map_ready':True}]
        calls=[]
        async def request(context,action,**arguments):
            if action=='encounter':return responses.pop(0) if len(responses)>1 else responses[0]
            calls.append(arguments['choice']);return {'ok':True,'invoked':True}
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(directory),turn_seconds=60)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
                await controller.settle_encounter({'faction':9})
        self.assertEqual(calls,['post_battle_confirm','loot_settlement_occupy_button']);self.assertEqual(len(responses),1)

    async def test_late_encounter_keeps_owner_until_actual_faction_advance(self):
        responses=[{'ok':True,'choices':['prebattle_auto_resolve_button'],'pending':True},
            {'ok':True,'invoked':True},
            {'ok':True,'choices':['post_battle_confirm'],'pending':True},
            {'ok':True,'invoked':True},
            {'ok':False,'invoked':False,'faction_before':14,'turn_before':30,'serial':56}]
        request=AsyncMock(side_effect=responses)
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(directory),turn_seconds=60)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
                result=await controller.settle_encounter({'faction':2,'turn':30,'serial':55},allow_turn_advance=True)
        self.assertEqual([r['choice'] for r in result],['prebattle_auto_resolve_button','post_battle_confirm'])
        self.assertFalse(any(c.args[1]=='end_turn' for c in request.await_args_list))

    async def test_pending_end_owner_releases_only_at_the_next_native_boundary(self):
        context={'faction':2,'turn':30,'serial':55}
        client=SimpleNamespace(record={},failure=None,context=dict(context),request=AsyncMock())
        client.request.return_value={'ok':True,'choices':['prebattle_auto_resolve_button'],'pending':True}
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(client,Path(directory),turn_seconds=60)
            async def settled(*args,**fields):
                self.assertTrue(fields['allow_turn_advance'])
                client.context={'faction':14,'turn':30,'serial':56}
                return [{'choice':'post_battle_confirm'}]
            controller.settle_encounter=AsyncMock(side_effect=settled)
            result=await controller.complete_pending_turn(context)
        self.assertEqual(result['actual_advance']['faction'],14)
        self.assertEqual(result['handled'],[{'choice':'post_battle_confirm'}])
        self.assertFalse(any(c.args[1]=='end_turn' for c in client.request.await_args_list))


class PendingTurnAdvanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_next_faction_start_ends_the_wait_without_the_late_reply(self):
        # A read sent during the handover is answered only after the next faction is ready.
        context={'faction':2,'turn':30,'serial':55}
        advanced={'faction':3,'turn':30,'serial':56}
        never=asyncio.Event()
        async def request_or_advance(ctx,action,**kw):
            client.context=advanced;return None
        client=SimpleNamespace(record={},failure=None,context=dict(context),request=AsyncMock(side_effect=lambda *a,**k:never.wait()),
                               request_or_advance=request_or_advance)
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(client,Path(directory),turn_seconds=60)
            result=await asyncio.wait_for(controller.complete_pending_turn(context),2)
        self.assertEqual(result['actual_advance'],advanced)
        client.request.assert_not_awaited()


class CampaignTransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.bound=patch('eb_ai.campaign.client.properties',return_value={
            'MainPID':str(os.getpid()),'ActiveState':'active','InvocationID':'exact-invocation'})
        self.properties_mock=self.bound.start()
        async def read_unit():return dict(self.properties_mock.return_value)
        self.live_reader=SimpleNamespace(read=read_unit,close=AsyncMock())
        self.reader_patch=patch('eb_ai.campaign.client.open_unit_reader',new=AsyncMock(return_value=self.live_reader))
        self.reader_patch.start()
        self.record={'unit':'fixture.service','invocation':'exact-invocation','port':0}
        self.unhandled=[]
        loop=asyncio.get_running_loop();self.previous_handler=loop.get_exception_handler()
        loop.set_exception_handler(lambda loop,context:self.unhandled.append(context))

    async def asyncTearDown(self):
        asyncio.get_running_loop().set_exception_handler(self.previous_handler)
        self.bound.stop();self.tmp.cleanup()
        self.reader_patch.stop()
        self.assertEqual(self.unhandled,[])

    async def connect(self,client,**hello):
        port=client.server.sockets[0].getsockname()[1]
        reader,writer=await asyncio.open_connection('127.0.0.1',port)
        writer.write((json.dumps({'type':'hello','game':'eb-alexander',**hello})+'\n').encode())
        await writer.drain();await asyncio.wait_for(client.connected.wait(),1)
        return reader,writer

    async def test_live_epoch_change_blocks_before_a_mutation_is_sent(self):
        async with CampaignClient(self.record,Path(self.tmp.name)/'client') as client:
            reader,writer=await self.connect(client)
            self.properties_mock.return_value={**self.properties_mock.return_value,'InvocationID':'replacement'}
            with self.assertRaisesRegex(RuntimeError,'no longer active'):
                await client.request({'faction':15,'turn':27,'serial':15},'queue_construction',cost=50)
            with self.assertRaises(TimeoutError):await asyncio.wait_for(reader.readline(),.02)
            self.assertFalse((client.directory/'requests').exists())
            writer.close();await writer.wait_closed()

    async def test_main_process_change_blocks_even_with_the_same_epoch(self):
        async with CampaignClient(self.record,Path(self.tmp.name)/'client') as client:
            self.properties_mock.return_value={**self.properties_mock.return_value,'MainPID':'999999'}
            with self.assertRaisesRegex(RuntimeError,'no longer active'):await client.fence()

    async def test_dbus_failure_does_not_fall_back_to_stale_state(self):
        async with CampaignClient(self.record,Path(self.tmp.name)/'client') as client:
            async def unavailable():raise RuntimeError('D-Bus disconnected')
            self.live_reader.read=unavailable
            with self.assertRaisesRegex(RuntimeError,'D-Bus disconnected'):
                await client.request({'faction':15,'turn':27,'serial':15},'queue_construction',cost=50)
            self.assertFalse((client.directory/'requests').exists())

    async def test_concurrent_mutation_fences_coalesce_while_sequential_checks_stay_live(self):
        async with CampaignClient(self.record,Path(self.tmp.name)/'client') as client:
            reads=0
            async def slow_read():
                nonlocal reads;reads+=1
                await asyncio.sleep(.01)
                return dict(self.properties_mock.return_value)
            self.live_reader.read=slow_read
            await asyncio.gather(client.fence(),client.fence(),client.fence(),client.fence())
            self.assertEqual(reads,1)
            await client.fence()
            self.assertEqual(reads,2)

    async def test_shutdown_closes_a_connected_peer_before_waiting_for_server(self):
        client=CampaignClient(self.record,Path(self.tmp.name)/'client')
        await client.__aenter__()
        reader,writer=await self.connect(client)
        try:
            await asyncio.wait_for(client.close(),1)
            self.assertEqual(await asyncio.wait_for(reader.read(),1),b'')
        finally:
            writer.close();await writer.wait_closed();await client.close()

    async def test_reads_leave_no_receipt_and_reuse_a_fresh_fence(self):
        async with CampaignClient(self.record,Path(self.tmp.name)/'client') as client:
            reader,writer=await self.connect(client)
            checks=[]
            original=client.fence
            async def counted(**kw):
                checks.append(kw.get('max_age'));return await original(**kw)
            client.fence=counted
            for _ in range(2):
                task=asyncio.create_task(client.request({'faction':15,'turn':27,'serial':15},'ui_state'))
                message=json.loads(await asyncio.wait_for(reader.readline(),1))
                writer.write((json.dumps({'type':'campaign_reply','request':message['request'],'ok':True,'roots':[]})+'\n').encode());await writer.drain()
                await asyncio.wait_for(task,1)
            self.assertFalse((client.directory/'requests').exists())
            self.assertEqual(checks,[1.0,1.0])
            writer.close();await writer.wait_closed()

    async def test_lost_mutation_reply_stays_pending_and_is_never_replayed(self):
        async with CampaignClient(self.record,Path(self.tmp.name)/'client') as client:
            reader,writer=await self.connect(client)
            task=asyncio.create_task(client.request({'faction':15,'turn':27,'serial':15},'queue_construction',cost=50))
            message=json.loads(await asyncio.wait_for(reader.readline(),1))
            writer.close();await writer.wait_closed()
            with self.assertRaisesRegex(CampaignTransportError,'EOFError'):await asyncio.wait_for(task,1)
        from eb_ai.storage.session_store import pending_requests,stream_records
        # The order stays recorded as pending (never resent) in the run's SQLite store, after the client closed.
        pending=pending_requests(client.directory)
        self.assertEqual([p['request'] for p in pending],[message['request']])
        sent=[r for _,r in stream_records(client.directory) if 'sent_at' in r]
        self.assertEqual(len(sent),1)

    async def test_all_battle_policy_resolves_human_battle_without_human_strategy(self):
        self.record['autoresolve_all']=True
        async with CampaignClient(self.record,Path(self.tmp.name)/'client') as client:
            reader,writer=await self.connect(client)
            task=asyncio.create_task(client.autoresolve_unmanaged_battles())
            try:
                async def send(message):
                    writer.write((json.dumps(message)+'\n').encode());await writer.drain()
                await send({'type':'campaign_state','faction':9,'turn':27,'serial':1,'managed':True})
                with self.assertRaises(TimeoutError):await asyncio.wait_for(reader.readline(),.05)
                await send({'type':'campaign_state','faction':0,'turn':27,'serial':0,'managed':False})
                encounter=json.loads(await asyncio.wait_for(reader.readline(),1))
                self.assertEqual((encounter['action'],encounter['faction']),('encounter',0))
                await send({'type':'campaign_encounter','request':encounter['request'],'ok':True,
                            'choices':['prebattle_auto_resolve_button']})
                resolve=json.loads(await asyncio.wait_for(reader.readline(),1))
                self.assertEqual((resolve['action'],resolve['faction']),('autoresolve',0))
                await send({'type':'campaign_reply','request':resolve['request'],'ok':True,'invoked':True})
                async with asyncio.timeout(1):
                    while not client.autoresolves:await asyncio.sleep(.01)
                receipt=json.loads((client.directory/'unmanaged-autoresolve.json').read_text())
                self.assertEqual(receipt['strategic_player_orders_issued'],0)
                self.assertEqual(receipt['automatic_player_end_turns'],0)
            finally:
                task.cancel();await asyncio.gather(task,return_exceptions=True)

    async def test_passive_notification_keeps_exact_native_identity_and_is_not_a_turn_order(self):
        self.record['reject_player_family']=True
        async with CampaignClient(self.record,Path(self.tmp.name)/'client') as client:
            reader,writer=await self.connect(client)
            task=asyncio.create_task(client.autoresolve_unmanaged_battles())
            async def send(message):
                writer.write((json.dumps(message)+'\n').encode());await writer.drain()
            try:
                await send({'type':'campaign_state','faction':0,'turn':27,'serial':21,'managed':False})
                query=json.loads(await asyncio.wait_for(reader.readline(),1))
                await send({'type':'campaign_encounter','request':query['request'],'ok':True,'choices':[],
                    'test_notification':{'identity':1003740612,'event_type':49}})
                acknowledgment=json.loads(await asyncio.wait_for(reader.readline(),1))
                self.assertEqual(acknowledgment['action'],'acknowledge_test_notification')
                self.assertEqual((acknowledgment['identity'],acknowledgment['event_type']),(1003740612,49))
                await send({'type':'campaign_reply','request':acknowledgment['request'],'ok':True,'invoked':True})
                async with asyncio.timeout(1):
                    while not client.autoresolves:await asyncio.sleep(.001)
                self.assertEqual(client.autoresolves[0]['reply']['notification']['event_type'],49)
                with self.assertRaises(TimeoutError):await asyncio.wait_for(reader.readline(),.05)
            finally:
                task.cancel();await asyncio.gather(task,return_exceptions=True)

    async def test_native_turn_maintains_the_local_siege_and_fails_on_an_unknown_dialog(self):
        self.record['autoresolve_all']=True
        from eb_ai.campaign import client as campaign_client
        async with CampaignClient(self.record,Path(self.tmp.name)/'client') as client:
            reader,writer=await self.connect(client);client.native_siege_maintain_supported=True
            task=asyncio.create_task(client.autoresolve_unmanaged_battles())
            async def send(message):
                writer.write((json.dumps(message)+'\n').encode());await writer.drain()
            try:
                await send({'type':'campaign_state','faction':20,'turn':4,'serial':104,'managed':False})
                query=json.loads(await asyncio.wait_for(reader.readline(),1))
                await send({'type':'campaign_encounter','request':query['request'],'ok':True,
                            'choices':['siege_maintain_button','siege_end_button']})
                choice=json.loads(await asyncio.wait_for(reader.readline(),1))
                self.assertEqual((choice['action'],choice['choice'],choice['faction']),('encounter_choice','siege_maintain_button',20))
                await send({'type':'campaign_reply','request':choice['request'],'ok':True,'invoked':True})
                async with asyncio.timeout(1):
                    while not client.autoresolves:await asyncio.sleep(.01)
                original=campaign_client.UNHANDLED_ENCOUNTER_SECONDS;campaign_client.UNHANDLED_ENCOUNTER_SECONDS=0.05
                try:
                    for _ in range(2):
                        await send({'type':'campaign_state','faction':20,'turn':4,'serial':104,'managed':False})
                        query=json.loads(await asyncio.wait_for(reader.readline(),1))
                        await send({'type':'campaign_encounter','request':query['request'],'ok':True,'choices':['some_new_button']})
                        await asyncio.sleep(.06)
                    with self.assertRaisesRegex(RuntimeError,'unhandled encounter: some_new_button'):await asyncio.wait_for(task,1)
                finally:campaign_client.UNHANDLED_ENCOUNTER_SECONDS=original
                receipt=json.loads((client.directory/'unhandled-encounter.json').read_text())
                self.assertEqual(receipt['encounter']['choices'],['some_new_button'])
            finally:
                task.cancel();await asyncio.gather(task,return_exceptions=True)

    async def test_a_model_turn_that_still_reads_unmanaged_is_left_to_the_controller(self):
        self.record['autoresolve_all']=True
        async with CampaignClient(self.record,Path(self.tmp.name)/'client') as client:
            reader,writer=await self.connect(client);client.native_siege_maintain_supported=True
            task=asyncio.create_task(client.autoresolve_unmanaged_battles())
            async def send(message):
                writer.write((json.dumps(message)+'\n').encode());await writer.drain()
            try:
                await send({'type':'campaign_faction_start','serial':50,'faction':3,'turn':4})
                await send({'type':'campaign_turn_ready','serial':50,'faction':3,'turn':4,'managed':True})
                # The 1 s status push still says unmanaged: no request may follow.
                await send({'type':'campaign_state','faction':3,'turn':4,'serial':50,'managed':False})
                with self.assertRaises(TimeoutError):await asyncio.wait_for(reader.readline(),.2)
            finally:
                task.cancel();await asyncio.gather(task,return_exceptions=True)

    async def test_a_capture_in_a_native_turn_is_occupied(self):
        self.record['autoresolve_all']=True
        async with CampaignClient(self.record,Path(self.tmp.name)/'client') as client:
            reader,writer=await self.connect(client);client.native_loot_occupy_supported=True
            task=asyncio.create_task(client.autoresolve_unmanaged_battles())
            async def send(message):
                writer.write((json.dumps(message)+'\n').encode());await writer.drain()
            try:
                await send({'type':'campaign_state','faction':20,'turn':5,'serial':105,'managed':False})
                query=json.loads(await asyncio.wait_for(reader.readline(),1))
                await send({'type':'campaign_encounter','request':query['request'],'ok':True,
                            'choices':['loot_settlement_occupy_button','loot_settlement_enslave_button','loot_settlement_extermintate_button']})
                choice=json.loads(await asyncio.wait_for(reader.readline(),1))
                self.assertEqual((choice['action'],choice['choice']),('encounter_choice','loot_settlement_occupy_button'))
            finally:
                task.cancel();await asyncio.gather(task,return_exceptions=True)

    async def test_a_read_at_handover_ends_when_the_next_faction_starts(self):
        async with CampaignClient(self.record,Path(self.tmp.name)/'client') as client:
            reader,writer=await self.connect(client)
            client.context={'faction':4,'turn':3,'serial':40}
            task=asyncio.create_task(client.request_or_advance({'faction':4,'turn':3,'serial':40},'ui_state',require_ok=False))
            await asyncio.wait_for(reader.readline(),1)
            writer.write((json.dumps({'type':'campaign_faction_start','serial':41,'faction':6,'turn':3})+'\n').encode());await writer.drain()
            self.assertIsNone(await asyncio.wait_for(task,1))
            self.assertEqual(client.pending,{})
            writer.close();await writer.wait_closed()

    async def test_loading_hold_prevents_automatic_dialog_requests_until_frontend_confirmation(self):
        self.record['reject_player_family']=True
        async with CampaignClient(self.record,Path(self.tmp.name)/'client') as client:
            reader,writer=await self.connect(client);client.autoresolve_ready.clear()
            task=asyncio.create_task(client.autoresolve_unmanaged_battles())
            try:
                writer.write((json.dumps({'type':'campaign_state','faction':0,'turn':26,'serial':0,'managed':False})+'\n').encode());await writer.drain()
                with self.assertRaises(TimeoutError):await asyncio.wait_for(reader.readline(),.05)
                client.autoresolve_ready.set()
                query=json.loads(await asyncio.wait_for(reader.readline(),1))
                self.assertEqual(query['action'],'encounter')
                writer.write((json.dumps({'type':'campaign_encounter','request':query['request'],'ok':True,'choices':[]})+'\n').encode());await writer.drain()
            finally:
                task.cancel();await asyncio.gather(task,return_exceptions=True)
                writer.close();await writer.wait_closed()


class FrozenRuntimeTests(unittest.TestCase):
    def test_human_test_turn_budget_is_private_bounded_and_explicit(self):
        for arguments in ({'test_human_turns':4},{'test_human_turns':True},
                          {'test_human_turns':3,'player':True,'seconds':None},
                          {'test_human_turns':3,'campaign_observe':True,'mode':'sp','hotseat_probe':15}):
            values={'seconds':60,'control':False,'port':7778,**arguments}
            with self.subTest(arguments=arguments),self.assertRaises(ValueError):
                session.start(Path('/unused-image'),Path('/unused-dll'),**values)

    def test_an_old_probe_cannot_stop_a_new_player_game(self):
        with patch('eb_ai.runtime.session.status',return_value={'unit':'new-player.service','invocation':'new','active':True}),\
             patch('eb_ai.runtime.session.manager') as manager:
            with self.assertRaisesRegex(RuntimeError,'different game'):
                session.stop(expected_unit='old-probe.service',expected_invocation='old')
            manager.assert_not_called()

    def test_prepared_runtime_cannot_change_a_normal_player_launch(self):
        with self.assertRaisesRegex(ValueError,'private campaign only'):
            session.start(Path('/unused.exe'),Path('/unused.dll'),seconds=None,
                          control=False,port=7778,player=True,prepared_runtime=Path('/unqualified'))

    def test_frozen_code_keeps_the_real_runtime_root_and_checks_its_binding(self):
        with tempfile.TemporaryDirectory() as directory:
            harness=session.freeze_harness(Path(directory))
            self.assertEqual((harness/'tools/read_campaign.py').read_bytes(),
                             (session.package_root()/'tools/read_campaign.py').read_bytes())
            self.assertTrue((harness/'tools/assets/main-menu-label.png').is_file())
            environment={**os.environ,'PYTHONPATH':str(harness/'src')}
            command=[sys.executable,'-c','from eb_ai.runtime.session import ROOT;print(ROOT)']
            result=subprocess.run(command,cwd=directory,env=environment,capture_output=True,text=True,check=True,timeout=5)
            self.assertEqual(result.stdout.strip(),str(session.ROOT))
            binding=harness/'runtime-binding.json';binding.chmod(0o644);binding.write_text('{}\n')
            refused=subprocess.run(command,cwd=directory,env=environment,capture_output=True,text=True,timeout=5)
            self.assertNotEqual(refused.returncode,0)
            self.assertIn('Frozen runtime binding changed',refused.stderr)


class ExcludedFactionTests(unittest.IsolatedAsyncioTestCase):
    async def test_eb_identity_and_whole_army_capacity_are_in_the_offered_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);(root/'data').mkdir()
            (root/'data/expanded_bi.txt').write_text('{SCYTHIA}\tArverni\n{SCYTHIA_DESCR}\tStrong infantry\n',encoding='utf-16')
            controller=CampaignController(SimpleNamespace(record={'model_data':str(root)}),root/'controller',turn_seconds=60)
            cities={'money':100,'cities':[{'id':0,'identity':101,'name':'Gergovia','x':10,'y':10,'garrison_units':18},
                {'id':1,'identity':102,'name':'Vesontio','x':11,'y':10,'garrison_units':13}]}
            actor={'id':0,'identity':201,'name':'Captain','x':9,'y':10,'kind':4,'movement':80,'leading_units':3,'move_candidates':[]}
            values={'cities':cities,'armies':{'armies':[]},'characters':{'characters':[actor]},
                    'nearby_targets':{'targets':[],'observation':'fixture'}}
            async def rpc(context,action,**kwargs):return values[action]
            controller.rpc=rpc;controller.prepare_city=AsyncMock();controller.paid_catalog=AsyncMock(return_value={'money':100,'queue_count':0,'options':[]})
            state,actions=await controller.catalog({'faction':17,'name':'scythia','turn':27},[],'',set())
            self.assertEqual(state['faction_name'],'Arverni')
            self.assertEqual(state['faction_description'],'Strong infantry')
            garrisons=[a['city_name'] for a in actions.values() if a['kind']=='garrison']
            self.assertEqual(garrisons,['Vesontio'])

    async def test_human_and_eleutheroi_never_start_a_model_process(self):
        with tempfile.TemporaryDirectory() as directory,patch('eb_ai.campaign.controller.CampaignGeneral') as general:
            controller=CampaignController(None,Path(directory),turn_seconds=60)
            for context in ({'faction':0,'human_turn':True,'managed':True},
                            {'faction':20,'human_turn':False,'managed':True},
                            {'faction':15,'human_turn':False,'managed':False}):
                with self.assertRaisesRegex(RuntimeError,'ready model-managed'):
                    await controller.run_turn(context)
            general.assert_not_called()

    async def test_all_faction_mode_still_never_plans_eleutheroi_or_unmanaged_turns(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory,patch('eb_ai.campaign.controller.CampaignGeneral') as general:
            controller=CampaignController(None,Path(directory),turn_seconds=60)
            controller.client=SimpleNamespace(record={'campaign_factions':'all'})
            for context in ({'faction':20,'human_turn':False,'managed':True},{'faction':0,'human_turn':True,'managed':False}):
                with self.assertRaisesRegex(RuntimeError,'ready model-managed'):
                    await controller.run_turn(context)
            general.assert_not_called()


class BesiegeOrderTests(unittest.IsolatedAsyncioTestCase):
    def controller(self,d,values,requests):
        async def rpc(context,action,**kwargs):return values.get(action,{'ok':True})
        async def request(context,action,**kwargs):
            requests.append((action,kwargs));return {'ok':True,'invoked':True,'reason':'issued'}
        client=SimpleNamespace(record={},request=request)
        controller=CampaignController(client,Path(d)/'controller',turn_seconds=60)
        controller.rpc=rpc;controller.prepare_city=AsyncMock();controller.paid_catalog=AsyncMock(return_value={'money':100,'queue_count':0,'options':[]})
        return controller

    async def test_settlements_offer_siege_without_assault_and_armies_do_not(self):
        general={'id':0,'identity':11,'name':'Malac','kind':5,'x':1,'y':1,'movement':40,'leading_units':3,'move_candidates':[]}
        values={'cities':{'money':100,'cities':[]},'armies':{'armies':[]},'characters':{'characters':[general]},
            'nearby_targets':{'observation':'fixture','targets':[{'kind':'city','faction':20,'id':4,'identity':77,'name':'Avaricum','x':2,'y':2,'units':None},
                {'kind':'army','faction':20,'id':5,'identity':78,'x':3,'y':1,'units':None}]}}
        with tempfile.TemporaryDirectory() as d:
            requests=[];controller=self.controller(d,values,requests)
            state,actions=await controller.catalog({'faction':10,'turn':40},[],'',set())
            kinds=sorted((a['kind'],a['target']['kind']) for a in actions.values() if a['kind'] in ('attack','besiege'))
            self.assertEqual(kinds,[('attack','army'),('attack','city'),('besiege','city')])
            besiege=next(k for k,a in actions.items() if a['kind']=='besiege')
            self.assertIn('wait without assaulting',next(p for p in state['actions'] if p['id']==besiege)['description'])
            values['characters']={'characters':[general]}
            controller.settle_encounter=AsyncMock(return_value=[])
            result=await controller.execute({'faction':10,'turn':40},actions[besiege])
            self.assertTrue(result['ok']);self.assertEqual([r[0] for r in requests],['attack_city'])
            self.assertTrue(controller.settle_encounter.await_args.kwargs['preserve_queued_siege'])
            attack=next(k for k,a in actions.items() if a['kind']=='attack' and a['target']['kind']=='city')
            await controller.execute({'faction':10,'turn':40},actions[attack])
            self.assertFalse(controller.settle_encounter.await_args.kwargs['preserve_queued_siege'])

    async def test_walled_settlements_are_only_besieged(self):
        general={'id':0,'identity':11,'name':'Malac','kind':5,'x':1,'y':1,'movement':40,'leading_units':3,'move_candidates':[]}
        def city(i,walls):return {'kind':'city','faction':20,'id':i,'identity':70+i,'name':'T'+str(i),'x':2,'y':2,'units':None,'walls':walls}
        values={'cities':{'money':100,'cities':[]},'armies':{'armies':[]},'characters':{'characters':[general]},
            'nearby_targets':{'observation':'fixture','targets':[city(1,'none'),city(2,'wooden_pallisade'),city(3,'stone_wall')]}}
        with tempfile.TemporaryDirectory() as d:
            controller=self.controller(d,values,[])
            state,actions=await controller.catalog({'faction':10,'turn':40},[],'',set())
        kinds=sorted((a['kind'],a['target']['name']) for a in actions.values() if a['kind'] in ('attack','besiege'))
        self.assertEqual(kinds,[('attack','T1'),('besiege','T1'),('besiege','T2'),('besiege','T3')])
        self.assertEqual({p.get('walls') for p in state['actions'] if p['id'].startswith('besiege')},{'none','wooden_pallisade','stone_wall'})


class NativeOptionsTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_catalog_and_queue_skip_the_panels(self):
        calls=[]
        city={'id':0,'identity':123,'name':'A','x':0,'y':0,'garrison_units':0,'auto_construction':False,'auto_recruitment':False,
              'buildings':[{'type':'defenses','level':0,'health_raw':100}]}
        build={'id':0,'type':'market','operation_raw':0,'level':1,'cost':800,'base_cost':800,'turns':2,'enabled':True,'validation':0}
        unit={'id':0,'unit':'hoplites','kind':0,'cost':500,'soldiers':120,'turns':1,'experience':0,'armour':0,'weapon':0,'enabled':True,'validation':0}
        async def request(context,action,**args):
            calls.append((action,args))
            if action=='cities':return {'ok':True,'money':1000,'cities':[city]}
            if action=='armies':return {'ok':True,'armies':[]}
            if action=='characters':return {'ok':True,'characters':[]}
            if action=='nearby_targets':return {'ok':True,'targets':[],'observation':'fixture'}
            if action=='native_city_options':
                return {'ok':True,'money':1000,'cities':[{'city':0,'identity':123,'build_automatic':False,'build_queue':0,'build':[build],
                        'recruit_automatic':False,'recruit_queue':0,'recruit':[unit]}]}
            if action=='retraining_options':return {'ok':True,'money':1000,'options':[],'queue_count':0}
            return {'ok':True,'invoked':True}
        client=SimpleNamespace(record={},request=request,native_city_options_supported=True)
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(client,Path(d)/'controller',turn_seconds=60)
            state,actions=await controller.catalog({'faction':16,'turn':5},[],'',set())
            names=[c[0] for c in calls]
            for panel in ('select_city','open_construction','open_recruitment','open_repair','construction_options','recruitment_options'):
                self.assertNotIn(panel,names)
            build_id=next(k for k,a in actions.items() if a['kind']=='build')
            recruit_id=next(k for k,a in actions.items() if a['kind']=='recruit')
            calls.clear()
            await controller.execute({'faction':16,'turn':5},actions[build_id])
            await controller.execute({'faction':16,'turn':5},actions[recruit_id])
        sent=[c for c in calls if c[0].endswith('_native')]
        self.assertEqual([c[0] for c in sent],['queue_construction_native','queue_recruitment_native'])
        self.assertEqual((sent[0][1]['building'],sent[0][1]['cost'],sent[0][1]['identity']),('market',800,123))
        self.assertEqual((sent[1][1]['unit'],sent[1][1]['soldiers']),('hoplites',120))


class SettleTests(unittest.IsolatedAsyncioTestCase):
    async def test_frame_waits_fall_back_to_wall_time_when_the_turn_hands_over(self):
        replies=[{'ok':True,'roots':[]},{'ok':False,'invoked':False,'reason':'managed NPC turn required'}]
        calls=[]
        async def request(context,action,**kw):calls.append(action);return replies.pop(0)
        client=SimpleNamespace(record={},request=request,frame_waits=True)
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(client,Path(d)/'c',turn_seconds=60)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()) as sleep:
                await controller.settle({'faction':1},.1)
        self.assertEqual(calls,['ui_state','ui_state'])
        self.assertAlmostEqual(sleep.await_args.args[0],.1*5/6)


class EncounterQuietTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_ready_map_for_one_frame_between_scrolls_does_not_end_the_encounter(self):
        # 2026-12-15 trace: after the result scroll the map read ready for a frame before the loot scroll opened.
        responses=[{'choices':['post_battle_confirm'],'pending':True,'map_ready':False},
            {'choices':[],'pending':False,'map_ready':True},
            {'choices':['loot_settlement_occupy_button'],'pending':True,'map_ready':False},
            {'choices':[],'pending':False,'map_ready':True}]
        calls=[]
        async def request(context,action,**arguments):
            if action=='encounter':return responses.pop(0) if len(responses)>1 else responses[0]
            calls.append(arguments['choice']);return {'ok':True,'invoked':True}
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(directory),turn_seconds=60)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
                await controller.settle_encounter({'faction':9})
        self.assertEqual(calls,['post_battle_confirm','loot_settlement_occupy_button'])


class MoveQuietTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_move_with_no_scroll_returns_at_the_first_ready_map(self):
        responses=[{'choices':[],'pending':True,'map_ready':False},{'choices':[],'pending':False,'map_ready':True},
                   {'choices':[],'pending':False,'map_ready':True}]
        async def request(context,action,**arguments):return responses.pop(0)
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(directory),turn_seconds=60)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
                await controller.settle_encounter({'faction':9},wait_for_map=True)
        self.assertEqual(len(responses),1)


class QueuedNotificationEncounterTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_queued_notification_icon_is_opened_then_acknowledged(self):
        queued={'identity':9,'event_type':49,'can_open':True}
        responses=[{'choices':[],'queued_notification':queued},
                   {'choices':[],'test_notification':{'identity':19,'event_type':49}},
                   {'choices':[],'pending':False,'map_ready':True}]
        sent=[]
        async def request(context,action,**kw):
            if action=='encounter':return responses.pop(0) if len(responses)>1 else responses[0]
            sent.append((action,kw.get('identity')));return {'ok':True,'invoked':True}
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(directory),turn_seconds=60)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
                await controller.settle_encounter({'faction':0,'turn':6,'serial':80})
        self.assertEqual(sent,[('open_test_report',9),('acknowledge_test_notification',19)])


class StaticCitiesTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_city_read_serves_a_run_of_static_orders_until_another_order(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import AsyncMock
        from eb_ai.campaign.controller import CampaignController
        with tempfile.TemporaryDirectory() as d:
            from types import SimpleNamespace
            controller=CampaignController(SimpleNamespace(record={},campaign_state={}),Path(d)/'c',turn_seconds=60)
            controller.rpc=AsyncMock(return_value={'cities':[{'id':0,'identity':5}]})
            context={'faction':3,'serial':9,'turn':4}
            await controller.static_cities(context);await controller.static_cities(context)
            self.assertEqual(controller.rpc.await_count,1)
            await controller.static_cities({**context,'serial':10})
            self.assertEqual(controller.rpc.await_count,2)
            controller._static_cities=None  # what execute() does before any non-static order
            await controller.static_cities({**context,'serial':10})
            self.assertEqual(controller.rpc.await_count,3)


class SpeculativeCatalogTests(unittest.TestCase):
    def test_prefetched_reads_stand_only_if_complete_and_every_city_is_manual(self):
        from eb_ai.campaign.controller import speculative_reads_valid
        manual={'cities':[{'auto_construction':False,'auto_recruitment':False}]}
        reads=(manual,{'armies':[]},{'characters':[]},{'targets':[]},None,None,None,None,None,None,None)
        self.assertTrue(speculative_reads_valid(reads))
        self.assertFalse(speculative_reads_valid(None))
        self.assertFalse(speculative_reads_valid((RuntimeError('x'),)+reads[1:]))
        automatic={'cities':[{'auto_construction':True,'auto_recruitment':False}]}
        self.assertFalse(speculative_reads_valid((automatic,)+reads[1:]))
        unknown={'cities':[{'auto_construction':None,'auto_recruitment':False}]}
        self.assertFalse(speculative_reads_valid((unknown,)+reads[1:]))


class ChainedMarchTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_second_march_continues_from_where_this_turns_march_stopped(self):
        sent=[]
        async def request(context,action,**kw):
            sent.append(action);return {'ok':False,'invoked':False,'reason':'no native path to the destination'}
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(directory),turn_seconds=60)
            controller.unselected_orders=True
            controller.rpc=AsyncMock(return_value={'characters':[{'id':4,'identity':77,'x':25,'y':20}]})
            context={'faction':2,'turn':4,'serial':97}
            action={'kind':'move','identity':77,'from_x':20,'from_y':20,'x':30,'y':20}
            refused=await controller.execute(context,action)
            self.assertIn('starting position changed',refused['reason']);self.assertEqual(sent,[])
            controller.marched_this_turn[(2,97,77)]=(25,20)
            await controller.execute(context,action)
            self.assertEqual(sent,['move_character'])


class StaticBatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_consecutive_native_orders_go_out_together_in_plan_order(self):
        sent=[];replies=[]
        gate=asyncio.Event()
        async def request(context,action,**kw):
            sent.append((action,kw.get('identity')))
            await gate.wait()
            return {'ok':True,'invoked':True}
        with tempfile.TemporaryDirectory() as directory:
            client=SimpleNamespace(record={},request=request,native_city_options_supported=True,native_tax_supported=True)
            controller=CampaignController(client,Path(directory),turn_seconds=60)
            controller.rpc=AsyncMock(return_value={'cities':[{'id':0,'identity':5,'auto_construction':False,'auto_recruitment':False},
                                                              {'id':1,'identity':6,'auto_construction':True,'auto_recruitment':True}]})
            build={'kind':'build','city_identity':5,'quote':{'type':'market','level':1,'cost':800,'operation_raw':0}}
            tax={'kind':'tax','city_identity':5,'from_level':1,'level':2}
            automatic={'kind':'recruit','city_identity':6,'quote':{'unit':'x','kind':0,'cost':300,'soldiers':40}}
            march={'kind':'move','identity':77}
            context={'faction':2,'turn':4,'serial':97}
            tasks=await controller.start_static_batch(context,[('b',build),('t',tax),('r',automatic),('m',march)])
            self.assertEqual(set(tasks),{'b','t'})
            await asyncio.sleep(0)
            # Both were sent before either answered, in plan order.
            self.assertEqual([a for a,_ in sent],['queue_construction_native','set_city_tax_native'])
            gate.set();await asyncio.gather(*tasks.values())
            self.assertEqual(controller.rpc.await_count,1)
            self.assertEqual(await controller.start_static_batch(context,[('m',march),('b',build)]),{})


class MergedArmyMarchTests(unittest.IsolatedAsyncioTestCase):
    async def test_join_then_march_moves_the_merged_army_under_its_leader(self):
        sent=[]
        async def request(context,action,**kw):
            sent.append((action,kw.get('character')));return {'ok':False,'invoked':False,'reason':'no native path to the destination'}
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(directory),turn_seconds=60)
            controller.unselected_orders=True
            joined={'id':4,'identity':77,'name':'Achaios','x':25,'y':20,'army_identity':900,'leading_units':0}
            leader={'id':6,'identity':88,'name':'Antiochos','x':25,'y':20,'army_identity':900,'leading_units':8}
            controller.rpc=AsyncMock(return_value={'characters':[joined,leader],'armies':[]})
            context={'faction':0,'turn':2,'serial':42}
            action={'kind':'move','identity':77,'from_x':20,'from_y':20,'x':30,'y':20}
            refused=await controller.execute(context,action)
            self.assertIn('starting position changed',refused['reason']);self.assertEqual(sent,[])
            controller.joined_this_turn[(0,42,77)]=None
            result=await controller.execute(context,action)
            self.assertEqual(sent,[('move_character',6)])
            self.assertEqual(result['moved_merged_army'],{'joined':'Achaios','leader':'Antiochos'})


    async def test_join_then_besiege_by_a_captain_who_is_gone_goes_to_the_army_he_joined(self):
        sent=[]
        async def request(context,action,**kw):
            sent.append((action,kw.get('character')));return {'ok':False,'invoked':False,'reason':'contextual enemy target is no longer currently visible/detected; replan'}
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(directory),turn_seconds=60)
            controller.unselected_orders=True
            leader={'id':6,'identity':88,'name':'Antiochos','x':25,'y':20,'army_identity':900,'leading_units':12}
            controller.rpc=AsyncMock(return_value={'characters':[leader],'armies':[]})
            context={'faction':0,'turn':2,'serial':42}
            action={'kind':'besiege','identity':77,'name':'Captain Heruhrabnaz','target':{'kind':'city','faction':20,'id':3,'identity':5}}
            refused=await controller.execute(context,action)
            self.assertIn('Character identity changed',refused['reason']);self.assertEqual(sent,[])
            controller.joined_this_turn[(0,42,77)]=88
            result=await controller.execute(context,action)
            self.assertEqual(sent,[('attack_city',6)])
            self.assertEqual(result['moved_merged_army'],{'joined':'Captain Heruhrabnaz','leader':'Antiochos'})

    async def test_an_entry_by_an_army_that_already_moved_says_so_to_the_bridge(self):
        sent=[]
        async def request(context,action,**kw):
            sent.append((action,kw.get('moved')));return {'ok':False,'invoked':False,'reason':'no native route this turn for an army that already moved'}
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(directory),turn_seconds=60)
            controller.unselected_orders=True
            captain={'id':4,'identity':77,'name':'Captain Burebista','x':128,'y':144,'movement':4.1,'army_identity':900,'leading_units':4}
            city={'id':2,'identity':55,'name':'Sarmiszegethusa','x':133,'y':150,'garrison_units':4}
            controller.rpc=AsyncMock(side_effect=lambda context,kind,**kw:{'characters':{'characters':[captain]},'cities':{'cities':[city]}}[kind])
            context={'faction':14,'turn':7,'serial':161}
            controller.turn_start_movement[(14,7)]={77:80.0}
            await controller.execute(context,{'kind':'garrison','identity':77,'city_identity':55})
            controller.turn_start_movement[(14,7)]={77:4.1}
            await controller.execute(context,{'kind':'garrison','identity':77,'city_identity':55})
        self.assertEqual(sent,[('garrison_city',1),('garrison_city',0)])

class VanishedBattleTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_assault_that_ends_without_a_result_scroll_is_not_waited_on(self):
        sent=[]
        reads=[{'choices':['siege_assault_button','siege_maintain_button'],'pending':False,'map_ready':False,'battle_count':0},
               {'choices':['prebattle_auto_resolve_button','prebattle_fight_button'],'pending':True,'map_ready':False,'battle_count':1}]
        quiet={'choices':[],'pending':False,'map_ready':True,'battle_count':0}
        async def request(context,action,**kw):
            if action=='encounter':return {'ok':True,**(reads.pop(0) if reads else quiet)}
            if action=='encounter_choice':sent.append(kw.get('choice'));return {'ok':True,'invoked':True}
            return {'ok':True,'roots':[]}
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(directory),turn_seconds=60)
            controller.rpc=lambda context,action,**kw:request(context,action,**kw)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
                results=await asyncio.wait_for(controller.settle_encounter({'faction':7,'turn':4,'serial':93}),5)
        self.assertEqual(sent,['siege_assault_button','prebattle_auto_resolve_button'])
        self.assertIn({'battle_ended_without_result_scroll':'prebattle_auto_resolve_button'},results)


class ClosingNotificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_acknowledged_popup_is_not_waited_on_while_it_closes(self):
        popup={'identity':19,'event_type':75}
        reads=[{'choices':[],'test_notification':popup}]+[{'choices':[],'test_notification':popup,'pending':False,'map_ready':True}]*30
        sent=[]
        async def request(context,action,**kw):
            if action=='encounter':return {'ok':True,**reads.pop(0)}
            sent.append(action);return {'ok':True,'invoked':True}
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(directory),turn_seconds=60)
            controller.rpc=lambda context,action,**kw:request(context,action,**kw)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
                await controller.settle_encounter({'faction':1,'turn':0,'serial':16})
        self.assertEqual(sent.count('acknowledge_test_notification'),1)
        self.assertGreater(len(reads),25) # returned after a read or two, not after the popup closed


class ClosingNotificationSeriesTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_series_still_opens_one_popup_at_a_time(self):
        first={'identity':19,'event_type':49};icon={'identity':30,'event_type':49,'can_open':True}
        reads=[{'choices':[],'test_notification':first}]+[{'choices':[],'test_notification':first,'queued_notification':icon}]*5+\
              [{'choices':[],'queued_notification':icon}]+[{'choices':[],'pending':False,'map_ready':True}]*5
        sent=[]
        async def request(context,action,**kw):
            if action=='encounter':return {'ok':True,**(reads.pop(0) if reads else {'choices':[],'map_ready':True})}
            sent.append((action,kw.get('identity')));return {'ok':True,'invoked':True}
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(directory),turn_seconds=60)
            controller.rpc=lambda context,action,**kw:request(context,action,**kw)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
                await controller.settle_encounter({'faction':1,'turn':0,'serial':16})
        # The queued icon is opened only after the first popup has closed, and only once.
        self.assertEqual(sent,[('acknowledge_test_notification',19),('open_test_report',30)])


class LongPopupSeriesTests(unittest.IsolatedAsyncioTestCase):
    async def run_reads(self,reads,clock=None):
        sent=[]
        async def request(context,action,**kw):
            if action=='encounter':return {'ok':True,**(reads.pop(0) if reads else {'choices':[],'pending':False,'map_ready':True})}
            sent.append((action,kw.get('identity')));return {'ok':True,'invoked':True}
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(directory),turn_seconds=60)
            controller.rpc=lambda context,action,**kw:request(context,action,**kw)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
                if clock is None:await controller.settle_encounter({'faction':0,'turn':1,'serial':21})
                else:
                    with patch('eb_ai.campaign.controller.time.monotonic',side_effect=clock):
                        await controller.settle_encounter({'faction':0,'turn':1,'serial':21})
        return sent

    async def test_ten_turn_start_messages_are_all_handled(self):
        reads=[]
        for i in range(10):
            reads+=[{'choices':[],'queued_notification':{'identity':100+i,'event_type':49,'can_open':True}},
                    {'choices':[],'test_notification':{'identity':100+i,'event_type':49}}]
        sent=await self.run_reads(reads)
        self.assertEqual(len(sent),20)

    async def test_a_popup_handled_twice_and_back_again_is_a_loop(self):
        a={'identity':7,'event_type':49};b={'identity':8,'event_type':49}
        # Two popups keep coming back in turn, each time after the 3 s closing window.
        reads=[{'choices':[],'test_notification':a},{'choices':[],'test_notification':b}]*3
        with self.assertRaisesRegex(RuntimeError,'reappeared after being handled twice'):
            await self.run_reads(reads,clock=__import__('itertools').count(0,2))


class ExchangePanelDuringWaitTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_exchange_panel_holding_the_map_is_closed_once(self):
        reads=[{'choices':[],'pending':True,'map_ready':False}]*3
        sent=[];panel=[True]
        async def request(context,action,**kw):
            if action=='encounter':return {'ok':True,**(reads.pop(0) if reads else {'choices':[],'pending':False,'map_ready':True})}
            if action=='ui_state':return {'ok':True,'roots':[{'name':'exchange_scroll'}] if panel[0] else []}
            if action=='close_exchange_panel':panel[0]=False
            sent.append(action);return {'ok':True,'invoked':True}
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={},request=request,close_exchange_supported=True),Path(directory),turn_seconds=60)
            controller.rpc=lambda context,action,**kw:request(context,action,**kw)
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()), \
                 patch('eb_ai.campaign.controller.time.monotonic',side_effect=__import__('itertools').count(0,1)):
                results=await controller.settle_encounter({'faction':0,'turn':1,'serial':21},wait_for_map=True)
        self.assertEqual(sent,['close_exchange_panel']);self.assertTrue(results[0]['closed_exchange_panel'])


class QuietEncounterTests(unittest.TestCase):
    def test_only_a_settled_map_is_quiet(self):
        from eb_ai.campaign.controller import quiet_encounter
        self.assertTrue(quiet_encounter({'choices':[],'pending':False,'map_ready':True}))
        self.assertFalse(quiet_encounter({'choices':['post_battle_confirm']}))
        self.assertFalse(quiet_encounter({'choices':[],'pending':True}))
        self.assertFalse(quiet_encounter({'choices':[],'map_ready':False}))
        self.assertFalse(quiet_encounter({'choices':[],'queued_notification':{'can_open':True}}))
        self.assertFalse(quiet_encounter({'choices':[],'pending':False,'map_ready':True,'capture_pending':12345}))
        popup={'identity':5,'event_type':75}
        self.assertFalse(quiet_encounter({'choices':[],'test_notification':popup}))
        self.assertTrue(quiet_encounter({'choices':[],'test_notification':popup},{('notification',5,75):1.0}))


class ClosingPopupWithChoicesTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_closing_popup_is_not_acknowledged_again_when_a_scroll_opens(self):
        popup={'identity':5,'event_type':75}
        reads=[{'choices':['siege_assault_button','siege_maintain_button'],'test_notification':popup,'pending':False,'map_ready':False}]+\
              [{'choices':[],'pending':False,'map_ready':True}]*8
        sent=[]
        async def request(context,action,**kw):
            if action=='encounter':return {'ok':True,**(reads.pop(0) if reads else {'choices':[],'map_ready':True})}
            sent.append((action,kw.get('choice') or kw.get('identity')));return {'ok':True,'invoked':True}
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(directory),turn_seconds=60)
            controller.rpc=lambda context,action,**kw:request(context,action,**kw)
            controller.closing_notifications[('notification',5,75)]=__import__('time').monotonic()
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
                await controller.settle_encounter({'faction':13,'turn':0,'serial':17},preserve_queued_siege=True)
        self.assertNotIn(('acknowledge_test_notification',5),sent)
        self.assertIn(('encounter_choice','siege_maintain_button'),sent)


class EconomyForecastTests(unittest.TestCase):
    # Rows in the settlement scroll's order: farms taxes mining trade tribute_in demolition looting buildings admin
    # | wages upkeep construction recruitment tribute_out corruption games_and_races devastation
    CITY={'ledger_lines':[100,400,0,250,0,0,0,30,20, 50,600,800,0,0,60,0,0],
          'last_ledger_lines':[100,380,0,250,0,0,0,30,20, 50,600,0,0,0,60,0,0],
          'order_lines':[4,2,0,0,0,0,0,0,0,0, 3,0,6]+[0]*12}

    def test_city_ledger_names_every_row_and_separates_one_off_spending(self):
        from eb_ai.campaign.ledger import city_ledger
        ledger=city_ledger(self.CITY)
        self.assertEqual(ledger['income'],{'farms':100,'taxes':400,'trade':250,'buildings':30,'admin':20})
        self.assertEqual(ledger['costs'],{'wages':50,'upkeep':600,'corruption':60})
        self.assertEqual(ledger['recurring_net'],90)
        self.assertEqual(ledger['one_off_this_turn'],{'construction':-800})
        self.assertEqual(ledger['last_turn_recurring_net'],70)
        self.assertEqual(ledger['public_order'],{'raising':{'garrison':20,'law_buildings':10},'lowering':{'squalor':15,'culture':30}})
        self.assertIsNone(city_ledger({'ledger_lines':[1,2]}))
        split=city_ledger({**self.CITY,'trade_partners':[{'region':3,'settlement':'Tarsos','value':200},{'region':9,'settlement':'','value':50}]})
        self.assertEqual(split['trade_by_partner'],{'Tarsos':200,'region 9':50})
        self.assertNotIn('trade_partner_rows_cover',split)
        sea=city_ledger({**self.CITY,'trade_partners':[{'region':3,'settlement':'Tarsos','value':200}],
                         'sea_trade_partners':[{'list':0,'region':7,'settlement':'Rhodos','value':30},{'list':1,'region':8,'settlement':'','value':20}]})
        self.assertEqual(sea['trade_by_partner'],{'Tarsos':200,'Rhodos (by sea)':30,'region 8 (by sea)':20})

    def test_forecast_adds_what_the_settlement_rows_did_not_list_last_turn(self):
        from eb_ai.campaign.controller import economy_history
        from eb_ai.campaign.ledger import faction_budget,closing_record
        cities=[self.CITY,{'ledger_lines':[0]*9+[0,500,0,300,0,0,0,0]},{'economy':None}]
        budget=faction_budget(cities)
        self.assertEqual(budget['recurring_net'],-410)
        self.assertEqual(budget['spent_this_turn'],{'construction':800,'recruitment':300})
        previous={'closing_balance':20000,'turn':4,'closing_ledger':closing_record(cities)}
        h=economy_history(19900,5,previous,19100,budget)
        self.assertEqual(h['observed_between_turn_cash_change'],-100)
        self.assertEqual(h['last_turn']['not_in_settlement_rows'],310)
        self.assertEqual(h['expected_cash_change_next_turn'],-100)

    def test_without_an_observation_the_settlement_deficit_is_qualified(self):
        from eb_ai.campaign.controller import economy_history
        from eb_ai.campaign.ledger import faction_budget
        h=economy_history(35000,0,{},35000,faction_budget([self.CITY]))
        self.assertIsNone(h['observed_between_turn_cash_change'])
        self.assertEqual(h['expected_cash_change_next_turn'],90)
        self.assertIn('do not disband',h['forecast_basis'])


class RefusedTravelTests(unittest.TestCase):
    def test_a_march_refused_for_lack_of_a_land_path_is_remembered_from_its_tile(self):
        from eb_ai.campaign.controller import travel_refusal,refused_travel_targets
        action={'kind':'move','identity':77,'from_x':10,'from_y':20,'x':30,'y':40}
        refusal=travel_refusal(action,{'ok':False,'reason':'no native path to the destination; no nearby tile has a native path either'},6)
        self.assertEqual(refusal,{'identity':77,'from':[10,20],'target':[30,40],'turn':6})
        self.assertIsNone(travel_refusal(action,{'ok':True,'invoked':True,'reason':'native path-planned movement issued'},6))
        self.assertIsNone(travel_refusal(action,{'ok':False,'reason':'Character identity changed; replan'},6))
        self.assertEqual(refused_travel_targets([refusal],{'identity':77,'x':10,'y':20}),[[30,40]])
        self.assertEqual(refused_travel_targets([refusal],{'identity':77,'x':11,'y':20}),[])

    def test_validation_drops_the_same_march_from_the_same_tile_and_keeps_the_rest(self):
        from eb_ai.campaign.general import CampaignPlan,CharacterMarch,validate_actions
        context={'money':100,'actions':[{'id':'end_turn','kind':'end_turn'}],'character_march_bounds':{'width':300,'height':300},
                 'character_march_catalog':[{'character_id':6,'x':10,'y':20,'refused_targets_from_here':[[30,40]]},
                                            {'character_id':7,'x':50,'y':50}]}
        plan=CampaignPlan(intent='i',note='n',actions=['end_turn'],character_marches=[
            CharacterMarch(character_id=6,target_x=30,target_y=40),CharacterMarch(character_id=7,target_x=55,target_y=52)])
        validate_actions(plan,context)
        self.assertEqual([(m.character_id,m.target_x) for m in plan.character_marches],[(7,55)])


class MeasuredBuildingEffectTests(unittest.TestCase):
    def test_measured_effects_reach_the_matching_reference_level(self):
        from eb_ai.campaign.buildings import relevant
        packet={'scope':'s','buildings':{'health':[{'name':'baths','cost':1000}]},'measured':{'health 0':{'public_order_points':5}}}
        out=relevant(packet,[{'buildings':[{'type':'health','level':0}]}])
        self.assertEqual(out['levels'],[{'type':'health','name':'baths','cost':1000,'measured_in_earlier_campaigns':{'public_order_points':5}}])

    def test_summary_needs_three_samples_and_nets_the_control(self):
        import tempfile
        from eb_ai.campaign.building_effects import summarize
        rows=[{'session':'a','type':'market','level':1,'net_change':{'trade':v,'order':0}} for v in (0.10,0.12,0.30)]+[
              {'session':'a','type':'temple','level':0,'net_change':{'order':10}},{'session':'b','empty':True}]
        with tempfile.NamedTemporaryFile('w',suffix='.jsonl',delete=False) as f:
            f.write('\n'.join(json.dumps(r) for r in rows)+'\n')
        effects=summarize(f.name)['effects'];os.unlink(f.name)
        self.assertEqual(effects['market 1'],{'samples':3,'measured':{'trade_change_percent':12.0}})
        self.assertEqual(effects['temple 0'],{'samples':1})


class CityPolicyTests(unittest.TestCase):
    STATE={'cities':[
        {'id':0,'identity':None,'name':'A','economy':{'public_order_percent':160},'tax':{'current_level':1},'queues':{'construction':[]}},
        {'id':1,'identity':None,'name':'B','economy':{'public_order_percent':90},'tax':{'current_level':2},'queues':{'construction':[{'type':'x'}]}},
        {'id':2,'identity':None,'name':'C','economy':{'public_order_percent':120},'tax':{'current_level':0},'queues':{'construction':[]}}]}
    OFFERED={'tax-a3':{'kind':'tax','city_identity':10,'city_name':'A','level':3},'tax-a2':{'kind':'tax','city_identity':10,'city_name':'A','level':2},
             'tax-b1':{'kind':'tax','city_identity':11,'city_name':'B','level':1},'tax-b0':{'kind':'tax','city_identity':11,'city_name':'B','level':0},
             'tax-c1':{'kind':'tax','city_identity':12,'city_name':'C','level':1},
             'build-a-market':{'kind':'build','city_identity':10,'city_name':'A','quote':{'type':'market','cost':3500}},
             'build-a-farms':{'kind':'build','city_identity':10,'city_name':'A','quote':{'type':'farms2','cost':1600}},
             'build-c-farms':{'kind':'build','city_identity':12,'city_name':'C','quote':{'type':'farms2','cost':1600}},
             'build-c-health':{'kind':'build','city_identity':12,'city_name':'C','quote':{'type':'health','cost':1000}}}

    def test_tax_rule_keeps_the_minimum_order_and_builds_follow_priorities_within_budget(self):
        from eb_ai.campaign.city_policies import policy_orders
        policy={'tax':'highest_keeping_order','min_public_order':100,'build_priorities':['market','health'],'build_budget_per_turn':4000,'keep_reserve':1000}
        out=[k for k,_ in policy_orders(policy,self.STATE,self.OFFERED,set(),20000)]
        # A at 160% normal tax: very high gives 160-40=120 >= 100. B at 90% high: normal gives 110. C at 120% low: normal gives 90 < 100, stays.
        self.assertEqual(out[:2],['tax-a3','tax-b1'])
        # A gets a market (3500); C has no market offered, health 1000 would exceed the 500 left.
        self.assertEqual(out[2:],['build-a-market'])

    def test_touched_and_excluded_settlements_and_the_reserve_are_respected(self):
        from eb_ai.campaign.city_policies import policy_orders
        policy={'tax':'highest_keeping_order','build_priorities':['farms2'],'build_budget_per_turn':10000,'keep_reserve':2000,'exclude_city_ids':[1]}
        out=[k for k,_ in policy_orders(policy,self.STATE,self.OFFERED,{'A'},3700)]
        self.assertEqual(out,['build-c-farms'])
        self.assertEqual(policy_orders(None,self.STATE,self.OFFERED,set(),9999),[])


class TargetWorthTests(unittest.TestCase):
    def test_own_settlements_give_the_median_recurring_net_per_size(self):
        from eb_ai.campaign.advisor import own_net_by_level
        # farms 500, upkeep 800, corruption 100: yield 400 whatever the upkeep of the troops inside.
        row=lambda farms,corruption,level:{'settlement_level':level,'ledger_lines':[farms]+[0]*9+[800]+[0]*3+[corruption,0,0]}
        out=own_net_by_level([row(500,100,2),row(300,0,2),row(200,50,2),row(900,0,3),{'settlement_level':1}])
        self.assertEqual(out,{2:{'median':300,'of':3},3:{'median':900,'of':1}})


class DiplomacyFindingTests(unittest.TestCase):
    STATE={'faction':0,'cities':[{'name':'Home','x':0,'y':0}],
           'diplomacy':{'relations':[{'faction':3,'state':'peace','trade_rights':False,'faction_name':'Pontos'},
                                     {'faction':4,'state':'peace','trade_rights':True,'faction_name':'Epeiros'}]},
           'fog_of_war':{'known_settlements':[{'name':'Sinope','x':12,'y':0,'currently_visible':True,'current_owner':3},
                                               {'name':'Ambrakia','x':3,'y':0,'currently_visible':True,'current_owner':4}]}}

    def test_an_idle_diplomat_is_pointed_at_a_faction_it_can_negotiate_with(self):
        from eb_ai.campaign.advisor import diplomacy_findings
        state={**self.STATE,'characters':[{'name':'Ariston','role':'diplomat','x':1,'y':0,'order_idle':True,'moving':False}]}
        out=diplomacy_findings(state,[])
        self.assertEqual(len(out),1);self.assertIn('Sinope of Pontos (trade rights) is 11 tiles away',out[0]['finding'])

    def test_without_a_diplomat_the_recruit_action_is_named(self):
        from eb_ai.campaign.advisor import diplomacy_findings
        out=diplomacy_findings({**self.STATE,'characters':[]},[{'id':'recruit-1','description':'recruit agent:diplomat in Home'}])
        self.assertEqual(out[0]['actions'],['recruit-1']);self.assertIn('Pontos',out[0]['finding'])


class AgentFindingTests(unittest.TestCase):
    def test_idle_and_surplus_agents_are_named_with_their_wages(self):
        from eb_ai.campaign.advisor import agent_findings
        spies=[{'name':'S'+str(i),'role':'spy','order_idle':False,'moving':True} for i in range(3)]
        state={'cities':[{'name':'Home'}],'characters':spies+[{'name':'Ariston','role':'diplomat','order_idle':True,'moving':False}]}
        out=agent_findings(state,[])
        self.assertEqual(len(out),1);text=out[0]['finding']
        self.assertIn('3 spies, 1 diplomat, about 350 wages a turn',text)
        self.assertIn('Idle: Ariston (diplomat)',text);self.assertIn('More spies than useful',text)

    def test_busy_agents_within_limits_say_nothing(self):
        from eb_ai.campaign.advisor import agent_findings
        state={'cities':[{'name':'Home'}],'characters':[{'name':'S','role':'spy','order_idle':False,'moving':True}]}
        self.assertEqual(agent_findings(state,[]),[])


class AncillaryTransferTests(unittest.TestCase):
    RAW='''Ancillary actor
    ExcludedAncillaries comedian, playwright
    Effect Unrest  -1
;---
Ancillary comedian
    Effect Unrest -1
Ancillary chirurgeon
    Unique
    Effect Command 1
    Effect Influence  1
'''

    def test_parse_reads_effects_exclusions_and_unique(self):
        from eb_ai.campaign.ancillaries import parse,describe
        ref=parse(self.RAW)
        self.assertEqual(ref['actor'],{'effects':{'Unrest':-1},'excluded':['comedian','playwright'],'exclude_cultures':[],'unique':False})
        self.assertTrue(ref['chirurgeon']['unique'])
        self.assertEqual(describe('chirurgeon',ref),'chirurgeon (Command +1, Influence +1)')

    def test_only_same_stack_transfers_with_room_and_no_clash_are_offered(self):
        from eb_ai.campaign.ancillaries import parse,transfers
        ref=parse(self.RAW)
        a={'name':'A','kind':5,'x':1,'y':1,'army_identity':9,'ancillaries':['actor','chirurgeon']}
        b={'name':'B','kind':5,'x':1,'y':1,'army_identity':0,'ancillaries':['comedian']}  # joined A's stack
        c={'name':'C','kind':5,'x':2,'y':1,'ancillaries':[]}
        full={'name':'F','kind':5,'x':3,'y':3,'ancillaries':['x%d'%i for i in range(8)]}
        d={'name':'D','kind':5,'x':3,'y':3,'ancillaries':['chirurgeon']}
        out={(g['name'],r['name'],n) for g,r,n in transfers([a,b,c,full,d],ref)}
        # actor clashes with B's comedian (either list); C is in another stack; F is full.
        self.assertEqual(out,{('A','B','chirurgeon'),('F','D','x0'),('F','D','x1'),('F','D','x2'),('F','D','x3'),('F','D','x4'),('F','D','x5'),('F','D','x6'),('F','D','x7')})


class VanishedLeaderMarchTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_captain_who_vanishes_because_his_army_merged_on_arrival_is_accounted_for(self):
        captain={'id':8,'identity':42,'kind':4,'name':'Captain Aristides','x':126,'y':120,'army_identity':7,'leading_units':2,'movement':80.0}
        state={'moved':False}
        async def request(context,action,**kw):
            state['moved']=True;return {'ok':True,'invoked':True,'reason':'native path-planned movement issued to the nearest usable tile'}
        async def rpc(context,action,**kw):
            if action=='characters':return {'characters':[] if state['moved'] else [captain]}
            if action=='armies':return {'armies':[{'identity':7,'units':[{'identity':1},{'identity':2}]}] if not state['moved'] else [{'identity':9,'units':[{'identity':1},{'identity':2},{'identity':3}]}]}
            return {}
        with tempfile.TemporaryDirectory() as directory:
            controller=CampaignController(SimpleNamespace(record={},request=request),Path(directory),turn_seconds=60)
            controller.rpc=rpc;controller.unselected_orders=True
            controller.await_transition=AsyncMock();controller.settle_encounter=AsyncMock(return_value=[])
            controller.marched_this_turn={}
            result=await controller.execute({'faction':19,'turn':106,'serial':1},{'kind':'move','identity':42,'x':112,'y':137,'from_x':126,'from_y':120,'movement':80.0})
        self.assertEqual(result['movement_status'],'merged-on-arrival');self.assertEqual(result['merged_into'],[9])


class EmptySettlementEntryTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_march_is_only_for_a_settlement_without_a_garrison_army(self):
        general={'id':1,'identity':11,'name':'Stasanor','kind':4,'x':348,'y':166,'movement':200,'leading_units':3,
                 'army_identity':5,'move_candidates':[],'queued_route_segments':0}
        city={'id':0,'identity':22,'name':'Gava','x':349,'y':167,'garrison_units':0,'garrison_army':True,
              'auto_construction':False,'auto_recruitment':False,'buildings':[]}
        async def request(context,action,**args):
            if action=='cities':return {'ok':True,'money':1000,'cities':[city]}
            if action=='armies':return {'ok':True,'armies':[]}
            if action=='characters':return {'ok':True,'characters':[general]}
            if action=='nearby_targets':return {'ok':True,'targets':[],'observation':'fixture'}
            if action=='native_city_options':
                return {'ok':True,'money':1000,'cities':[{'city':0,'identity':22,'build_automatic':False,'build_queue':0,'build':[],
                        'recruit_automatic':False,'recruit_queue':0,'recruit':[]}]}
            if action=='retraining_options':return {'ok':True,'money':1000,'options':[],'queue_count':0}
            return {'ok':True,'invoked':True}
        client=SimpleNamespace(record={},request=request,native_city_options_supported=True)
        def entries(actions):return {a['kind'] for a in actions.values() if a.get('city_name')=='Gava' or a.get('enter_city')=='Gava'}
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(client,Path(d)/'controller',turn_seconds=60)
            _,actions=await controller.catalog({'faction':1,'turn':128},[],'',set())
            self.assertEqual(entries(actions),{'garrison'})
            city['garrison_army']=False
            _,actions=await controller.catalog({'faction':1,'turn':128},[],'',set())
            self.assertEqual(entries(actions),{'move'})


class EndTurnPrefetchedEncounterTests(unittest.IsolatedAsyncioTestCase):
    async def test_prefetched_encounter_skips_pre_end_turn_rpc(self):
        calls=[]
        async def request(context,action,**args):
            calls.append(action)
            if action=='end_turn':
                return {'ok':True,'invoked':True,'actor_balance_after':500}
            raise AssertionError(f'unexpected rpc {action}')
        client=SimpleNamespace(record={},request=request,encounter_roots_supported=True)
        prefetched={'ok':True,'pending':False,'choices':[],'notifications':[],'roots':[],'end_turn_ready':True}
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(client,Path(d)/'controller',turn_seconds=60)
            out=await controller.execute({'faction':0,'turn':0,'serial':1},{'kind':'end_turn'},prefetched_encounter=prefetched)
        self.assertTrue(out['ok'])
        self.assertEqual(calls,['end_turn'])

    async def test_closing_notifications_clears_on_turn_serial_change(self):
        popup={'identity':1195905876,'event_type':72}
        acked=[]
        async def request(context,action,**kw):
            if action=='encounter':
                # First encounter in each turn shows the popup; second encounter is quiet after acknowledge.
                if (context['serial'],popup['identity']) not in acked:
                    return {'ok':True,'choices':[],'pending':False,'map_ready':True,'test_notification':popup}
                return {'ok':True,'choices':[],'pending':False,'map_ready':True}
            if action=='acknowledge_test_notification':
                acked.append((context['serial'],kw['identity']))
                return {'ok':True,'invoked':True}
            raise AssertionError(f'unexpected {action}')
        client=SimpleNamespace(record={},request=request)
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(client,Path(d)/'controller',turn_seconds=60)
            controller.rpc=request
            with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
                await controller.settle_encounter({'faction':1,'turn':2,'serial':58},preserve_queued_siege=True)
                await controller.settle_encounter({'faction':18,'turn':2,'serial':60},preserve_queued_siege=True)
        self.assertEqual(acked,[(58,1195905876),(60,1195905876)])

    async def test_settle_encounter_allow_turn_advance_uses_request_or_advance(self):
        advanced=False
        async def request_or_advance(ctx,action,**kw):
            nonlocal advanced;advanced=True;return None
        client=SimpleNamespace(record={},context={'faction':4,'turn':2,'serial':46},
                               request=AsyncMock(side_effect=AssertionError('should use request_or_advance')),
                               request_or_advance=request_or_advance)
        with tempfile.TemporaryDirectory() as d:
            controller=CampaignController(client,Path(d)/'controller',turn_seconds=60)
            res=await controller.settle_encounter({'faction':4,'turn':2,'serial':46},allow_turn_advance=True)
        self.assertTrue(advanced)
        self.assertEqual(res,[])
