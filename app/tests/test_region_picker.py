"""Pure region picker checks, run in Node without browser packages."""
from pathlib import Path
import re
import shutil
import tempfile
import subprocess
import unittest
import errno
import os
import signal
import sys
import time
from unittest import mock
from app.tests import picker_browser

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
  const countKeys = [];
  const picker = RegionPicker.mount(host, {{regions: {regions}, mode: 'manage',
    t(key, params) {{ if (key.startsWith('selected')) countKeys.push([key, params.count]); return key }},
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
  const count = () => host.querySelector('.rp-selection > b').textContent;
  if (count() !== '2 places selected') throw Error(count());
  host.querySelector('[data-place="US-MO"]').click();
  if (count() !== '1 place selected') throw Error(count());
  if (!countKeys.some(([key, count]) => key === 'selectedCount' && count === 1)) throw Error('Singular count bypassed translation');
  host.querySelector('[data-place="US-KS"]').click();
  if (count() !== '0 places selected') throw Error(count());
  picker.set({{installed:[],selected:[]}});
  if (host.querySelector('.rp-chips').textContent !== 'No places selected.') throw Error('Missing empty wording');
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


    @unittest.skipUnless(shutil.which('chromium-browser') and shutil.which('bash'), 'needs Chromium and bash')
    def test_setup_counts_base_staging_without_map_additions(self):
        import copy
        import threading
        from http.server import ThreadingHTTPServer
        from app.tests import picker_browser, setup_stub

        class Handler(setup_stub.H):
            def do_POST(self):
                self.send(403, {'error': 'Read-only fixture.'})

        previous = setup_stub.STUB
        setup_stub.STUB = setup_stub.Stub('mac-small')
        setup_stub.STUB.M = copy.deepcopy(setup_stub.STUB.M)
        small = setup_stub.STUB.M['packs'][0]
        small['installed_bytes'] = 3 * 10 ** 9
        small['files'][0]['size'] = 2 * 10 ** 9
        setup_stub.STUB.s['hardware']['disks'][0]['free_bytes'] = 10 ** 9
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        browser = None
        try:
            browser = picker_browser.Browser()
            browser.open(f'http://lastbook.invalid:{server.server_port}/ui/setup.html')
            browser.wait("!!document.querySelector('#regionPicker .rp-footer')")
            self.assertEqual(browser.js("document.querySelector('#regionPicker').dataset.fits"), 'false')
            self.assertEqual(browser.js("document.querySelector('.rp-nums span:nth-child(3) b').textContent"), '6.5 GB')
            self.assertTrue(browser.js("document.querySelector('#start').disabled"))
            self.assertEqual(setup_stub.STUB.requests, [])
        finally:
            try:
                if browser is not None:
                    browser.close()
            finally:
                server.shutdown()
                server.server_close()
                worker.join()
                setup_stub.STUB = previous


@unittest.skipUnless(os.name == 'posix' and shutil.which('bash'), 'needs POSIX process groups and bash')
class BrowserShutdown(unittest.TestCase):
    @unittest.skipUnless(picker_browser.CHROMIUM, 'needs Chromium')
    def test_chromium_owns_its_process_group(self):
        browser = picker_browser.Browser()
        try:
            self.assertEqual(os.getpgid(browser.process.pid), browser.process.pid)
        finally:
            browser.close()

    def test_close_stops_a_term_resistant_profile_writer(self):
        """A surviving child cannot recreate Default while cleanup removes it."""
        with tempfile.TemporaryDirectory(prefix='picker-child-test-') as folder:
            marker = Path(folder) / 'writer.pid'
            browser = picker_browser.Browser.__new__(picker_browser.Browser)
            browser.profile = tempfile.TemporaryDirectory(prefix='picker-profile-test-')
            profile = Path(browser.profile.name)
            child_code = '''import os, pathlib, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
pathlib.Path(sys.argv[2]).write_text(str(os.getpid()), encoding='utf-8')
while True:
    target = pathlib.Path(sys.argv[1]) / 'Default'
    target.mkdir(parents=True, exist_ok=True)
    (target / 'writer').write_bytes(b'profile data')
    time.sleep(.01)
'''
            parent_code = '''import subprocess, sys, time
subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2], sys.argv[3]])
while True: time.sleep(1)
'''
            browser.process = subprocess.Popen([sys.executable, '-c', parent_code, child_code, str(profile), str(marker)],
                                               start_new_session=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            try:
                deadline = time.monotonic() + 5
                while not marker.exists() and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertTrue(marker.exists(), 'Profile writer did not start')
                child = int(marker.read_text(encoding='utf-8'))
                browser.close()
                time.sleep(.1)
                self.assertFalse(profile.exists(), 'Chromium child recreated the profile after close')
                # A reparented dead child may still be a zombie until init reaps it.
                stat = Path('/proc') / str(child) / 'stat'
                if stat.exists():
                    self.assertEqual(stat.read_text(encoding='utf-8').split()[2], 'Z', 'Profile writer survived close')
            finally:
                try:
                    os.killpg(browser.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                browser.process.wait(timeout=5)
                assert browser.process.stdin is not None and browser.process.stdout is not None
                browser.process.stdin.close()
                browser.process.stdout.close()
                time.sleep(.05)
                browser.profile.cleanup()

    def test_close_retries_only_transient_profile_cleanup_errors(self):
        for errors, expected_calls in (([OSError(errno.ENOTEMPTY, 'Directory not empty'), None], 2),
                                       ([OSError(errno.ENOTEMPTY, 'Directory not empty')] * 20, None),
                                       ([PermissionError(errno.EACCES, 'Denied')], 1)):
            with self.subTest(errors=len(errors)):
                browser = picker_browser.Browser.__new__(picker_browser.Browser)
                browser.process = mock.Mock(pid=123456)
                browser.profile = mock.Mock()
                browser.profile.cleanup.side_effect = errors
                with mock.patch.object(picker_browser.os, 'killpg'), mock.patch.object(picker_browser.time, 'sleep'):
                    if expected_calls == 2:
                        browser.close()
                    else:
                        with self.assertRaises(OSError):
                            browser.close()
                calls = browser.profile.cleanup.call_count
                if expected_calls is None:
                    self.assertGreater(calls, 1)
                    self.assertLess(calls, 20, 'Cleanup retries must be bounded')
                else:
                    self.assertEqual(calls, expected_calls)


if __name__ == '__main__':
    unittest.main()
