import struct
import unittest
from eb_ai.campaign.leaders import snapshot


class LeaderAuditTests(unittest.TestCase):
    def setUp(self):
        self.data={}
        self.put=lambda address,data:self.data.update({address+i:v for i,v in enumerate(data)})
        self.word=lambda address,value:self.put(address,struct.pack('<I',value))
        self.word(0x27381f0,0x10000);self.word(0x10000,0x20000)
        self.word(0x201bc,0x30000);self.word(0x2022c,0x30000);self.word(0x2024c,5)
        self.word(0x300a0,0);self.word(0x300ac,0x40000)
        self.word(0x300e0,0x50000);self.word(0x300e8,1);self.word(0x50000,0x40000)
        self.word(0x4018c,0x30000);self.word(0x401e0,9)
        self.word(0x40024,0x60000);self.put(0x60000,b'Antiochos\0')
    def read(self,address,count):return bytes(self.data.get(address+i,0) for i in range(count))
    def audit(self):return snapshot(self.read,known_traits={'ConqueredRome'})

    def test_no_leader_is_unknown_and_validated_empty_chain_is_observed_empty(self):
        observed=self.audit()['leaders'][0]
        self.assertEqual((observed['phase'],observed['traits']),('observed',{}))
        self.word(0x300ac,0);unknown=self.audit()['leaders'][0]
        self.assertEqual(unknown['phase'],'no-leader');self.assertIsNone(unknown['traits'])

    def add_trait(self):
        self.word(0x40108,0x70000);self.word(0x4010c,0x70000);self.word(0x70000,0x71000)
        self.word(0x71000,0x72000);self.word(0x71004,0x73000);self.word(0x71008,10)
        self.word(0x72004,0x74000);self.put(0x74000,b'ConqueredRome\0');self.word(0x73000,1)

    def test_pinned_trait_names_and_levels_are_read_without_mutation(self):
        self.add_trait();before=dict(self.data)
        trait=self.audit()['leaders'][0]['traits']['ConqueredRome']
        self.assertEqual(trait,{'level':1,'points':10});self.assertEqual(self.data,before)

    def test_foreign_leader_cannot_be_attributed_to_this_faction(self):
        self.word(0x4018c,0x99999)
        with self.assertRaisesRegex(RuntimeError,'ownership'):self.audit()

    def test_cyclic_chain_is_not_silently_treated_as_a_complete_trait_list(self):
        self.add_trait();self.word(0x70008,0x70000)
        with self.assertRaisesRegex(RuntimeError,'Cyclic'):self.audit()


if __name__=='__main__':unittest.main()
