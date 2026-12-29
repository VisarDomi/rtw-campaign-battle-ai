import copy
import importlib.util
from pathlib import Path
import unittest

from eb_ai.campaign.recorder import changes

spec=importlib.util.spec_from_file_location('record_campaign',Path(__file__).resolve().parents[1]/'tools/record_campaign.py')
record_campaign=importlib.util.module_from_spec(spec);spec.loader.exec_module(record_campaign)


def state():
    return {'turn':5,'faction':0,'human_turn':True,'money':20000,'year':-271,'season':0,
        'cities':[{'name':'Antiocheia','x':199,'y':110,'tier':3,'tax':'normal','buildings':{'core_building':2,'market':1},
            'construction':[],'recruitment':[],'economy':{'population':7000,'public_order':95},'garrison':[{'type':'pantodapoi','men':240}],'governor':None}],
        'characters':[{'name':'Antiochos','role':'named_general','x':199,'y':110,'movement':100.0,'leading_units':4,'faction_leader':False,
            'faction_heir':False,'age_estimate':20,'traits':{'EnergyRating':{'level':3,'points':3},'IntellectRating':{'level':3,'points':3},'CharismaRating':{'level':2,'points':2}}},
            {'name':None,'role':'general_or_captain','x':1,'y':1,'movement':80.0,'leading_units':2}]}


class RecorderChangeTests(unittest.TestCase):
    def test_queue_tax_garrison_and_governor_decisions(self):
        before=state();after=copy.deepcopy(before);city=after['cities'][0]
        city['construction'].append({'type':'market','target_level':2,'cost':3500,'turns':4});city['recruitment'].append({'unit':'pantodapoi phalangitai','cost':1324,'men':240,'turns':1})
        city['tax']='low';city['garrison'].append({'type':'akontistai','men':240});city['governor']='Antiochos';after['money']=15176
        events={event['kind']:event for event in changes(before,after)}
        self.assertEqual((events['build']['item'],events['build']['target_level'],events['build']['treasury']),('market',2,15176))
        self.assertEqual(events['recruit']['item'],'pantodapoi phalangitai')
        self.assertEqual((events['tax']['from'],events['tax']['to'],events['tax']['public_order']),('normal','low',95))
        self.assertEqual((events['garrison']['from'],events['garrison']['to']),(1,2))
        self.assertEqual(events['governor']['to'],'Antiochos')

    def test_same_item_queued_twice_counts_once_per_new_copy(self):
        before=state();before['cities'][0]['recruitment']=[{'unit':'a','cost':1,'men':1,'turns':1}]
        after=copy.deepcopy(before);after['cities'][0]['recruitment'].append({'unit':'a','cost':1,'men':1,'turns':1})
        self.assertEqual([event['kind'] for event in changes(before,after) if event['kind'].startswith('recruit')],['recruit'])

    def test_moves_heir_choice_and_settlement_changes(self):
        before=state();after=copy.deepcopy(before);man=after['characters'][0]
        man.update(x=205,y=112,movement=31.0,faction_heir=True);after['cities'].append({**copy.deepcopy(after['cities'][0]),'name':'Sidon'})
        events=changes(before,after);kinds=[event['kind'] for event in events]
        self.assertEqual(set(kinds),{'move','heir','settlement_gained'})
        self.assertTrue(all(event['decision'] for event in events))
        heir=next(event for event in events if event['kind']=='heir')
        self.assertEqual(heir['rating'],{'IntellectRating':3,'CharismaRating':2,'EnergyRating':3})
        move=next(event for event in events if event['kind']=='move')
        self.assertEqual((move['from'],move['to'],move['movement_left']),([199,110],[205,112],31.0))
        self.assertEqual([event['kind'] for event in changes(after,before) if 'settlement' in event['kind']],['settlement_lost'])

    def test_no_change_gives_no_events_and_travel_is_merged_per_character(self):
        self.assertEqual(changes(state(),state()),[])
        steps=[{'kind':'move','decision':True,'name':'A','role':'named_general','from':[1,1],'to':[2,2],'movement_left':60.0,'leading_units':3},
               {'kind':'treasury','decision':False,'from':5,'to':4},{'kind':'traits_gained','decision':False,'name':'A','traits':['Idle']},
               {'kind':'move','decision':True,'name':'A','role':'named_general','from':[2,2],'to':[4,4],'movement_left':20.0,'leading_units':3}]
        merged=record_campaign.merged(steps)
        self.assertEqual(len(merged),1);self.assertEqual((merged[0]['from'],merged[0]['to'],merged[0]['movement_left']),([1,1],[4,4],20.0))


if __name__=='__main__':
    unittest.main()


class DuplicateNameTests(unittest.TestCase):
    """2026-11-19: two characters with one name made 849 phantom moves and 866 'traits gained' in two turns."""
    def observation(self,people,money=100):
        return {'turn':546,'money':money,'cities':[],'characters':people}

    def person(self,identity,x,traits):
        return {'identity':identity,'name':'Tryphon Syriakos','role':'named_general','x':x,'y':10,'movement':80.0,'leading_units':4,
                'traits':{t:{'level':1,'points':1} for t in traits}}

    def test_namesakes_are_told_apart_by_identity(self):
        from eb_ai.campaign.recorder import changes
        before=self.observation([self.person(1,100,['A','B']),self.person(2,200,['C'])])
        after=self.observation([self.person(1,100,['A','B']),self.person(2,200,['C'])])
        self.assertEqual(changes(before,after),[])
        moved=self.observation([self.person(1,100,['A','B','D']),self.person(2,205,['C'])])
        events=changes(before,moved)
        self.assertEqual(sorted(e['kind'] for e in events),['move','traits_gained'])
        self.assertEqual(next(e for e in events if e['kind']=='traits_gained')['traits'],['D'])

    def test_old_observations_without_identity_skip_ambiguous_names(self):
        from eb_ai.campaign.recorder import changes
        def old(x,traits):
            p=self.person(None,x,traits);p.pop('identity');return p
        before=self.observation([old(100,['A']),old(200,['C'])]);after=self.observation([old(100,['A']),old(200,['C'])])
        self.assertEqual(changes(before,after),[])
