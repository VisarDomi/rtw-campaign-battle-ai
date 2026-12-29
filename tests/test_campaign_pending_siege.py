from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from eb_ai.campaign.controller import CampaignController


class PendingSiegePolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_inherited_approach_establishes_siege_before_fresh_model_decision(self):
        with tempfile.TemporaryDirectory() as directory:
            responses=iter([{'ok':True,'choices':['siege_assault_button','siege_maintain_button'],'map_ready':False},
                            {'ok':True,'choices':[],'map_ready':True}])
            async def request(context,kind,**arguments):
                if kind=='encounter':return next(responses,{'ok':True,'choices':[],'map_ready':True})
                self.assertEqual(arguments['choice'],'siege_maintain_button')
                return {'ok':True,'invoked':True}
            client=SimpleNamespace(record={},request=AsyncMock(side_effect=request))
            controller=CampaignController(client,Path(directory),turn_seconds=60)
            result=await controller.settle_encounter({'faction':12},preserve_queued_siege=True)
            self.assertEqual([r['choice'] for r in result],['siege_maintain_button'])

    async def test_assault_only_during_pending_end_remains_blocking(self):
        with tempfile.TemporaryDirectory() as directory:
            client=SimpleNamespace(record={},request=AsyncMock(return_value={'ok':True,'choices':['siege_assault_button']}))
            controller=CampaignController(client,Path(directory),turn_seconds=60)
            with self.assertRaisesRegex(RuntimeError,'encounter choices'):
                await controller.settle_encounter({'faction':12},allow_turn_advance=True)
            self.assertEqual(client.request.await_count,1)
