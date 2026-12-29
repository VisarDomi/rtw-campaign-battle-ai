import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from eb_ai.runtime import session


class RebootRecoveryTests(unittest.TestCase):
    def test_interrupted_jobs_close_without_restart_or_result_promotion(self):
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory);run=base/'sessions/old';run.mkdir(parents=True)
            call=run/'battle-logs/side-0/commander/inflight/receipt.json';call.parent.mkdir(parents=True)
            original={'phase':'requesting','model':'gpt-6-luna','battle_time':100}
            call.write_text(json.dumps(original))
            campaign={'phase':'running','rounds':[{'checkpoint':{'turn':37}}],
                'target_rounds':10,'prior_completed_rounds':8,'test_player_ends':[{'actual_advance':True}]}
            (run/'campaign-turn-qualification.json').write_text(json.dumps(campaign))
            (run/'terminal-probe.json').write_text(json.dumps({'phase':'running','fixture_only':True,'human_turn_ends':0}))
            model=run/'campaign-controller/faction-9/turn-37-1/model/request/receipt.json';model.parent.mkdir(parents=True)
            model.write_text(json.dumps({'phase':'requesting','faction':9,'turn':37}))
            # A changed boot ID takes precedence even if the wall clock moved back.
            record={'phase':'running','created_at':9000,'boot':{'id':'old'},'run':str(run),'unit':'old-game','commander_unit':'old-model'}
            missing={'LoadState':'not-found','MainPID':'0','ActiveState':'inactive'}
            with patch.object(session,'BASE',base),patch.object(session,'boot_binding',return_value={'id':'new','started_unix':100}),\
                 patch.object(session,'properties',return_value=missing),patch.object(session,'start') as launch,\
                 patch.object(session,'attach_commander') as attach:
                result=session.reconcile_reboot(record,missing)
                second=session.reconcile_reboot(result,missing)
            self.assertEqual(result['phase'],'interrupted-by-reboot')
            receipt=json.loads((run/'reboot-reconciliation.json').read_text())
            self.assertIsNone(receipt['outcome']);self.assertFalse(receipt['automatic_restart'])
            self.assertEqual(json.loads(call.with_name('interrupted-request-original.json').read_text()),original)
            self.assertEqual(json.loads(call.read_text())['phase'],'interrupted-by-reboot')
            retained=json.loads((run/'campaign-turn-qualification.json').read_text())
            self.assertEqual(retained['phase'],'interrupted-by-reboot');self.assertTrue(retained['cleanup_confirmed'])
            self.assertEqual(retained['rounds'],campaign['rounds']);self.assertEqual(retained['test_player_ends'],campaign['test_player_ends'])
            self.assertFalse(retained['pending_mutations_replayed']);self.assertFalse(retained['timing_complete'])
            self.assertEqual(json.loads((run/'campaign-turn-qualification-before-reboot.json').read_text()),campaign)
            self.assertEqual(json.loads(model.read_text())['phase'],'interrupted-by-reboot')
            probe=json.loads((run/'terminal-probe.json').read_text())
            self.assertEqual(probe['phase'],'interrupted-by-reboot');self.assertTrue(probe['cleanup_confirmed'])
            self.assertTrue(probe['fixture_only']);self.assertFalse(probe['pending_mutations_replayed'])
            self.assertEqual(second,result);launch.assert_not_called();attach.assert_not_called()

    def test_unresolved_commander_prevents_replacement(self):
        record={'phase':'running','created_at':1,'run':'unused','commander_unit':'old-model'}
        with patch.object(session,'boot_binding',return_value={'id':'new','started_unix':100}),\
             patch.object(session,'properties',return_value={'LoadState':'loaded','MainPID':'42'}):
            with self.assertRaisesRegex(RuntimeError,'cleanup ownership'):
                session.reconcile_reboot(record,{'LoadState':'not-found','MainPID':'0'})
