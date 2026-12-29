from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch,Mock
from eb_ai.runtime.session import freeze_terminal


class TerminalFreezeTests(unittest.TestCase):
    def test_only_the_exact_active_private_invocation_can_be_frozen(self):
        for replaced in (False,True):
            with self.subTest(replaced=replaced),tempfile.TemporaryDirectory() as directory:
                base=Path(directory);run=base/'sessions/case';run.mkdir(parents=True)
                record={'scope':'development','boot':{'id':'current'},'unit':'owned.service','invocation':'exact','run':str(run)}
                (base/'current.json').write_text(json.dumps({**record,'invocation':'replacement'} if replaced else record))
                props={'InvocationID':'exact','ActiveState':'active','ControlGroup':'/owned','MainPID':'123'}
                manager=Mock(side_effect=[SimpleNamespace(stdout=''),SimpleNamespace(stdout='frozen\n')])
                with patch('eb_ai.runtime.session.BASE',base),patch('eb_ai.runtime.session.boot_binding',return_value={'id':'current'}),patch('eb_ai.runtime.session._launch_claim',return_value=nullcontext()),patch('eb_ai.runtime.session.properties',return_value=props),patch('eb_ai.runtime.session.manager',manager):
                    if replaced:
                        with self.assertRaisesRegex(RuntimeError,'no longer active'):freeze_terminal(record,{'phase':'observed'})
                        manager.assert_not_called()
                    else:
                        value=freeze_terminal(record,{'phase':'observed'})
                        self.assertEqual(value['phase'],'frozen');self.assertFalse(value['normal_game_or_host_frozen'])
                        self.assertEqual(manager.call_args_list[0].args,('freeze','owned.service'))

    def test_player_session_or_unobserved_terminal_never_reaches_the_service_manager(self):
        for record,terminal in [({'scope':'player'},{'phase':'observed'}),
                                ({'scope':'development','boot':{'id':'old'}},{'phase':'observed'}),
                                ({'scope':'development','boot':{'id':'current'}},{'phase':'unqualified'})]:
            with self.subTest(record=record),patch('eb_ai.runtime.session.boot_binding',return_value={'id':'current'}),patch('eb_ai.runtime.session.manager') as manager:
                with self.assertRaises(RuntimeError):freeze_terminal(record,terminal)
                manager.assert_not_called()
