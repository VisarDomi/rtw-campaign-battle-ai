import unittest

from eb_ai.campaign.digest import observe,last_seen,annotate_known_settlements,since_last_turn


def state(turn,money,cities,contacts=(),owners=()):
    return {'faction':4,'turn':turn,'money':money,
        'cities':[{'name':n,'x':x,'y':y,'garrison_units':2,'under_siege':siege,'economy':{'population':1000}} for n,x,y,siege in cities],
        'armies':[{'location':{'kind':'city_garrison'},'units':[{'campaign_soldiers':100},{'campaign_soldiers':80}]},
                  {'location':{'kind':'field','x':5,'y':5},'commander':{'name':'Strategos'},'units':[{'campaign_soldiers':120}]}],
        'visible_contacts':[{'kind':k,'faction':f,'x':x,'y':y} for k,f,x,y in contacts],
        'fog_of_war':{'known_settlements':[{'name':n,'x':0,'y':0,'currently_visible':v,'current_owner':o} for n,v,o in owners]}}


class CampaignDigestTests(unittest.TestCase):
    labels={4:'Makedonia',6:'Koinon Hellenon',20:'Eleutheroi'}

    def test_no_previous_observation_is_reported_as_unavailable(self):
        self.assertFalse(since_last_turn({},state(5,100,[('Pella',10,10,False)]),self.labels)['available'])

    def test_digest_reports_losses_sieges_ownership_and_near_threats_from_own_observations(self):
        before=state(5,1000,[('Pella',10,10,False),('Demetrias',20,20,False)],owners=[('Athenai',True,6)])
        memory={'observation':observe(before)}
        now=state(6,700,[('Pella',10,10,True)],contacts=[('army',6,13,12),('army',20,90,90),('agent',6,11,11)],owners=[('Athenai',True,20),('Sparte',False,None)])
        digest=since_last_turn(memory,now,self.labels)
        self.assertEqual((digest['previous_turn'],digest['treasury_change'],digest['settlements_lost'],digest['newly_besieged_own_settlements']),(5,-300,['Demetrias'],['Pella']))
        self.assertEqual(digest['visible_ownership_changes'],[{'settlement':'Athenai','from':'Koinon Hellenon','to':'Eleutheroi'}])
        self.assertEqual([(c['faction_name'],c['nearest_own_city'],c['distance_tiles']) for c in digest['new_enemy_armies_within_8_tiles_of_own_cities']],[('Koinon Hellenon','Pella',3)])

    def test_an_army_already_next_to_the_city_last_turn_is_not_a_new_threat(self):
        from eb_ai.campaign.ahead import major_event
        before=state(7,0,[('Korinthos',134,104,False)],contacts=[('army',6,136,104)])
        now=state(8,0,[('Korinthos',134,104,False)],contacts=[('army',6,137,104),('army',20,131,104)])
        digest=since_last_turn({'observation':observe(before)},now,self.labels)
        flags={c['faction']:c['already_next_to_it_last_turn'] for c in digest['new_enemy_armies_within_8_tiles_of_own_cities']}
        self.assertEqual(flags,{6:True,20:False})
        self.assertEqual(major_event(digest),'enemy army next to Korinthos')  # the Eleutheroi army is new
        now['visible_contacts']=now['visible_contacts'][:1]
        self.assertIsNone(major_event(since_last_turn({'observation':observe(before)},now,self.labels)))

    def test_last_seen_owner_is_added_only_to_settlements_not_visible_now(self):
        memory={'observation':observe(state(5,0,[],owners=[('Sparte',True,6),('Athenai',True,6)])),'last_seen_owners':{'Korinthos':{'owner':4,'turn':2}}}
        history=last_seen(memory,6)
        self.assertEqual(history['Sparte'],{'owner':6,'turn':5});self.assertEqual(history['Korinthos'],{'owner':4,'turn':2})
        now=state(6,0,[],owners=[('Sparte',False,None),('Athenai',True,20),('Thermon',False,None)])
        annotate_known_settlements(now,history,self.labels)
        known={s['name']:s for s in now['fog_of_war']['known_settlements']}
        self.assertEqual((known['Sparte']['last_seen_owner_name'],known['Sparte']['last_seen_turn']),('Koinon Hellenon',5))
        self.assertNotIn('last_seen_owner',known['Athenai']);self.assertNotIn('last_seen_owner',known['Thermon'])


if __name__=='__main__':unittest.main()
