import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from eb_ai.campaign.buildings import extract,relevant
from eb_ai.campaign.controller import CampaignController


class BuildingReferenceTests(unittest.TestCase):
    data=b'''building market
{
 levels small large
 {
  small requires factions { romans_julii, }
  {
   capability
   {
    trade_base_income_bonus bonus 10 requires factions { romans_julii, }
    recruit "unit" 1 requires factions { romans_julii, }
   }
   construction 2
   cost 100
   settlement_min town
  }
  large requires building_present government
  {
   capability
   {
    trade_base_income_bonus bonus 20
   }
   faction_capability
   {
    law_bonus bonus 1
   }
   construction 3
   cost 200
  }
 }
}'''

    def test_ordered_levels_keep_conditions_and_effects_without_duplicate_recruit_catalog(self):
        packet=extract(self.data);levels=packet['buildings']['market']
        self.assertEqual([x['name'] for x in levels],['small','large'])
        self.assertEqual(levels[0]['cost'],100)
        self.assertEqual(levels[0]['capability'],['trade_base_income_bonus bonus 10 requires factions { romans_julii, }'])
        self.assertEqual(levels[1]['faction_capability'],['law_bonus bonus 1'])

    def test_branching_levels_read_their_own_definition_not_a_sibling(self):
        data=b'''building government
{
 levels feeder gov4 gov1
 {
  feeder requires factions { all, }
  {
   capability
   {
    law_bonus bonus 1
   }
   cost 200
   upgrades
   {
    gov4
    gov1
   }
  }
  gov4 requires building_present hinterland_precursor
  {
   capability
   {
    law_bonus bonus -1
   }
   cost 300
   upgrades
   {
   }
  }
  gov1 requires building_present_min_level hinterland_precursor homeland
  {
   capability
   {
    happiness_bonus bonus 2
   }
   cost 2400
   upgrades
   {
   }
  }
 }
}'''
        levels=extract(data)['buildings']['government']
        self.assertEqual([(x['name'],x['cost'],x['capability']) for x in levels],
            [('feeder',200,['law_bonus bonus 1']),('gov4',300,['law_bonus bonus -1']),('gov1',2400,['happiness_bonus bonus 2'])])
        self.assertEqual(levels[0]['upgrades'],['gov4','gov1'])
        self.assertEqual(levels[2]['requirements'],'requires building_present_min_level hinterland_precursor homeland')

    def test_only_current_or_offered_levels_enter_the_model_reference(self):
        packet=extract(self.data)
        result=relevant(packet,[{'buildings':[{'type':'market','level':0}],
            'build_catalog':[{'type':'market','level':1},{'type':'unknown','level':0}]}])
        self.assertEqual([x['level'] for x in result['levels']],[0,1])
        with self.assertRaises(ValueError):extract(self.data[:-2])

    def test_repeated_city_levels_are_deduplicated_and_unknown_levels_stay_unknown(self):
        packet=extract(self.data)
        result=relevant(packet,[{'buildings':[{'type':'market','level':0},{'type':'market','level':0},
            {'type':'market','level':2},{'type':'market','level':-1},{'type':'market','level':True}]}])
        self.assertEqual(len(result['levels']),1)

    def test_comment_braces_do_not_change_level_boundaries(self):
        data=self.data.replace(b'cost 100',b'cost 100 ; } comment {\n')
        self.assertEqual(extract(data)['buildings'],extract(self.data)['buildings'])

    def test_frozen_reference_is_checked_before_model_use(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);(root/'data').mkdir()
            path=root/'data/campaign-buildings.json';path.write_text(json.dumps(extract(self.data)))
            client=SimpleNamespace(record={'model_data':str(root),'campaign_buildings_sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
            controller=CampaignController(client,root/'controller',turn_seconds=60)
            self.assertEqual(controller.building_reference['buildings']['market'][1]['cost'],200)
            path.write_text(path.read_text()+' ')
            with self.assertRaisesRegex(RuntimeError,'Frozen campaign building reference changed'):
                CampaignController(client,root/'other',turn_seconds=60)
