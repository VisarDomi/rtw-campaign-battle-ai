from pathlib import Path
import unittest
from unittest.mock import patch

from eb_ai.battle.briefing import system_prompt


class SiegeBriefingTests(unittest.TestCase):
    def test_shipped_rules_do_not_delegate_directly_owned_crews(self):
        root = Path(__file__).resolve().parents[1]
        prompt = system_prompt((root / 'docs' / 'rules.md').read_text(), 'Four actual gates',
                               (root / 'docs' / 'strategy.md').read_text())
        self.assertNotIn("are commanded by the game's own AI", prompt)
        self.assertNotIn('the units carrying it are not under your command', prompt)
        self.assertNotIn("the game's AI also fires", prompt)
        self.assertNotIn('put those units into your attacking groups once they are yours', prompt)
        self.assertIn('You directly command your siege equipment crews', prompt)
        self.assertIn('including all four sides', prompt)
        self.assertIn('is not proof of a breach or wall traversal', prompt)
        self.assertIn('COMMANDED BY THE GAME\'S AI', prompt)
        self.assertIn('Four actual gates', prompt)
        self.assertIn('Only rams, artillery and sapping damage gates and walls', prompt)

    def test_minimal_briefing_also_has_correct_crew_authority(self):
        prompt = system_prompt('')
        self.assertIn('You directly command your siege equipment crews', prompt)
        self.assertNotIn("are commanded by the game's own AI", prompt)

    def test_edit_answer_prompts_remove_lookahead_prose(self):
        required = system_prompt('')
        optional = system_prompt('', edit_answers=True)
        self.assertIn('Look-ahead (required in every group)', required)
        self.assertIn('do not write lookahead prose', optional)
        self.assertNotIn('Look-ahead (required in every group)', optional)
        self.assertIn('reflexes list', optional)

    def test_unrecognized_reference_policy_requires_review(self):
        with patch('eb_ai.battle.briefing.reference_system_prompt', return_value='Changed upstream policy'):
            with self.assertRaisesRegex(ValueError, 'ownership instructions changed'):
                system_prompt('')
