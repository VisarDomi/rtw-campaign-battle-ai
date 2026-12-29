import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from eb_ai.campaign.controller import CampaignController


class BattleReturnTests(unittest.IsolatedAsyncioTestCase):
    async def test_won_assault_loot_panel_under_unnamed_roots_is_accepted(self):
        client=SimpleNamespace(record={},request=AsyncMock())
        controller=CampaignController(client,Path(tempfile.mkdtemp())/'controller',turn_seconds=60)
        requests=[]
        async def request(context,action,require_ok=True,timeout=None,**kw):
            requests.append(action)
            if action=='encounter':
                return {'ok':True,'choices':['loot_settlement_occupy_button'],'map_ready':False,'capture_pending':12}
            if action=='ui_state':
                return {'ok':True,'roots':[{'name':'','kind':47,'vtable':44346944}]}
            return {'ok':False}
        client.request=request
        pressed=[]
        async def press(action,**fields):
            pressed.append(action);return {'invoked':True}
        result=await controller.return_from_battle({},press)
        self.assertEqual(pressed,['post_battle_return'])
        self.assertEqual(result['choices'],['loot_settlement_occupy_button'])
        self.assertEqual(result['capture_pending'],12)

    async def test_campaign_map_ready_returns(self):
        client=SimpleNamespace(record={},request=AsyncMock())
        controller=CampaignController(client,Path(tempfile.mkdtemp())/'controller',turn_seconds=60)
        async def request(context,action,require_ok=True,timeout=None,**kw):
            if action=='encounter':return {'ok':True,'choices':[],'map_ready':True}
            return {'ok':False}
        client.request=request
        async def press(action,**fields):return {'invoked':True}
        result=await controller.return_from_battle({},press)
        self.assertTrue(result['campaign_or_encounter_after_s']>=0)
        self.assertEqual(result['choices'],[])

    async def test_end_turn_battle_return_accepts_turn_advance_to_next_faction(self):
        # Exact v26 Round 56 f0-t55-8 case: post_battle_return returned to the campaign map and
        # immediately advanced from faction 0 to faction 9, so encounter/ui_state for faction 0
        # replied ok=False reason="managed NPC turn required" faction_before=9.
        client=SimpleNamespace(record={},context={'faction':0,'turn':55,'serial':141},request=AsyncMock())
        controller=CampaignController(client,Path(tempfile.mkdtemp())/'controller',turn_seconds=60)
        async def request(context,action,require_ok=True,timeout=None,**kw):
            return {'ok':False,'invoked':False,'reason':'managed NPC turn required','faction_before':9,'turn_before':55,'serial':142}
        client.request=request
        async def press(action,**fields):return {'invoked':True}
        result=await controller.return_from_battle({'faction':0,'turn':55,'serial':141},press,allow_turn_advance=True)
        self.assertIn('turn_advanced_after_s',result)
        self.assertEqual(result['faction_after'],9)


if __name__=='__main__':unittest.main()
