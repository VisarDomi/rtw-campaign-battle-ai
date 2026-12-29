import struct
import unittest
from eb_ai.campaign.script import snapshot,UnstableScriptState


class ScriptStateTests(unittest.TestCase):
    def setUp(self):
        self.memory={}
        def write(a,data):self.memory.update((a+i,b) for i,b in enumerate(data))
        self.write=write
        self.word=lambda a,n:write(a,struct.pack('<I',n))
        for a,n in ((0x124d5f0,1),(0x124d5f4,0x20000),(0x20000,0x21000),
                    (0x20008+0x28,0x22000),(0x20008+0x30,1),(0x22038,0x23000),
                    (0x22048,0x24000),(0x24000,0x29fd2fc),(0x24008,0x25000),
                    (0x2738324,0x30000),(0x24020,100),(0x24018,0x26000),
                    (0x24024,0x26000),(0x30000+0x24c,28),(0x30000+0x2f8,0xffffff00)):
            self.word(a,n)
        for a,s in ((0x21000,'EBBS_Thread'),(0x23000,'EBBS_Text_01'),
                    (0x25000,'EB/data/scripts/show_me/EBBS_script.txt')):
            write(a,s.encode()+b'\0')
    def read(self,a,n):return bytes(self.memory.get(a+i,0) for i in range(n))
    def active(self):
        for a,n in ((0x302c0,0x40000),(0x302c4,0x40000),(0x40000,0x24000),
                    (0x24010,0x41000),(0x24014,0x41000),(0x41000,0x42000)):
            self.word(a,n)
    def test_parsed_script_alone_does_not_prove_activation(self):
        self.assertEqual(snapshot(self.read)['phase'],'inactive')
    def test_queued_script_is_distinct_from_running_commands(self):
        self.active();self.word(0x24010,0);self.word(0x24014,0)
        self.assertEqual(snapshot(self.read)['phase'],'queued')
    def test_native_queue_and_yielding_commands_prove_active(self):
        self.active();s=snapshot(self.read)
        self.assertEqual((s['phase'],s['scheduler_entries'],s['active_yielding_commands']),('active',1,1))
    def test_duplicate_instances_fail_instead_of_reporting_ready(self):
        self.active();self.word(0x4000c,0x40020);self.word(0x40020,0x24000)
        self.word(0x40028,0x40000);self.word(0x302c4,0x40020)
        with self.assertRaisesRegex(UnstableScriptState,'Duplicate'):snapshot(self.read)
    def test_torn_linked_list_is_not_inactivity(self):
        self.active();self.word(0x40008,0x99)
        with self.assertRaisesRegex(UnstableScriptState,'changed'):snapshot(self.read)
    def test_wrong_advice_script_is_refused(self):
        self.write(0x25000,b'EB/data/scripts/show_me/genericScript.txt\0')
        with self.assertRaisesRegex(UnstableScriptState,'Unknown compiled'):snapshot(self.read)
    def test_unknown_instruction_cursor_is_refused(self):
        self.word(0x24024,0x99999)
        with self.assertRaisesRegex(UnstableScriptState,'cursor'):snapshot(self.read)
