"""Exercise the actual native argument parser without starting Wine or EB."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest


class NativeJsonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory=tempfile.TemporaryDirectory();root=Path(cls.directory.name)
        source=root/'parser.c';cls.binary=root/'parser'
        source.write_text('#include <stdio.h>\n#include "minijson.h"\n'
            'int main(int argc,char **argv){(void)argv;char line[4096];mj_obj object;if(!fgets(line,sizeof line,stdin)||!mj_parse_flat(line,&object))return 2;'
            'if(argc>1){int i=mj_find(&object,"value");if(i<0||!object.kv[i].has_exact_u32)return 2;printf("%u\\n",mj_u32(&object,"value",0));return 0;}'
            'const char *value=mj_str(&object,"value");if(!value)return 3;puts(value);return 0;}\n')
        subprocess.run(['cc','-std=gnu11','-Wall','-Wextra','-Wno-unused-function','-I'+str(Path(__file__).resolve().parents[1]/'native/include'),str(source),'-o',str(cls.binary)],check=True,timeout=15)

    @classmethod
    def tearDownClass(cls):cls.directory.cleanup()

    def parse(self,value):
        return subprocess.run([str(self.binary)],input=json.dumps({'value':value}),text=True,capture_output=True,timeout=2)

    def test_full_sha256_survives_without_losing_last_nibble(self):
        value='18d7971b5696014245d58b62b7a8e4b2318375e6ea93622479b6888841229861'
        r=self.parse(value);self.assertEqual(r.returncode,0);self.assertEqual(r.stdout.rstrip('\n'),value)

    def test_maximum_private_save_name_fits(self):
        value='AI_'+'x'*89+'.sav';self.assertEqual(len(value),96)
        r=self.parse(value);self.assertEqual(r.returncode,0);self.assertEqual(r.stdout.rstrip('\n'),value)

    def test_oversized_argument_is_refused_instead_of_truncated(self):
        # Strings hold 511 characters (2026-12-15: a model's 140-character diplomatic message).
        self.assertEqual(self.parse('x'*511).returncode,0)
        self.assertEqual(self.parse('x'*512).returncode,2)

    def test_more_fields_than_the_parser_holds_are_refused_not_cut(self):
        fields={'k'+str(i):i for i in range(31)}
        ok=subprocess.run([str(self.binary)],input=json.dumps({**fields,'value':'v'}),text=True,capture_output=True,timeout=2)
        self.assertEqual(ok.returncode,0)
        over=subprocess.run([str(self.binary)],input=json.dumps({**fields,'k31':31,'value':'v'}),text=True,capture_output=True,timeout=2)
        self.assertEqual(over.returncode,2)

    def test_opaque_identity_tokens_preserve_all_unsigned_bits(self):
        for value in (981814428,1121995412,4294967295):
            result=subprocess.run([str(self.binary),'u32'],input=json.dumps({'value':value}),text=True,capture_output=True,timeout=2)
            self.assertEqual(result.returncode,0);self.assertEqual(int(result.stdout),value)
        for token in ('-1','1.5','1e3','4294967296'):
            result=subprocess.run([str(self.binary),'u32'],input='{"value":'+token+'}',text=True,capture_output=True,timeout=2)
            self.assertEqual(result.returncode,2)


if __name__=='__main__':unittest.main()
