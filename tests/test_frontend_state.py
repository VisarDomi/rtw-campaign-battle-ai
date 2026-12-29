import struct
import unittest

import os
from eb_ai.runtime.frontend_state import CAMPAIGN_ROOT,CURSOR_FLAGS,CURSOR_MODE,MANAGER,UnstableFrontendState,frontend,main_menu_ready,process_sample


class Memory:
    def __init__(self):self.bytes={}
    def put(self,address,data):
        for offset,value in enumerate(data):self.bytes[address+offset]=value
    def word(self,address,value):self.put(address,struct.pack('<I',value))
    def read(self,address,count):return bytes(self.bytes.get(address+offset,0) for offset in range(count))


def menu(pages,transition_to=None,loaded=False):
    memory=Memory();records={}
    for index,name in enumerate(('BACKGROUND','MAIN_MENU','LOADING','NEW_GAME')):
        records[name]=0x100000+index*0x30;memory.put(records[name]+8,name.encode()+b'\0')
    memory.word(MANAGER+0x20,len(pages));memory.word(MANAGER+0x18,0x200000)
    for index,history in enumerate(pages):
        layer=0x300000+index*0x58;memory.word(0x200000+4*index,layer)
        memory.word(layer+0x10,0x400000+index*0x100);memory.word(layer+0x14,len(history))
        for slot,name in enumerate(history):memory.word(0x400000+index*0x100+4*slot,records[name])
    if transition_to:memory.word(MANAGER+0x28,records[transition_to]);memory.put(MANAGER+0x2c,b'\1')
    if loaded:memory.word(CAMPAIGN_ROOT,0x500000);memory.word(0x500000,0x600000)
    memory.word(CURSOR_MODE,0);memory.word(CURSOR_FLAGS,128)
    return memory


class FrontendStateTests(unittest.TestCase):
    def test_settled_main_menu_is_ready(self):
        state=frontend(menu([['BACKGROUND'],['MAIN_MENU']]).read)
        self.assertEqual(state['layers'],[['BACKGROUND'],['MAIN_MENU']])
        self.assertTrue(main_menu_ready(state))

    def test_transition_into_the_menu_is_not_ready(self):
        state=frontend(menu([['BACKGROUND'],[]],transition_to='MAIN_MENU').read)
        self.assertEqual(state['transition_to'],'MAIN_MENU')
        self.assertFalse(main_menu_ready(state))

    def test_other_page_or_loaded_campaign_is_not_ready(self):
        self.assertFalse(main_menu_ready(frontend(menu([['BACKGROUND'],['MAIN_MENU','LOADING']]).read)))
        self.assertFalse(main_menu_ready(frontend(menu([['BACKGROUND'],['MAIN_MENU']],loaded=True).read)))
        self.assertFalse(main_menu_ready(frontend(menu([]).read)))
        self.assertFalse(main_menu_ready(None))

    def test_garbage_page_names_are_unstable(self):
        memory=menu([['BACKGROUND'],['MAIN_MENU']]);memory.put(0x100000+0x30+8,b'\xab\x01\0')
        with self.assertRaises(UnstableFrontendState):frontend(memory.read)

    def test_process_sample_reads_current_process_without_ptrace(self):
        sample=process_sample(os.getpid())
        self.assertEqual(sample['pid'],os.getpid());self.assertFalse(sample.get('gone',False))
        self.assertTrue(sample['tasks']);self.assertIn('state',sample)
        self.assertTrue(process_sample(None) is None)
        self.assertTrue(process_sample(2_000_000_000).get('gone'))


if __name__=='__main__':unittest.main()
