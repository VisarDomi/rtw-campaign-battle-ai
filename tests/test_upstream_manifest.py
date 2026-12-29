from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from eb_ai.runtime.upstream import verify


class UpstreamManifestTests(unittest.TestCase):
    def test_imported_files_match_upstream_or_a_declared_patch(self):
        result=verify()
        self.assertEqual(result['verified_files'],20)
        self.assertIn('native/minijson.h',result['declared_patches'])


if __name__=='__main__':
    unittest.main()
