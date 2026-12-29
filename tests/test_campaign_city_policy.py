from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from eb_ai.campaign.controller import CampaignController


class CityPolicyAdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_city_policy_setters_are_skipped_only_for_observed_off_values(self):
        for fields,expected in (({'auto_construction':False,'auto_recruitment':False},['select_city']),
                ({},['select_city','construction_automation','recruitment_automation']),
                ({'auto_construction':False,'auto_recruitment':True},['select_city','recruitment_automation'])):
            with self.subTest(fields=fields):
                controller=object.__new__(CampaignController);controller.rpc=AsyncMock(return_value={'ok':True})
                await controller.prepare_city({'faction':5},{'id':0,**fields})
                self.assertEqual([call.args[1] for call in controller.rpc.await_args_list],expected)

    async def test_map_readiness_precedes_explicit_policy_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            requests = AsyncMock(side_effect=[{'end_turn_ready':True}, {'end_turn_ready':True},
                                             {'ok':True,'reason':'manual policies retained'}])
            controller = object.__new__(CampaignController)
            controller.client = SimpleNamespace(request=requests, model_city_policy_supported=True)
            controller.directory = Path(directory)
            value = await controller.await_interactive_map({'faction':9,'turn':0,'serial':1})
            self.assertTrue(value['city_policy']['ok'])
            self.assertEqual([call.args[1] for call in requests.await_args_list],
                             ['ui_state','ui_state','retain_model_city_policies'])

    async def test_battle_panel_during_the_wait_is_resolved_like_an_encounter(self):
        with tempfile.TemporaryDirectory() as directory:
            requests = AsyncMock(side_effect=[{'end_turn_ready':False,'roots':[{'name':'prebattle_scroll','identity':7}]},
                                             {'end_turn_ready':True},{'end_turn_ready':True}])
            controller = object.__new__(CampaignController)
            controller.client = SimpleNamespace(request=requests, model_city_policy_supported=False)
            controller.directory = Path(directory);controller.automatic_dialogue_outcomes=[]
            controller.settle_encounter = AsyncMock(return_value=[{'choice':'prebattle_auto_resolve_button'}])
            await controller.await_interactive_map({'faction':4,'turn':0,'serial':1})
            controller.settle_encounter.assert_awaited_once()
            self.assertEqual(controller.automatic_dialogue_outcomes[0]['kind'],'encounter_during_map_wait')
            self.assertEqual(controller.automatic_dialogue_outcomes[0]['result']['encounters'],[{'choice':'prebattle_auto_resolve_button'}])

    async def test_failed_policy_admission_blocks_model_observation(self):
        with tempfile.TemporaryDirectory() as directory:
            requests = AsyncMock(side_effect=[{'end_turn_ready':True}, {'end_turn_ready':True},
                                             RuntimeError('Native policy refusal')])
            controller = object.__new__(CampaignController)
            controller.client = SimpleNamespace(request=requests, model_city_policy_supported=True)
            controller.directory = Path(directory)
            with self.assertRaisesRegex(RuntimeError, 'Native policy refusal'):
                await controller.await_interactive_map({'faction':9,'turn':0,'serial':1})
            self.assertEqual(requests.await_count, 3)
