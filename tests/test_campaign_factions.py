import unittest

from eb_ai.campaign.factions import require_fresh_faction


class FreshFactionBindingTests(unittest.TestCase):
    def state(self, **changes):
        faction = {'id':1, 'name':'romans_brutii', 'player_controlled':True}
        value = {'turn':0, 'current_faction':1, 'factions':[faction]}
        value.update(changes)
        return value

    def test_non_arche_native_identity_is_accepted(self):
        value = self.state()
        self.assertIs(require_fresh_faction(value, 1), value['factions'][0])

    def test_wrong_selected_player_is_not_coverage(self):
        with self.assertRaises(RuntimeError):
            require_fresh_faction(self.state(current_faction=0), 1)

    def test_wrong_code_or_native_controller_is_not_coverage(self):
        for faction in ({'id':1,'name':'romans_julii','player_controlled':True},
                        {'id':1,'name':'romans_brutii','player_controlled':False}):
            with self.subTest(faction=faction), self.assertRaises(RuntimeError):
                require_fresh_faction(self.state(factions=[faction]), 1)

    def test_later_save_cannot_be_a_fresh_standard_start(self):
        with self.assertRaises(RuntimeError):
            require_fresh_faction(self.state(turn=1), 1)
