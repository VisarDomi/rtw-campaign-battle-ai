import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest

from eb_ai.runtime import session
from eb_ai.campaign.validation import end_human_turn


class NativeControlBudgetTests(unittest.TestCase):
    def start(self,**kwargs):
        return session.start(Path('/x.exe'),Path('/x.dll'),seconds=7200,control=False,port=7778,mode='sp',campaign_observe=True,autoresolve_all=True,**kwargs)

    def test_budgets_are_bound_to_the_campaign_mode(self):
        for kwargs in ({'campaign_factions':'all-npc','test_human_turns':101},{'campaign_factions':'all','test_human_turns':101},{'campaign_factions':'native','test_human_turns':101},
                       {'campaign_factions':'other','test_human_turns':1},{'campaign_factions':None,'test_human_turns':1}):
            with self.assertRaises(ValueError):self.start(**kwargs)

    def test_human_end_budget_reaches_one_hundred_in_every_private_mode(self):
        class Passed(Exception):pass
        directory=tempfile.TemporaryDirectory();self.addCleanup(directory.cleanup)
        async def check(mode,limit):
            client=SimpleNamespace(record={'scope':'development','campaign_factions':mode,'test_human_turns':limit},failure=Passed(),campaign_state=None)
            return await end_human_turn(client,human=0,turn=0,expected_count=1,limit=limit,receipt_path=Path(directory.name)/'receipt.json')
        with self.assertRaises(Passed):asyncio.run(check('native',100))
        with self.assertRaises(Passed):asyncio.run(check('all',100))
        for mode,limit in (('native',101),('all-npc',101),('all',101)):
            with self.assertRaisesRegex(RuntimeError,'budget'):asyncio.run(check(mode,limit))

if __name__=='__main__':
    unittest.main()


class SpeedUpPreferenceTests(unittest.TestCase):
    def test_only_the_speed_up_line_changes(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'preferences.txt';path.write_text('CAMPAIGN_MAP_CAMERA:SKIP_AI_FACTIONS\nCAMPAIGN_MAP_SPEED_UP:FALSE\nCAMPAIGN_MAP_GAME_SPEED:99\n')
            session.private_speed_up(path,True)
            self.assertEqual(path.read_text(),'CAMPAIGN_MAP_CAMERA:SKIP_AI_FACTIONS\nCAMPAIGN_MAP_SPEED_UP:TRUE\nCAMPAIGN_MAP_GAME_SPEED:99\n')
            session.private_speed_up(path,False);self.assertIn('CAMPAIGN_MAP_SPEED_UP:FALSE\n',path.read_text())
            path.write_text('OTHER:1\n')
            with self.assertRaisesRegex(RuntimeError,'one CAMPAIGN_MAP_SPEED_UP'):session.private_speed_up(path,True)
