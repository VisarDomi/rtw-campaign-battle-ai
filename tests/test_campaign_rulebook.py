import unittest

from eb_ai.campaign import rulebook as R
from eb_ai.campaign.buildings import extract


EDB=b'''building government
{
 levels gov_feeder gov4 gov1
 {
  gov_feeder requires factions { all, }
  {
   capability
   {
    law_bonus bonus 1
   }
   construction 1
   cost 200
   settlement_min town
   upgrades
   {
    gov4
    gov1
   }
  }
  gov4 requires factions { romans_julii, gauls, } and building_present hinterland_precursor and not hidden_resource not_here
  {
   capability
   {
    trade_base_income_bonus bonus 2 requires factions { romans_julii, }
    population_loyalty_bonus bonus -1 requires factions { romans_julii, }
    law_bonus bonus -1 requires factions { gauls, }
   }
   construction 1
   cost 300
   settlement_min town
   upgrades
   {
   }
  }
  gov1 requires factions { romans_julii, } and building_present_min_level hinterland_precursor homeland and not hidden_resource not_here
  {
   capability
   {
    recruits_exp_bonus 1 requires factions { romans_julii, }
   }
   construction 10
   cost 2400
   settlement_min town
   upgrades
   {
   }
  }
 }
}
building equestrian
{
 levels stables regionalgames hippodrome
 {
  stables requires factions { seleucid, romans_julii, }
  {
   capability
   {
    happiness_bonus bonus 1
   }
   construction 3
   cost 1200
   settlement_min town
   upgrades
   {
    regionalgames
    hippodrome
   }
  }
  regionalgames requires factions { romans_julii, } and building_present_min_level government gov1 and building_present_min_level amphitheatres game_field and not hidden_resource not_here
  {
   capability
   {
    stage_games 1 requires factions { romans_julii, }
    recruits_morale_bonus bonus 1
   }
   construction 4
   cost 4800
   settlement_min large_city
   upgrades
   {
   }
  }
  hippodrome requires factions { seleucid, } and building_present_min_level government gov1
  {
   capability
   {
    stage_games 2 requires factions { seleucid, }
   }
   construction 4
   cost 4800
   settlement_min huge_city
   upgrades
   {
   }
  }
 }
}
building Barracks_J
{
 levels muster_field_J
 {
  muster_field_J requires factions { romans_julii, numidia, } and building_present government
  {
   capability
   {
    recruit "hellenistic infantry pantodapoi" 0 requires factions { romans_julii, numidia, } and hidden_resource y1
    recruit "hellenistic infantry pantodapoi" 0 requires factions { romans_julii, } and hidden_resource y2
    recruit "egyptian only unit" 0 requires factions { numidia, }
   }
   construction 2
   cost 900
   settlement_min town
   upgrades
   {
   }
  }
 }
}'''
NAMES={'gov4_romans_julii':'Allied Territory','regionalgames':'Should not be visible','regionalgames_egyptian':'Regional Games','stables_egyptian':'City Festival'}
ROSTER={'hellenistic infantry pantodapoi':{'name':'Pantodapoi','category':'infantry','class':'spearmen','men':60,'cost':896,'upkeep':224,'phalanx':False,'general':False}}


