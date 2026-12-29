import gzip
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from eb_ai.runtime.runtime_assets import prepare,verify,prepare_mountpoints


class RuntimeAssetParityTests(unittest.TestCase):
    def source(self, root, *, bad_hash=False):
        source=root/'original';(source/'files/bin').mkdir(parents=True)
        content=b'Pinned runtime input\n';(source/'files/bin/tool').write_bytes(content)
        digest=hashlib.sha256(content).hexdigest() if not bad_hash else '0'*64
        manifest=f'#mtree\n. type=dir\n./.ref type=file mode=644 size=0\n./bin type=dir\n./sbin type=dir\n./share type=dir\n./bin/tool type=file mode=755 size={len(content)} sha256={digest}\n./empty type=file mode=644 size=0\n./alias type=link link=bin/tool\n'
        (source/'usr-mtree.txt.gz').write_bytes(gzip.compress(manifest.encode()))
        return source

    def test_atomic_expansion_preserves_source_bytes_and_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=self.source(root);output=root/'expanded'
            before=(source/'files/bin/tool').read_bytes()
            receipt=prepare(source,output)
            self.assertEqual((source/'files/bin/tool').read_bytes(),before)
            self.assertEqual((output/'files/bin/tool').read_bytes(),before)
            self.assertEqual((output/'files/alias').readlink(),Path('bin/tool'))
            self.assertFalse((output/'usr-mtree.txt.gz').exists())
            self.assertEqual(verify(output)['source_manifest_sha256'],receipt['source_manifest_sha256'])

    def test_byte_mismatch_never_publishes_a_ready_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=self.source(root,bad_hash=True);output=root/'expanded'
            with self.assertRaisesRegex(RuntimeError,'byte parity'):
                prepare(source,output)
            self.assertFalse(output.exists())

    def test_changed_or_extra_files_refuse_reuse(self):
        for extra in (False,True):
            with self.subTest(extra=extra),tempfile.TemporaryDirectory() as directory:
                root=Path(directory);output=root/'expanded';prepare(self.source(root),output)
                (output/'files'/('extra' if extra else 'bin/tool')).write_bytes(b'changed')
                with self.assertRaises(RuntimeError):verify(output)

    def test_interrupted_publication_resumes_only_verified_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=self.source(root);output=root/'expanded'
            with patch('eb_ai.runtime.runtime_assets.os.rename',side_effect=OSError('power cut before publication')):
                with self.assertRaises(OSError):prepare(source,output)
            self.assertFalse(output.exists())
            stage=next(root.glob('expanded.building-*'));before=(stage/'files/bin/tool').stat()
            prepare(source,output,resume=stage)
            after=(output/'files/bin/tool').stat()
            self.assertEqual((before.st_ino,before.st_mtime_ns),(after.st_ino,after.st_mtime_ns))
            self.assertTrue(verify(output)['explicitly_resumed_unpublished_stage'])

    def test_provider_mountpoints_preserve_every_original_runtime_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);base=root/'expanded';prepare(self.source(root),base)
            before=verify(base);output=root/'provider-ready';variant=prepare_mountpoints(base,output)
            for name,expected in before['regular_files'].items():
                self.assertEqual(variant['regular_files'][name],expected)
                self.assertEqual((base/'files'/name).read_bytes(),(output/'files'/name).read_bytes())
            self.assertEqual((output/'files/share/defaults/etc/ld.so.conf').readlink(),Path('/var/pressure-vessel/ldso/ld.so.conf'))
            self.assertFalse(variant['original_runtime_file_bytes_changed'])
