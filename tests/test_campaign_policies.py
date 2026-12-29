import unittest
import struct
from eb_ai.campaign.policies import require_model_ownership,snapshot


class PolicyOwnershipTests(unittest.TestCase):
    def packet(self):
        return {'current_faction':0,'factions':[
            {'faction':0,'controller_type':3,'native_player_flag':1,'native_dead_state':0,'cities':[]},
            {'faction':6,'controller_type':3,'native_player_flag':0,'native_dead_state':0,
             'cities':[{'auto_recruit_raw':0,'auto_build_raw':0}]},
            {'faction':20,'controller_type':0,'native_player_flag':0,'native_dead_state':0,'cities':[]}]}

    def test_manual_controller_survives_with_original_human_as_only_native_player(self):
        require_model_ownership(self.packet(),0,{6})

    def test_native_ai_return_or_automatic_city_spending_is_rejected(self):
        for mutation in ('controller','recruit','build','player'):
            packet=self.packet();f=packet['factions'][1]
            if mutation=='controller':f['controller_type']=0
            elif mutation=='player':f['native_player_flag']=1
            else:f['cities'][0]['auto_'+mutation+'_raw']=1
            with self.subTest(mutation=mutation),self.assertRaises(RuntimeError):require_model_ownership(packet,0,{6})

    def test_dead_faction_is_not_required_to_keep_a_live_manual_controller(self):
        packet=self.packet();packet['factions'][1].update(native_dead_state=2,controller_type=None,cities=[])
        require_model_ownership(packet,0,{6})

    def test_eliminated_faction_can_be_audited_without_dereferencing_a_missing_controller(self):
        memory={0x27381f0:0x1000,0x1000:0x2000,0x2000+0x22c:0x3000,0x2000+0x24c:12,
            0x2000+0x1bc:0x3000,0x3000+0xa0:0,0x3000+0x17c:2,0x3000+0xbc:0,
            0x3000+0x118:0,0x3000+0xb8:1}
        for identifier in range(1,21):memory[0x2000+0x1bc+4*identifier]=0
        def read(address,size):
            self.assertNotEqual(address,0,'A missing dead controller is not readable native memory')
            self.assertEqual(size,4)
            return struct.pack('<I',memory[address])
        value=snapshot(read)
        self.assertEqual(value['factions'][0]['native_dead_state'],2)
        self.assertIsNone(value['factions'][0]['controller_type'])
        memory[0x3000+0x17c]=0
        with self.assertRaisesRegex(RuntimeError,'Live faction'):snapshot(read)


class PolicyObservationTests(unittest.TestCase):
    def packet(self,**city):
        return {'v':1,'turn':5,'current_faction':0,'factions':[{'faction':0,'controller_type':3,'native_player_flag':1,'native_dead_state':0,
            'cities':[{'name':'A','auto_recruit_raw':0,'auto_build_raw':0,**city}]},{'faction':4,'controller_type':3,'native_player_flag':0,'native_dead_state':0,
            'cities':[{'name':'B','auto_recruit_raw':0,'auto_build_raw':0,**city}]}]}

    def test_reload_parity_tolerates_added_fields_but_not_changed_ones(self):
        from eb_ai.campaign.policies import same_policy_observation
        old=self.packet();new=self.packet(manager_policy_raw=5,auto_tax_raw=0,tax_level_raw=1)
        self.assertTrue(same_policy_observation(old,new))
        self.assertTrue(same_policy_observation(new,new))
        changed=self.packet(manager_policy_raw=5,auto_tax_raw=0,tax_level_raw=1);changed['factions'][1]['cities'][0]['auto_build_raw']=1
        self.assertFalse(same_policy_observation(old,changed))
        self.assertTrue(same_policy_observation(new,self.packet(manager_policy_raw=2,auto_tax_raw=1,tax_level_raw=1)))
        self.assertFalse(same_policy_observation(new,self.packet(manager_policy_raw=5,auto_tax_raw=0,tax_level_raw=3)))

    def test_npc_tax_level_reset_by_loading_is_reported_not_gated(self):
        from eb_ai.campaign.policies import same_policy_observation,npc_tax_reset_on_load
        saved=self.packet(manager_policy_raw=5,auto_tax_raw=0,tax_level_raw=2)
        loaded=self.packet(manager_policy_raw=0,auto_tax_raw=1,tax_level_raw=0)
        self.assertFalse(same_policy_observation(saved,loaded,0))  # the human's own tax level is still gated
        loaded['factions'][0]['cities'][0].update(manager_policy_raw=5,auto_tax_raw=0,tax_level_raw=2)
        self.assertTrue(same_policy_observation(saved,loaded,0))
        self.assertEqual(npc_tax_reset_on_load(saved,loaded,0),[[4,'B',2,0]])
        loaded['factions'][1]['cities'][0]['auto_build_raw']=1
        self.assertFalse(same_policy_observation(saved,loaded,0))

    def test_tax_policy_summary_lists_automatic_model_cities_only(self):
        from eb_ai.campaign.policies import tax_policy_summary
        packet=self.packet(manager_policy_raw=2,auto_tax_raw=1,tax_level_raw=3)
        packet['factions'][0]['cities'][0].update(manager_policy_raw=5,auto_tax_raw=0)
        summary=tax_policy_summary(packet,0)
        self.assertEqual(summary['model_cities_with_automatic_tax'],[{'faction':4,'city':'B','policy':2,'auto_tax':1}])
        self.assertEqual((summary['human_cities'],summary['human_manual_cities']),(1,1))
