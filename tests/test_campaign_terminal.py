import asyncio
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import AsyncMock
from eb_ai.campaign.terminal import CampaignTerminal,human_outcome,raise_if_terminal,terminal_observation
from eb_ai.campaign.controller import CampaignController
from eb_ai.campaign.client import CampaignClient


class TerminalTests(unittest.IsolatedAsyncioTestCase):
    terminal={'phase':'observed','root_identity':100,'result_identity':200,'screen_victory':False,
        'winner_faction':5,'viewer_faction':0,'original_human':0,'turn':38}

    def test_missing_or_unknown_result_is_not_defeat(self):
        self.assertIsNone(terminal_observation({}))
        for value in ({'phase':'unqualified'},{**self.terminal,'screen_victory':0},{**self.terminal,'original_human':-1}):
            with self.subTest(value=value),self.assertRaises(RuntimeError):terminal_observation({'campaign_terminal':value})

    def test_temporary_npc_screen_is_not_original_player_defeat(self):
        self.assertEqual(human_outcome(self.terminal,0),'defeat')
        self.assertEqual(human_outcome({**self.terminal,'screen_victory':True,'winner_faction':0},0),'victory')
        self.assertEqual(human_outcome({**self.terminal,'viewer_faction':9},0),'unclassified-temporary-faction-screen')
        with self.assertRaises(RuntimeError):human_outcome(self.terminal,1)

    def test_declared_global_winner_is_bound_to_original_human_during_npc_control(self):
        value={**self.terminal,'cause':'declared-faction-victory','viewer_faction':9,
            'current_faction':9,'winner_faction':9,'screen_victory':True}
        self.assertEqual(human_outcome(value,0),'defeat')
        self.assertEqual(human_outcome({**value,'winner_faction':0,'screen_victory':False},0),'victory')
        with self.assertRaises(RuntimeError):human_outcome({**value,'winner_faction':-1},0)

    async def test_pending_turn_terminal_stops_before_any_further_native_order(self):
        client=SimpleNamespace(record={},failure=None,context={'serial':1},
            request=AsyncMock(return_value={'ok':True,'campaign_terminal':self.terminal}))
        with tempfile.TemporaryDirectory() as name:
            controller=CampaignController(client,Path(name),turn_seconds=60)
            with self.assertRaises(CampaignTerminal):await controller.complete_pending_turn({'serial':1})
        self.assertEqual(client.request.await_count,1)
        self.assertEqual(client.request.call_args.args[1],'encounter')

    async def test_background_dialogue_failure_keeps_terminal_evidence_and_wakes_waiters(self):
        with tempfile.TemporaryDirectory() as name:
            client=CampaignClient({},Path(name));future=asyncio.get_running_loop().create_future();client.pending['one']=future
            client.fail(CampaignTerminal(self.terminal))
            self.assertIsInstance(client.failure,CampaignTerminal)
            with self.assertRaises(CampaignTerminal) as caught:await future
            self.assertEqual(caught.exception.observation,self.terminal)
            self.assertTrue(client.failed.is_set())
            await client.close()
