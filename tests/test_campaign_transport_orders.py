from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eb_ai.campaign.general import CampaignPlan
from eb_ai.campaign.controller import compile_plan_orders, drop_stale_transport_orders


class StaleTransportOrderTests(unittest.TestCase):
    def test_fleet_moved_before_embark_in_same_plan_is_dropped_with_feedback(self):
        plan = CampaignPlan(
            intent='board', note='', actions=['embark-a'], order_sequence=[
                {'kind': 'character_march', 'character_id': 6, 'target_x': 146, 'target_y': 91},
                {'kind': 'action', 'action_id': 'embark-a'},
            ])
        actions = {
            'march-character-6': {'kind': 'move', 'identity': '9006', 'name': 'Admiral Nikandros',
                                  'from_x': 143, 'from_y': 95, 'movement': 80},
            'embark-a': {'kind': 'embark', 'identity': '9001', 'army': 1, 'fleet_character_id': 6,
                         'army_identity': 1, 'fleet_identity': 2, 'fleet_army_identity': 2, 'roster_sha256': 'x'},
        }
        orders = compile_plan_orders(plan, actions, set())
        kept, skipped = drop_stale_transport_orders(orders)
        self.assertEqual([action['kind'] for _, action in kept], ['move'])
        self.assertEqual([(action['kind'], action['fleet_character_id']) for _, action in skipped], [('embark', 6)])

    def test_transport_after_a_different_character_marshals_is_kept(self):
        plan = CampaignPlan(
            intent='board', note='', actions=['embark-a'], order_sequence=[
                {'kind': 'character_march', 'character_id': 0, 'target_x': 147, 'target_y': 93},
                {'kind': 'action', 'action_id': 'embark-a'},
            ])
        actions = {
            'march-character-0': {'kind': 'move', 'identity': '9000', 'name': 'Alkon Koios',
                                  'from_x': 148, 'from_y': 94, 'movement': 128},
            'embark-a': {'kind': 'embark', 'identity': '9001', 'army': 1, 'fleet_character_id': 6,
                         'army_identity': 1, 'fleet_identity': 2, 'fleet_army_identity': 2, 'roster_sha256': 'x'},
        }
        orders = compile_plan_orders(plan, actions, set())
        kept, skipped = drop_stale_transport_orders(orders)
        self.assertEqual(len(kept), 2)
        self.assertEqual(skipped, [])


if __name__ == '__main__':
    unittest.main()
