import sys,tempfile,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from run_campaign_turn import game_crash


class GameCrashTests(unittest.TestCase):
    def test_only_wine_reports_count_as_a_crash(self):
        with tempfile.TemporaryDirectory() as d:
            log=Path(d)/'game.log'
            log.write_text('warn:  D3D9DeviceEx::SetRenderState: Unhandled render state D3DRS_CLIPPING\n')
            self.assertIsNone(game_crash(log))
            log.write_text(log.read_text()+'wine: Unhandled page fault on write access to 00000048 at address 0051B14C (thread 0130), starting debugger...\n'
                           'Unhandled exception: page fault on write access to 0x00000048 in wow64 32-bit code (0x0051b14c).\n')
            crash=game_crash(log)
            self.assertIn('page fault',crash['summary'])
            self.assertNotIn('render state',crash['summary'])
            # Wine's services.exe can page-fault at prefix startup while the game runs fine.
            log.write_text('wine: Unhandled page fault on read access to 0000000000000004 at address 00006FFFFFC2E7E2 (thread 0034), starting debugger...\n'
                           'Couldn\'t get first exception for process 0030 C:\\windows\\system32\\services.exe.\n'
                           '0034:warn:seh:virtual_unwind backtrace: 00006FFFFFC2E7E2: L"kernelbase.dll" + 000000000002E7E2.\n'
                           '0034:warn:seh:virtual_unwind backtrace: 0000000140004145: L"services.exe" + 0000000000004145.\n')
            self.assertIsNone(game_crash(log))


if __name__=='__main__':
    unittest.main()
