from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,patch

from eb_ai.campaign.controller import CampaignController,compile_plan_orders
from eb_ai.campaign.general import CampaignPlan,validate_actions


class TaxPlanValidationTests(unittest.TestCase):
    def test_conflicting_levels_for_one_city_are_refused_before_execution(self):
        plan=CampaignPlan(intent='Taxes',note='',actions=['high','low','end_turn'])
        state={'money':100,'actions':[{'id':'high','policy':'tax','city_id':3},
            {'id':'low','policy':'tax','city_id':3},{'id':'end_turn'}]}
        validate_actions(plan,state)
        self.assertEqual(plan.actions,['high','end_turn'])
        self.assertTrue(any('one tax level' in d for d in plan.dropped))
        native={'high':{'kind':'tax','city_identity':100,'level':2},
                'low':{'kind':'tax','city_identity':100,'level':0},'end_turn':{'kind':'end_turn'}}
        raw=CampaignPlan(intent='Taxes',note='',actions=['high','low','end_turn'])
        with self.assertRaisesRegex(ValueError,'one tax level'):compile_plan_orders(raw,native,set())
        self.assertEqual([k for k,_ in compile_plan_orders(plan,native,set())],['high','end_turn'])

    def test_one_policy_per_distinct_city_is_valid(self):
        plan=CampaignPlan(intent='Taxes',note='',actions=['high','low','end_turn'])
        validate_actions(plan,{'money':100,'actions':[{'id':'high','policy':'tax','city_id':3},
            {'id':'low','policy':'tax','city_id':4},{'id':'end_turn'}]})


class UnmodifiedPlanRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_validation_feedback_reuses_catalog_with_no_native_requests(self):
        with tempfile.TemporaryDirectory() as directory:
            client=SimpleNamespace(record={'unit':'owned','invocation':'exact'})
            controller=CampaignController(client,Path(directory),turn_seconds=60)
            controller.settle_encounter=AsyncMock(return_value=[]);controller.await_interactive_map=AsyncMock(return_value={})
            controller.catalog=AsyncMock(return_value=({'money':100},{'end_turn':{'kind':'end_turn'}}))
            controller.decide=AsyncMock(side_effect=[ValueError('Choose one tax level'),CampaignPlan(intent='Finish',note='Corrected',actions=['end_turn'])])
            controller.execute=AsyncMock(return_value={'ok':True,'invoked':True,'actor_balance_after':100})
            with patch('eb_ai.campaign.controller.CampaignGeneral',return_value=SimpleNamespace(close=AsyncMock())):
                result=await controller.run_turn({'faction':5,'turn':6,'serial':112,'managed':True})
            self.assertEqual(result['phase'],'orders-completed')
            self.assertEqual(controller.catalog.await_count,1)
            self.assertEqual(controller.execute.await_count,1)
            self.assertEqual(controller.decide.await_args_list[1].args[1]['plan_validation_feedback'],'Choose one tax level')


class TurnTimeLimitTests(unittest.IsolatedAsyncioTestCase):
    """A faction whose model runs out of its turn budget ends its turn natively instead of failing the round."""
    def controller(self,directory,decide):
        client=SimpleNamespace(record={'unit':'owned','invocation':'exact'})
        controller=CampaignController(client,Path(directory),turn_seconds=60)
        controller.settle_encounter=AsyncMock(return_value=[]);controller.await_interactive_map=AsyncMock(return_value={})
        controller.catalog=AsyncMock(return_value=({'money':100},{'build':{'kind':'build'},'end_turn':{'kind':'end_turn'}}))
        controller.decide=decide
        controller.execute=AsyncMock(return_value={'ok':True,'invoked':True,'actor_balance_after':100})
        return controller

    async def test_request_cut_by_the_budget_ends_the_turn(self):
        with tempfile.TemporaryDirectory() as directory:
            general=SimpleNamespace(close=AsyncMock(),timeout=120,last_request_cleanup_confirmed=True)
            now=[0.0]
            async def slow(_general,_state):
                now[0]=59.0;raise TimeoutError()
            controller=self.controller(directory,AsyncMock(side_effect=slow))
            with patch('eb_ai.campaign.controller.CampaignGeneral',return_value=general),\
                 patch('eb_ai.campaign.controller.time.monotonic',side_effect=lambda:now[0]):
                result=await controller.run_turn({'faction':5,'turn':6,'serial':112,'managed':True})
            self.assertEqual(result['phase'],'orders-completed')
            self.assertEqual([o['kind'] for o in result['outcomes']],['time_limit','end_turn'])
            self.assertEqual(controller.execute.await_args.args[1],{'kind':'end_turn'})
            self.assertEqual(general.timeout,60.0) # the request was bounded by the remaining budget

    async def test_used_budget_skips_the_model_and_keeps_executed_orders(self):
        with tempfile.TemporaryDirectory() as directory:
            general=SimpleNamespace(close=AsyncMock(),timeout=120,last_request_cleanup_confirmed=True)
            now=[0.0]
            decide=AsyncMock(return_value=CampaignPlan(intent='Build',note='n',actions=['build']))
            controller=self.controller(directory,decide)
            async def execute(_context,action):
                now[0]=50.0
                return {'ok':True,'invoked':True,'replan_required':action['kind']=='build','actor_balance_after':100}
            controller.execute=AsyncMock(side_effect=execute)
            with patch('eb_ai.campaign.controller.CampaignGeneral',return_value=general),\
                 patch('eb_ai.campaign.controller.time.monotonic',side_effect=lambda:now[0]):
                result=await controller.run_turn({'faction':5,'turn':6,'serial':112,'managed':True})
            self.assertEqual(decide.await_count,1)
            self.assertEqual([o.get('action_id') or o['kind'] for o in result['outcomes']],['build','time_limit','end_turn'])

    async def test_ordinary_timeout_with_budget_left_still_retries_once(self):
        with tempfile.TemporaryDirectory() as directory:
            general=SimpleNamespace(close=AsyncMock(),timeout=10,last_request_cleanup_confirmed=True)
            decide=AsyncMock(side_effect=[TimeoutError(),CampaignPlan(intent='Finish',note='',actions=['end_turn'])])
            controller=self.controller(directory,decide)
            with patch('eb_ai.campaign.controller.CampaignGeneral',return_value=general):
                result=await controller.run_turn({'faction':5,'turn':6,'serial':112,'managed':True})
            self.assertEqual([o['kind'] for o in result['outcomes']],['model_timeout','end_turn'])
