import hashlib,re,shutil,subprocess,tempfile,unittest
from pathlib import Path

BRIDGE=Path(__file__).resolve().parents[1]/'native/src/bridge_core.c'


@unittest.skipUnless(shutil.which('cc'),'no host C compiler')
class BridgeSha256Tests(unittest.TestCase):
    def test_the_in_process_digest_equals_hashlib(self):
        source=BRIDGE.read_text()
        start=source.index('static const uint32_t sha256_k[64]');end=source.index('int file_hash_matches(')
        lengths=[0,1,3,16,55,56,57,63,64,65,80,119,120,127,128,200]
        program='#include <stdint.h>\n#include <string.h>\n#include <stdio.h>\ntypedef uint32_t DWORD;\n'+source[start:end]+'''
int main(void){unsigned char data[256];char hex[65];int lengths[]={%s};
for(int i=0;i<256;i++)data[i]=(unsigned char)(i*7+3);
for(unsigned int i=0;i<sizeof lengths/sizeof lengths[0];i++){hash_memory_bytes(data,(DWORD)lengths[i],hex);printf("%%s\\n",hex);}return 0;}
'''%','.join(map(str,lengths))
        with tempfile.TemporaryDirectory() as d:
            c=Path(d)/'sha.c';c.write_text(program);exe=Path(d)/'sha'
            subprocess.run(['cc','-O1','-o',str(exe),str(c)],check=True,capture_output=True)
            got=subprocess.run([str(exe)],check=True,capture_output=True,text=True).stdout.split()
        data=bytes((i*7+3)&255 for i in range(256))
        self.assertEqual(got,[hashlib.sha256(data[:n]).hexdigest() for n in lengths])


if __name__=='__main__':unittest.main()
