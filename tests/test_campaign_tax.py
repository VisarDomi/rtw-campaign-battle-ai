import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,patch

from eb_ai.campaign.controller import CampaignController
from eb_ai.campaign.general import CampaignPlan,validate_actions


class TaxControlTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory();self.addCleanup(self.directory.cleanup)
        self.client=SimpleNamespace(record={},request=AsyncMock())
        self.controller=CampaignController(self.client,Path(self.directory.name)/'controller',turn_seconds=60)
        self.city={'id':2,'identity':981814428,'name':'City'}
        self.action={'kind':'tax','city_identity':self.city['identity'],'from_level':1,'level':2}
        self.controller.rpc=AsyncMock(return_value={'cities':[self.city]})
        self.controller.tax_catalog=AsyncMock(return_value={'city_identity':self.city['identity'],'current_level':1,
            'options':[{'level':2,'enabled':True}]})
        self.controller.close_tax_panel=AsyncMock()

    async def test_changed_tax_precondition_is_refused_before_mutation(self):
        self.controller.tax_catalog.return_value['current_level']=0
        reply=await self.controller.execute({},self.action)
        self.assertFalse(reply['invoked']);self.client.request.assert_not_awaited()
        self.controller.close_tax_panel.assert_awaited_once()

    async def test_disabled_choice_is_not_bypassed(self):
        self.controller.tax_catalog.return_value['options'][0]['enabled']=False
        reply=await self.controller.execute({},self.action)
        self.assertFalse(reply['invoked']);self.client.request.assert_not_awaited()

    async def test_uncertain_tax_mutation_blocks_without_replay(self):
        self.client.request.return_value={'ok':False,'invoked':True}
        with self.assertRaisesRegex(RuntimeError,'reconciliation'):
            await self.controller.execute({},self.action)
        self.client.request.assert_awaited_once();self.controller.close_tax_panel.assert_not_awaited()

    async def test_accepted_tax_order_uses_the_exact_identity_and_current_level(self):
        self.client.request.return_value={'ok':True,'invoked':True}
        result=await self.controller.execute({'faction':16},self.action)
        self.assertTrue(result['ok'])
        self.client.request.assert_awaited_once_with({'faction':16},'set_city_tax',city=2,
            identity=981814428,from_level=1,level=2,require_ok=False)
        self.controller.close_tax_panel.assert_awaited_once()

    async def test_deferred_panel_open_is_issued_once(self):
        controller=CampaignController(self.client,Path(self.directory.name)/'deferred',turn_seconds=60)
        self.client.request.side_effect=[{'ok':True},{'ok':True},{'roots':[]},
            {'roots':[{'name':'own_settlement_info_scroll'}]},{'current_level':1}]
        with patch('eb_ai.campaign.controller.asyncio.sleep',new=AsyncMock()):
            result=await controller.tax_catalog({},self.city)
        self.assertEqual(result['current_level'],1)
        self.assertEqual([c.args[1] for c in self.client.request.await_args_list],
            ['select_city','open_city_details','ui_state','ui_state','tax_options'])

    async def test_catalog_offers_only_enabled_changed_levels_without_cash_cost(self):
        self.client.tax_supported=True
        self.controller.rpc=AsyncMock(side_effect=[{'money':-100,'cities':[self.city]},
            {'armies':[]},{'characters':[]},{'targets':[],'observation':'fixture'}])
        self.controller.prepare_city=AsyncMock()
        self.controller.paid_catalog=AsyncMock(return_value={'options':[]})
        self.controller.tax_catalog.return_value['options']=[{'level':1,'name':'normal','enabled':True},
            {'level':2,'name':'high','enabled':True},{'level':3,'name':'very_high','enabled':False}]
        state,actions=await self.controller.catalog({'faction':16,'turn':1},[],'',set())
        offered=[key for key,a in actions.items() if a['kind']=='tax']
        self.assertEqual(len(offered),1);self.assertEqual(actions[offered[0]]['level'],2)
        validate_actions(CampaignPlan(intent='Recover revenue',note='',actions=offered+['end_turn']),state)


if __name__=='__main__':unittest.main()
