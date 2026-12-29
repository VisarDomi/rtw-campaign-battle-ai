import unittest

from eb_ai.campaign.controller import unit_reference


class UnitCostReferenceTests(unittest.TestCase):
    def test_classic_six_field_cost_is_structured_without_changing_raw_reference(self):
        raw='1, 2745, 686, 60, 80, 2745'
        reference=unit_reference({'stat_cost':raw,'category':'cavalry'})
        self.assertEqual(reference['stat_cost'],raw)
        self.assertEqual(reference['base_costs'],{'recruit_turns':1,'recruitment':2745,'upkeep':686,
            'weapon_upgrade':60,'armour_upgrade':80,'custom_battle':2745})

    def test_missing_or_nonclassic_cost_is_not_guessed(self):
        for value in (None,'','1, 20','1,2,3,4,5,6,7','1,2,-3,4,5,6'):
            with self.subTest(value=value):self.assertIsNone(unit_reference({'stat_cost':value})['base_costs'])
