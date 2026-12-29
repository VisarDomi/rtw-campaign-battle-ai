import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec=importlib.util.spec_from_file_location('next_episode',Path(__file__).resolve().parents[1]/'tools/next_campaign_episode.py')
episode=importlib.util.module_from_spec(spec);spec.loader.exec_module(episode)


def case(root,name,**receipt):
    directory=root/name;directory.mkdir()
    (directory/'campaign-turn-qualification.json').write_text(json.dumps(receipt))
    return directory


def checkpoint(turn):
    return {'checkpoint':{'path':'/c/round-'+str(turn)+'.sav','sha256':'h'+str(turn),'turn':turn}}


class NextEpisodeTests(unittest.TestCase):
    def test_passed_case_starts_a_new_memory_milestone_from_its_last_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            source=case(Path(directory),'a',phase='passed-scoped',cleanup_confirmed=True,rounds=[checkpoint(31),checkpoint(32)])
            plan=episode.derive(source,episode_name='ep004')
            self.assertEqual((plan['mode'],plan['rounds'],plan['start_turn'],plan['milestone']),('memory-from',10,32,'ep004'))
            self.assertEqual(plan['expected_start_audit'],str(source/'campaign-round-2-audit.json'))

    def test_failed_case_continues_exactly_its_remaining_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            source=case(Path(directory),'a',phase='failed',cleanup_confirmed=True,milestone='ep003',target_rounds=10,
                        prior_completed_rounds=2,rounds=[checkpoint(33),checkpoint(34),{'human_return':{}}],error='TimeoutError')
            plan=episode.derive(source,episode_name='unused')
            self.assertEqual((plan['mode'],plan['rounds'],plan['start_turn'],plan['milestone']),('prior-run',6,34,'ep003-r'))
            self.assertEqual(episode.seconds_for(6),(7200,6900));self.assertEqual(episode.seconds_for(3),(3600,3300))

    def test_deadline_shortens_the_episode_bound_or_refuses(self):
        self.assertEqual(episode.bounded_seconds(10,None,1800),(7200,6900))
        self.assertEqual(episode.bounded_seconds(10,10000,1800,now=10000-3150),(3120,3000))
        with self.assertRaisesRegex(RuntimeError,'Too little time'):episode.bounded_seconds(10,10000,1800,now=10000-1000)

    def test_terminal_unknown_cleanup_and_unsettled_cases_never_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            self.assertEqual(episode.derive(case(root,'t',phase='terminal-observed',cleanup_confirmed=True,human_outcome='defeat'),episode_name='x')['action'],'stop')
            with self.assertRaisesRegex(RuntimeError,'cleanup'):episode.derive(case(root,'u',phase='failed',cleanup_confirmed=False),episode_name='x')
            with self.assertRaisesRegex(RuntimeError,'not settled'):episode.derive(case(root,'r',phase='running',cleanup_confirmed=True),episode_name='x')
            with self.assertRaisesRegex(RuntimeError,'no checkpoint'):episode.derive(case(root,'f',phase='failed',cleanup_confirmed=True,rounds=[]),episode_name='x')
            with self.assertRaises(RuntimeError):episode.launch({'action':'stop','reason':'done'},deadline_unix=None,minimum_seconds=0)


if __name__=='__main__':
    unittest.main()
