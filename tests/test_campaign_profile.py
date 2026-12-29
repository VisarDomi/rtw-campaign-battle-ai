import json
import tempfile
import unittest
from pathlib import Path

from eb_ai.campaign.profile import profile_rounds,union_seconds


class CampaignProfileTests(unittest.TestCase):
    def test_overlapping_native_requests_count_elapsed_once(self):
        self.assertEqual(union_seconds([(1,4),(2,5),(6,8)]),6)

    def test_clock_reversal_is_not_a_timing(self):
        with self.assertRaises(ValueError):union_seconds([(4,1)])

    def test_only_checkpointed_completed_rounds_and_models_are_counted(self):
        with tempfile.TemporaryDirectory() as name:
            root=Path(name);stream=root/'campaign-transport';stream.mkdir()
            events=[{'sent_at':100,'message':{'request':'end','action':'test_end_turn','serial':0}},
                    {'sent_at':101,'message':{'request':'cities','action':'cities','serial':1}},
                    {'received_at':103,'message':{'request':'cities','type':'campaign_cities'}},
                    {'received_at':120,'message':{'type':'campaign_turn_ready','human_turn':True,'turn':1,'serial':2}}]
            (stream/'native-stream.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in events)+'{"incomplete"')
            turn=root/'campaign-controller/faction-9/turn-0-1';(turn/'model/one').mkdir(parents=True)
            (turn/'turn.json').write_text(json.dumps({'phase':'orders-completed','context':{'turn':0,'serial':1,'faction':9,'name':'pontus'},'seconds':18}))
            (turn/'model/one/receipt.json').write_text(json.dumps({'seconds':5}))
            round={'starting_turn':0,'human_return':{'turn':1,'serial':2},'completed_factions':[9],'checkpoint':{'sha256':'pin'}}
            q={'rounds':[round,{'human_return':{'turn':2,'serial':4}}],
               'test_player_ends':[{'attempts':[{'request':'end','ok':True,'invoked':True}]}]}
            result=profile_rounds(root,q)
            self.assertEqual(len(result),1);r=result[0]
            self.assertTrue(r['breakdown_complete'])
            (root/'coordinator-interventions.json').write_text(json.dumps({'interventions':[{'turn':0}]}))
            self.assertEqual(profile_rounds(root,q),[])
            (root/'coordinator-interventions.json').unlink()
            self.assertEqual((r['seconds'],r['model_seconds'],r['native_rpc_seconds'],r['host_and_wait_seconds'],r['between_faction_seconds']),(20,5,2,11,2))

    def test_missing_controller_evidence_does_not_invent_a_breakdown(self):
        with tempfile.TemporaryDirectory() as name:
            root=Path(name);(root/'campaign-transport').mkdir()
            (root/'campaign-transport/native-stream.jsonl').write_text('\n'.join(json.dumps(e) for e in [
                {'sent_at':100,'message':{'request':'end','action':'test_end_turn'}},
                {'received_at':120,'message':{'type':'campaign_turn_ready','human_turn':True,'turn':1,'serial':2}}]))
            q={'rounds':[{'starting_turn':0,'human_return':{'turn':1,'serial':2},'completed_factions':[9],'checkpoint':{'sha256':'pin'}}],
               'test_player_ends':[{'attempts':[{'request':'end','ok':True,'invoked':True}]}]}
            r=profile_rounds(root,q)[0]
            self.assertFalse(r['breakdown_complete']);self.assertNotIn('host_and_wait_seconds',r)


if __name__=='__main__':unittest.main()
