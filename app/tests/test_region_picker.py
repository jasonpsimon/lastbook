"""Pure region picker checks, run in Node without browser packages."""
from pathlib import Path
import shutil
import subprocess
import unittest

NODE = shutil.which('node')


@unittest.skipUnless(NODE, 'needs node on PATH')
class RegionPicker(unittest.TestCase):
    def test_region_picker(self):
        assert NODE is not None
        result = subprocess.run([NODE, str(Path(__file__).with_name('region_picker_test.mjs'))],
                                capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
