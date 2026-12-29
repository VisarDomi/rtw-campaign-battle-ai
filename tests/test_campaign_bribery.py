from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,patch
from eb_ai.campaign.bribery import execute


class BriberyExecutionTests(unittest.IsolatedAsyncioTestCase):
    def fixtures(self,*,success=True,transferred=True,quote_cost=1000,**changes):
        actor={'id':4,'identity':100,'named_record_identity':101,'kind':2}
        target={'id':3,'identity':200,'faction':11,'kind':'agent'}
        action={'kind':'bribe','identity':100,'actor_record_identity':101,'target':target,'cost':1000}
        event={'mission':'bribe','owner':6,'actor_record_identity':101,'target_faction':11,'target_record_identity':201,
            'native_result':int(success),'guard_refused':False,'guard_checked':success,
            'guard_price':1000 if success else 0,'observed_debit':1000 if success else 0,**changes}
        client=SimpleNamespace(agent_results=[],failure=None)
        async def request(context,kind,**arguments):
            if kind=='bribe_agent_quote':return {'ok':True,'eligible':True,'affordable':True,'cost':quote_cost}
            self.assertEqual(kind,'bribe_agent');self.assertEqual(arguments['max_cost'],1000)
            client.agent_results.append(event);return {'ok':True,'invoked':True}
        client.request=AsyncMock(side_effect=request)
        async def rpc(context,kind,**arguments):
            if kind=='characters':return {'characters':[actor]+([{'named_record_identity':201}] if client.agent_results and transferred and success else [])}
            if kind=='nearby_targets':return {'targets':[target]}
            if kind=='cities':return {'money':4000 if success else 5000}
            self.assertEqual(kind,'select_character');return {'ok':True}
        return SimpleNamespace(client=client,rpc=AsyncMock(side_effect=rpc),settle_encounter=AsyncMock()),action

    async def test_actual_conversion_requires_payment_and_exact_owned_record(self):
        controller,action=self.fixtures()
        with patch('eb_ai.campaign.bribery.asyncio.sleep',new=AsyncMock()):result=await execute(controller,{'faction':6},action)
        self.assertTrue(result['mission_succeeded']);self.assertEqual(result['native_price_paid'],1000)
        self.assertEqual(result['actor_balance_after'],4000);controller.settle_encounter.assert_awaited_once()

    async def test_completed_native_failure_is_not_a_transfer_or_a_charge(self):
        controller,action=self.fixtures(success=False)
        with patch('eb_ai.campaign.bribery.asyncio.sleep',new=AsyncMock()):result=await execute(controller,{'faction':6},action)
        self.assertFalse(result['mission_succeeded']);self.assertEqual(result['native_price_paid'],0)
        controller.settle_encounter.assert_awaited_once()

    async def test_invalid_payment_missing_record_or_guard_refusal_never_passes(self):
        for changes in ({'guard_checked':False},{'guard_price':1001},{'observed_debit':999},
                        {'transferred':False},{'guard_refused':True,'native_result':None}):
            controller,action=self.fixtures(**changes)
            with self.subTest(changes=changes),patch('eb_ai.campaign.bribery.asyncio.sleep',new=AsyncMock()),self.assertRaises(RuntimeError):
                await execute(controller,{'faction':6},action)
            self.assertEqual([c.args[1] for c in controller.client.request.await_args_list],['bribe_agent_quote','bribe_agent'])
            controller.settle_encounter.assert_not_awaited()

    async def test_changed_price_refuses_before_selection_or_mission(self):
        controller,action=self.fixtures(quote_cost=2000)
        result=await execute(controller,{'faction':6},action)
        self.assertFalse(result['invoked']);self.assertEqual(controller.client.request.await_count,1)
        self.assertEqual([c.args[1] for c in controller.rpc.await_args_list],['characters','nearby_targets'])
