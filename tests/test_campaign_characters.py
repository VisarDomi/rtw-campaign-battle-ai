import unittest

from eb_ai.campaign.advisor import findings
from eb_ai.campaign.characters import character_rows,quality,remember_start

ROLES=('spy','assassin','diplomat','admiral','general_or_captain','named_general')


def general(identity,movement,traits,units=8):
    return {'id':identity,'identity':1000+identity,'name':'G'+str(identity),'kind':5,'x':1,'y':1,'movement':movement,
        'leading_units':units,'named_record_identity':5,'army_identity':7,'move_candidates':[],'faction_leader':identity==0,'traits':traits}


class CharacterQualityTests(unittest.TestCase):
    def test_rating_age_heir_and_condition(self):
        value=quality({'IntellectRating':[3,9],'CharismaRating':[3,9],'EnergyRating':[3,9],'Factionheir':[1,1],'TurnsAlive':[2,40],'Tired':[3,9],'WinterEffects':[2,1]})
        self.assertEqual(value['rating'],{'sharp':'superior','charismatic':'superior','vigorous':'superior'})
        self.assertTrue(value['scv']);self.assertTrue(value['faction_heir']);self.assertEqual(value['age_estimate'],26)
        self.assertEqual(value['condition'],['exhausted'])

    def test_rows_drop_raw_traits_and_add_movement_share(self):
        store={};first=[general(0,20.0,{'EnergyRating':[1,1]})]
        start=remember_start(store,(4,10),first)
        later=[general(0,5.0,{'EnergyRating':[1,1]})]
        row=character_rows(later,remember_start(store,(4,10),later),ROLES)[0]
        self.assertNotIn('traits',row);self.assertNotIn('identity',row)
        self.assertEqual(row['movement_percent_left'],25);self.assertEqual(row['rating']['vigorous'],'inferior')
        self.assertTrue(row['faction_leader']);self.assertEqual(row['role'],'named_general')
        remember_start(store,(4,11),later);self.assertNotIn((4,10),store)
        self.assertEqual(start,{1000:20.0})

    def test_engine_heir_pointer_counts_without_the_trait(self):
        row=character_rows([{**general(3,10.0,{'EnergyRating':[3,1]}),'faction_heir':True}],{},ROLES)[0]
        self.assertTrue(row['faction_heir'])

    def test_agents_get_no_rating(self):
        value=quality({'SpyTraining':[1,1]})
        self.assertNotIn('rating',value);self.assertNotIn('scv',value);self.assertFalse(value['faction_heir'])

    def test_unknown_traits_leave_the_row_plain(self):
        row=character_rows([{**general(1,10.0,None)}],{},ROLES)[0]
        self.assertNotIn('rating',row);self.assertNotIn('movement_percent_left',row)

    def test_advisor_flags_worn_army_commanders(self):
        state={'cities':[],'characters':[{**r} for r in character_rows([general(2,4.0,{'Tired':[2,5]})],{},ROLES)]}
        state['characters'][0]['order_idle']=False
        lines=[l['finding'] for l in findings(state,[])]
        self.assertTrue(any('wearied' in l and 'Rest a turn' in l for l in lines))


if __name__=='__main__':unittest.main()


class HeirAdvisorTests(unittest.TestCase):
    def test_better_candidate_by_doctrine_is_recommended(self):
        from eb_ai.campaign.advisor import heir_findings
        heir={'id':1,'name':'Old','role':'named_general','faction_heir':True,'age_estimate':50,'rating':{'vigorous':'average','sharp':'superior','charismatic':'superior'}}
        young={'id':2,'name':'Young','role':'named_general','age_estimate':20,'rating':{'vigorous':'superior','sharp':'average','charismatic':'inferior'}}
        lines=heir_findings({'characters':[heir,young]},[{'id':'heir-2','character_id':2}])
        self.assertEqual(lines[0]['actions'],['heir-2']);self.assertIn('Young',lines[0]['finding'])
        weaker={**young,'rating':{'vigorous':'average','sharp':'average','charismatic':'inferior'}}
        self.assertEqual(heir_findings({'characters':[heir,weaker]},[{'id':'heir-2','character_id':2}]),[])
