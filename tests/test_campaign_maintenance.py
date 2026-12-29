import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,patch

from eb_ai.campaign.controller import CampaignController


class MaintenanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory();self.addCleanup(self.directory.cleanup)
        self.client=SimpleNamespace(record={},request=AsyncMock())
        self.controller=CampaignController(self.client,Path(self.directory.name)/'controller',turn_seconds=60)
        self.unit={'identity':10,'type':'Infantry','campaign_soldiers':120}
        self.army={'identity':20,'garrison_city_identity':30,'units':[self.unit]}
        self.action={'kind':'disband','army_identity':20,'unit_identity':10,'unit_type':'Infantry'}

    async def test_disband_requires_same_owned_unit_and_current_eligibility(self):
        self.controller.rpc=AsyncMock(side_effect=[{'armies':[self.army]},
            {'options':[{'identity':10,'enabled':False}]}])
        result=await self.controller.execute({},self.action)
        self.assertFalse(result['invoked']);self.client.request.assert_not_awaited()

    async def test_missing_lifetime_binding_remains_a_clean_refusal(self):
        self.controller.rpc=AsyncMock(side_effect=[{'armies':[self.army]},
            {'options':[{'identity':10,'enabled':True}],'roster_sha256':'a'*64},
            {'cities':[{'id':0,'identity':30}]},{},{}])
        self.controller.await_interactive_map=AsyncMock()
        self.client.request.return_value={'ok':False,'invoked':False,'reason':'native lifetime handle unavailable'}
        with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
            result=await self.controller.execute({},self.action)
        self.assertFalse(result['invoked']);self.client.request.assert_awaited_once()

    async def test_disband_accepts_exact_removal_and_checks_unrelated_troops(self):
        other={'identity':21,'units':[{'identity':11,'type':'Archers','campaign_soldiers':80}]}
        self.controller.rpc=AsyncMock(side_effect=[{'armies':[self.army,other]},
            {'options':[{'identity':10,'enabled':True}],'roster_sha256':'a'*64},
            {'cities':[{'id':0,'identity':30}]},{},{},{'armies':[other]}])
        self.controller.await_interactive_map=AsyncMock();self.client.request.return_value={'ok':True,'invoked':True}
        with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):result=await self.controller.execute({},self.action)
        self.assertEqual(result['removed_soldiers'],120)
        self.assertEqual(self.client.request.await_args.kwargs['roster_sha256'],'a'*64)

    async def test_unconfirmed_disband_is_not_replayed(self):
        self.controller.rpc=AsyncMock(side_effect=[{'armies':[self.army]},
            {'options':[{'identity':10,'enabled':True}],'roster_sha256':'a'*64},
            {'cities':[{'id':0,'identity':30}]},{},{}])
        self.controller.await_interactive_map=AsyncMock();self.client.request.return_value={'ok':False,'invoked':True}
        with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()),self.assertRaisesRegex(RuntimeError,'reconciliation'):
            await self.controller.execute({},self.action)
        self.client.request.assert_awaited_once()

    async def test_merge_revalidates_commanders_and_native_capacity(self):
        action={'kind':'join','identity':1,'target_identity':2,'army_identity':20,'target_army_identity':21}
        self.controller.rpc=AsyncMock(return_value={'characters':[{'identity':1,'army_identity':20}]})
        result=await self.controller.execute({},action)
        self.assertFalse(result['invoked']);self.client.request.assert_not_awaited()


if __name__=='__main__':unittest.main()