class RulebookTests(unittest.TestCase):
    def brief(self,code='romans_julii',culture='egyptian'):
        saved=R.SAVED_SETUPS;R.SAVED_SETUPS={}
        try:return R.brief(code,'Arche Seleukeia',culture,extract(EDB)['buildings'],NAMES,R.recruits(R.recruit_index(EDB),code),ROSTER)
        finally:R.SAVED_SETUPS=saved

    def test_faction_and_culture_conditions(self):
        self.assertIsNone(R.faction_test('law_bonus bonus 1','gauls','barbarian'))
        self.assertTrue(R.faction_test('x requires factions { barbarian, }','gauls','barbarian'))
        self.assertFalse(R.faction_test('x requires factions { seleucid, }','gauls','barbarian'))
        self.assertTrue(R.faction_test('x requires factions { all, }','gauls','barbarian'))

    def test_requirement_gates(self):
        gate=R.requirement('requires factions { romans_julii, } and building_present_min_level government gov3 and building_present_min_level market market and not hidden_resource not_here')
        self.assertEqual((gate['government'],gate['buildings'],gate['regional']),('gov3',['market market'],False))
        self.assertTrue(R.requirement('requires factions { all, } and hidden_resource y1')['regional'])

    def test_brief_shows_own_government_games_and_units_only(self):
        text=self.brief()
        self.assertIn('government 1 Allied Territory: any region, cost 300',text)
        self.assertIn('government 2 gov1: homeland region, cost 2400',text)
        self.assertIn('equestrian 1 Regional Games: games +1 (tier 4, government gov1 or higher, needs amphitheatres game_field, cost 4800)',text)
        self.assertNotIn('hippodrome',text);self.assertNotIn('egyptian only unit',text)
        self.assertIn('Pantodapoi (240 men, cost 896, upkeep 224)',text)
        self.assertIn(' - cheap (early game: one full army on every front; the generals are the heavy cavalry): 10 Pantodapoi, plus 2 family generals; recruit about 8960, upkeep about 2640 a turn',text)

    def test_capabilities_without_engine_effect_are_never_advertised(self):
        text=self.brief()
        for word in ('loyalty','morale'):self.assertNotIn(word,text)
        self.assertIn('trade +2',text)

    def test_other_factions_do_not_inherit_conditional_effects(self):
        text=R.brief('gauls','Aedui','barbarian',extract(EDB)['buildings'],NAMES,{},ROSTER)
        self.assertIn('law -1',text);self.assertNotIn('trade +2',text);self.assertNotIn('Regional Games',text)

    def test_anchor_must_match_the_installed_values_inside_one_definition(self):
        traits='Trait FriendlyTerritory\n Level A\n Effect MovementPoints 4\n'
        good=[('traits',r'Trait FriendlyTerritory\b.*?Effect MovementPoints\s+(-?\d+)',('4',))]
        saved=R.ANCHORS
        try:
            R.ANCHORS=good;self.assertEqual(R.verify_anchors(traits,'')[0]['values'],['4'])
            R.ANCHORS=[(good[0][0],good[0][1],('5',))]
            with self.assertRaisesRegex(ValueError,'differs'):R.verify_anchors(traits,'')
            R.ANCHORS=good
            with self.assertRaisesRegex(ValueError,'spans several'):R.verify_anchors('Trait FriendlyTerritory\n Level A\nTrait Other\n Effect MovementPoints 4\n','')
            with self.assertRaisesRegex(ValueError,'missing'):R.verify_anchors('Trait Other\n','')
        finally:R.ANCHORS=saved

    def test_saved_player_army_replaces_the_computed_setup_and_must_exist(self):
        row=[{'chain':'Barracks_J','index':0,'name':'muster_field_J'}];offered={('Barracks_J','muster_field_J'):['hellenistic infantry pantodapoi']}
        saved=R.SAVED_SETUPS
        try:
            R.SAVED_SETUPS={'romans_julii':{'expensive':(('hellenistic infantry pantodapoi',3),)}}
            lines=R.setups('romans_julii','egyptian',row,offered,ROSTER)
            self.assertIn(" - expensive (the player's saved army; late game, main armies only): 3 Pantodapoi, plus 2 family generals; recruit about 2688, upkeep about 1072 a turn",lines)
            R.SAVED_SETUPS={'romans_julii':{'expensive':(('missing unit',1),)}}
            with self.assertRaisesRegex(ValueError,'not in the installed roster'):R.setups('romans_julii','egyptian',row,offered,ROSTER)
        finally:R.SAVED_SETUPS=saved

    def test_shared_rules_name_the_dead_capabilities_and_text_for_joins_both_parts(self):
        for name in ('population_loyalty_bonus','recruits_morale_bonus'):self.assertIn(name,R.SHARED)
        packet={'shared':'S','factions':{'0':'F'}}
        self.assertEqual(R.text_for(packet,0),'S\n\nF')
        with self.assertRaises(ValueError):R.text_for(packet,3)


if __name__=='__main__':
    unittest.main()
