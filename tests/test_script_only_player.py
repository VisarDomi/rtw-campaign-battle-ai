import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from eb_ai.runtime import session


class ScriptOnlyPlayerTests(unittest.TestCase):
    def test_script_only_player_never_attaches_a_model(self):
        admission={'image':'image.exe','dll':'bridge.dll','checks':{'automatic_ebscript':True}}
        with patch.object(session,'status',return_value={'active':False}),\
             patch.object(session,'qualified_player_payload',return_value=admission),\
             patch.object(session,'start',return_value={'scope':'player'}) as start,\
             patch.object(session,'attach_commander') as commander,patch('socket.socket'):
            self.assertEqual(session.play_player(opponent_control=False),{'scope':'player'})
        start.assert_called_once_with(Path('image.exe'),Path('bridge.dll'),seconds=None,control=True,port=7778,mode='sp',player=True)
        commander.assert_not_called()

    def test_old_payload_cannot_claim_automatic_script_support(self):
        with patch.object(session,'status',return_value={'active':False}),\
             patch.object(session,'qualified_player_payload',return_value={'checks':{}}),\
             patch.object(session,'start') as start:
            with self.assertRaisesRegex(RuntimeError,'not been qualified'):session.play_player(opponent_control=False)
        start.assert_not_called()

    def test_status_reports_reload_failure_and_later_lifecycle(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);run=root/'sessions/game';run.mkdir(parents=True)
            (root/'current.json').write_text(json.dumps({'unit':'game','run':str(run),'phase':'running','automatic_ebscript':True}))
            native=run/'native.log'
            native.write_text('EBscript active generation=1 scheduler_entries=1\nEBscript activation failed: no replay\n')
            with patch.object(session,'BASE',root),patch.object(session,'reconcile_reboot',side_effect=lambda r,p:r),\
                 patch.object(session,'properties',return_value={'ActiveState':'active'}):
                state=session.status()['background_script']
                self.assertEqual(state['phase'],'failed');self.assertTrue(state['manual_activation_available'])
                native.write_text(native.read_text()+'EBscript lifecycle reset generation=2 source=campaign-load\n')
                self.assertEqual(session.status()['background_script']['phase'],'waiting-for-campaign')
