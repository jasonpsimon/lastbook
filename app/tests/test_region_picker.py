"""Pure region picker checks, run in Node without browser packages."""
from pathlib import Path
import re
import shutil
import tempfile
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

    @unittest.skipUnless(shutil.which('chromium-browser'), 'needs Chromium')
    def test_installed_row_sizes(self):
        chromium = shutil.which('chromium-browser')
        assert chromium is not None
        root = Path(__file__).resolve().parents[2]
        regions = (root / 'app/tests/fixtures/regions-mini.json').read_text(encoding='utf-8')
        with tempfile.TemporaryDirectory(prefix='picker-row-test-') as folder:
            page = Path(folder) / 'rows.html'
            page.write_text(f'''<!doctype html><body><div id="picker"></div>
<script src="{(root / 'web/region-picker-core.js').as_uri()}"></script>
<script src="{(root / 'web/region-picker.js').as_uri()}"></script>
<script>
try {{
  const host = document.getElementById('picker');
  RegionPicker.mount(host, {{regions: {regions}, mode: 'manage',
    maps: [{{id:'KS',download_bytes:1e9,installed_bytes:3e9}},
           {{id:'MO',download_bytes:1e9,installed_bytes:2.3e9}},
           {{id:'NE',download_bytes:1e9,installed_bytes:2e9}}],
    installed:['KS','MO'], freeBytes:1e12}});
  host.querySelector('[data-nav="north-america"]').click();
  host.querySelector('[data-nav="US"]').click();
  const detail = id => host.querySelector('[data-row="'+id+'"] small').textContent;
  if (detail('US-KS') !== 'Installed · 3.0 GB on disk') throw Error(detail('US-KS'));
  if (detail('US-NE') !== '1.0 GB download · 2.0 GB on disk') throw Error(detail('US-NE'));
  host.querySelector('[data-place="US-MO"]').click();
  if (detail('US-MO') !== 'Frees 2.3 GB') throw Error(detail('US-MO'));
  if (host.querySelector('[data-row="US-MO"] .rp-badge').textContent !== 'Will remove') throw Error('Missing removal badge');
  host.querySelector('[data-place="US-MO"]').click();
  if (detail('US-MO') !== 'Installed · 2.3 GB on disk') throw Error(detail('US-MO'));
  document.body.dataset.test = 'passed';
}} catch (error) {{ document.body.dataset.test = error.message; }}
</script>''', encoding='utf-8')
            result = subprocess.run([chromium, '--headless=new', '--no-sandbox',
                                     '--disable-background-networking', '--no-first-run',
                                     '--virtual-time-budget=1000', '--dump-dom', page.as_uri()],
                                    capture_output=True, text=True, encoding='utf-8', timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            marker = re.search(r'<body[^>]*data-test="([^"]*)"', result.stdout)
            self.assertIsNotNone(marker, result.stdout[:500])
            self.assertEqual(marker[1] if marker else '', 'passed')


if __name__ == '__main__':
    unittest.main()
