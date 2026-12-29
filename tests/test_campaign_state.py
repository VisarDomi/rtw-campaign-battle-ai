import struct
import unittest
from eb_ai.campaign.state import snapshot,UnstableCampaignState


class CampaignBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.data={}
        def put(address,data):self.data.update({address+i:v for i,v in enumerate(data)})
        self.put=put
        self.word=lambda address,value:put(address,struct.pack('<I',value))
        self.word(0x27381f0,0x10000);self.word(0x10000,0x20000)
        self.word(0x20210,2);self.word(0x2022c,0x30000);self.word(0x2024c,10)
        for identifier,name in enumerate(['romans_julii','romans_brutii']):
            faction=0x30000+identifier*0x1000;descriptor=0x40000+identifier*0x100;string=0x50000+identifier*0x100
            self.word(0x201bc+identifier*4,faction);self.word(faction+0xa0,identifier)
            self.word(faction+0xb4,descriptor);self.word(faction+0xb8,int(identifier==0))
            self.word(descriptor+4,string);put(string,name.encode()+b'\0')
    def read(self,address,count):return bytes(self.data.get(address+i,0) for i in range(count))

    def test_stable_roster_and_turn_are_read_without_mutation(self):
        before=dict(self.data);value=snapshot(self.read)
        self.assertEqual(value['current_faction'],0);self.assertEqual(value['turn'],10)
        self.assertEqual([f['name'] for f in value['factions']],['romans_julii','romans_brutii'])
        self.assertEqual(self.data,before)

    def test_unloaded_campaign_is_not_a_valid_turn(self):
        self.word(0x2022c,0);self.assertIsNone(snapshot(self.read))

    def test_faction_funds_preserve_signed_debt(self):
        self.word(0x30508,0xffffff85)
        self.assertEqual(snapshot(self.read)['factions'][0]['money'],-123)

    def test_turn_change_cannot_be_presented_as_a_coherent_snapshot(self):
        reads=0
        def changing(address,count):
            nonlocal reads
            if address==0x2024c:
                reads+=1
                if reads>1:return struct.pack('<I',11)
            return self.read(address,count)
        with self.assertRaises(UnstableCampaignState):snapshot(changing)

    def add_army(self,pointer,unit,men):
        self.word(pointer+0x54,0x30000);self.word(pointer+0x64,1);self.word(pointer+0x5c,pointer+0x100)
        self.word(pointer+0x100,unit);self.word(unit+0x280,men);self.word(unit+0x50,unit+0x500)
        self.word(unit+0x500,unit+0x600);self.put(unit+0x600,b'example infantry\0')

    def with_city(self,garrison):
        self.word(0x300f8,0x60000);self.word(0x30100,1);self.word(0x60000,0x70000)
        self.add_army(0x70000,0x90000,120)
        self.word(0x30110,0x60010);self.word(0x30118,1);self.word(0x60010,0xc0000)
        self.word(0xc0000+0x194,0x30000);self.word(0xc0000+0x40,garrison)
        self.word(0xc0000+0x188,0xd0000);self.put(0xd0000,b'Example_city\0')

    def test_city_garrison_is_included_in_the_total_army_census(self):
        self.with_city(0xe0000);self.add_army(0xe0000,0xf0000,60)
        f=snapshot(self.read,details=True)['factions'][0]
        self.assertEqual((f['units'],f['campaign_soldiers'],f['armies_including_garrisons']),(2,180,2))
        self.assertEqual((f['listed_army_units'],f['listed_army_campaign_soldiers']),(1,120))
        self.assertEqual(f['cities'][0]['garrison_soldiers'],60)

    def test_garrison_already_in_field_vector_is_not_counted_twice(self):
        self.with_city(0x70000);f=snapshot(self.read,details=True)['factions'][0]
        self.assertEqual((f['units'],f['campaign_soldiers'],f['armies_including_garrisons']),(1,120,1))
        self.assertEqual(f['cities'][0]['garrison_units'],1)
