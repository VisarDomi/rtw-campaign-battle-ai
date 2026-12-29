import unittest

from eb_ai.campaign.recruitment import adds,build,recruit_lines,regions

BUILDINGS=b'''building Barracks_J
{
    levels camp barracks
    {
        camp requires factions { seleucid, }
        {
            capability
            {
                recruit "militia" 0 requires factions { romans_julii, }
                recruit "pikemen" 0 requires factions { romans_julii, } and hidden_resource EA and hidden_resource n1
                recruit "legion" 0 requires factions { romans_julii, } and hidden_resource EA and marian_reforms
            }
        }
        barracks requires factions { seleucid, }
        {
            capability
            {
                recruit "militia" 0 requires factions { romans_julii, }
                recruit "cataphracts" 0 requires factions { romans_julii, pontus, } and hidden_resource EA and hidden_resource y1 ; comment
            }
        }
    }
}
'''
REGIONS=b'''; comment
Mesopotamia
\tSeleukeia
\tromans_julii
\tBabylonian
\t177 58 167
\tcamels, river, EA, n1
\t5
\t3

Syria
\tAntiocheia
\tromans_julii
\tSyrian
\t1 2 3
\tEA, y1
\t5
\t3
'''


class RecruitmentTests(unittest.TestCase):
    def test_only_plain_hidden_resource_lines_are_kept(self):
        lines=list(recruit_lines(BUILDINGS))
        self.assertIn(('Barracks_J',0,'pikemen',frozenset({'romans_julii'}),frozenset({'EA','n1'})),lines)
        self.assertFalse(any(unit=='legion' for _,_,unit,_,_ in lines))

    def test_regions_and_unlocks_follow_hidden_resources(self):
        self.assertEqual(regions(REGIONS.decode())['Antiocheia'],frozenset({'EA','y1'}))
        table=build(BUILDINGS,REGIONS)
        self.assertEqual(adds(table,'romans_julii','Seleukeia','Barracks_J',0,{'militia'}),['pikemen'])
        self.assertEqual(adds(table,'romans_julii','Antiocheia','Barracks_J',1,{'militia'}),['cataphracts'])
        self.assertEqual(adds(table,'pontus','Seleukeia','Barracks_J',1,set()),[])
        self.assertEqual(adds(None,'romans_julii','Seleukeia','Barracks_J',0,set()),[])


if __name__=='__main__':unittest.main()
