"""The setup stub (app/tests/setup_stub.py) drives the setup screens for previews. Its scenarios must run to their end
without the stub itself failing. No server is started: the Stub class is driven directly on a moved clock. Never packaged."""
import sys, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import setup_stub  # noqa: E402


class BusyScenario(unittest.TestCase):
    def test_busy_waits_with_a_countdown_then_finishes(self):
        """busy: past 40% the item shows retry_in_s with no rate for 2 minutes, then the download goes on and finishes."""
        now = [1000.0]
        with mock.patch.object(setup_stub.time, 'time', lambda: now[0]):
            stub = setup_stub.Stub('busy')
            stub.start({'pack': 'small', 'ai': False})
            seen = []
            for _ in range(400):
                now[0] += 1
                stub.tick()                       # the crossing of 40% used to raise KeyError('busy') here
                it = stub.public()['items'][0]
                if 'retry_in_s' in it:
                    seen.append((it['retry_in_s'], it['rate_bps'], it['eta_s']))
                if stub.public()['state'] == 'done':
                    break
        self.assertTrue(seen, 'no countdown shown')
        self.assertTrue(all(rate == 0 and eta is None for _, rate, eta in seen), seen[:3])
        self.assertLessEqual(seen[0][0], 120)
        self.assertEqual(stub.public()['state'], 'done')
        self.assertIsNone(stub.public()['error'])

    def test_server_scenario_still_fails_once(self):
        """server: the generic failure path is unchanged for the other downloading faults."""
        now = [1000.0]
        with mock.patch.object(setup_stub.time, 'time', lambda: now[0]):
            stub = setup_stub.Stub('server')
            stub.start({'pack': 'small', 'ai': False})
            for _ in range(20):
                now[0] += 1
                stub.tick()
        self.assertEqual(stub.public()['state'], 'failed')
        self.assertEqual(stub.public()['error']['code'], 'server')


class RepairScenario(unittest.TestCase):
    def test_repair_counts_the_bytes_it_checks(self):
        """manage-ai, Repair: the job says repair; the library, then the AI file already here, are checked with growing bytes and a time left."""
        now = [1000.0]
        with mock.patch.object(setup_stub.time, 'time', lambda: now[0]):
            stub = setup_stub.Stub('manage-ai')
            stub.start({'repair': True})
            j = stub.public()
            self.assertTrue(j['repair'])
            self.assertEqual([i['state'] for i in j['items']], ['waiting', 'waiting'])   # as the engine answers
            self.assertEqual([(i['kind'], i.get('source')) for i in j['items']], [('pack', 'download'), ('model', 'found')])
            seen = {'pack': [], 'model': []}
            for _ in range(60):
                now[0] += 1
                stub.tick()
                for it in stub.public()['items']:
                    if it['state'] == 'verifying':
                        seen[it['kind']].append((it['bytes_done'], it['eta_s']))
                    self.assertNotEqual(it['state'], 'downloading')
                if stub.public()['state'] == 'done':
                    break
        self.assertEqual(stub.public()['state'], 'done')
        for kind, s in seen.items():
            done = [d for d, _ in s]
            self.assertEqual(done, sorted(done), kind)
            self.assertGreater(len(set(done)), 3, kind)
            self.assertTrue(all(e is not None for _, e in s[1:]), kind)


class PickerUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        import shutil
        import threading
        from http.server import ThreadingHTTPServer
        from picker_browser import Browser, CHROMIUM
        if os.name != 'posix' or not CHROMIUM or not shutil.which('bash'):
            raise unittest.SkipTest('needs Chromium and bash')
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), setup_stub.H)
        cls.worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()
        cls.origin = f'http://lastbook.invalid:{cls.server.server_port}'
        cls.browser = Browser()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.server.shutdown()
        cls.server.server_close()
        cls.worker.join()

    def first_run(self, scenario='mac-small'):
        if self.browser.js("location.protocol !== 'about:'"):
            self.browser.js('localStorage.clear()')
        self.browser.open(self.origin + '/__stub/' + scenario)
        self.browser.wait("!!document.querySelector('#start, #mapCh')")

    def places(self, *ids):
        b = self.browser
        b.click('[data-nav="north-america"]')
        b.click('[data-nav="US"]')
        for id_ in ids:
            b.click(f'[data-place="US-{id_}"]')

    def finish_job(self):
        # Move only the stub's clock. No downloader is involved.
        for it in setup_stub.STUB.job['items']:
            it['state'] = 'done'
        setup_stub.STUB.job['state'] = 'done'

    def test_multi_selection_survives_the_library_handoff_and_queues_every_map(self):
        self.first_run()
        self.browser.wait("!!document.querySelector('.rp-map svg')")
        self.places('AL', 'FL', 'AZ')
        self.browser.click('#start')
        self.browser.wait("!!document.querySelector('.s-items')")
        saved = self.browser.js("JSON.parse(localStorage.getItem('lastbook.mapQueue'))")
        self.assertEqual(saved['ids'], ['AL', 'AZ', 'FL'])
        self.assertEqual(setup_stub.STUB.requests[-1][1]['map'], 'AL')
        self.assertEqual(setup_stub.STUB.requests[-1][1]['address_id'], 'AL')
        self.finish_job()
        self.browser.wait("!!document.querySelector('#open')")
        self.browser.click('#open')
        self.browser.wait("(async () => !!(await (await fetch('/api/setup/state')).json()).current)()")
        self.browser.open(self.origin + '/')
        self.browser.wait("!!document.querySelector('#mapDialog[open]')")
        self.browser.wait("document.querySelector('[data-map-id=AZ] .s-map-cart-status')?.innerText.includes('Downloading')")
        self.finish_job()
        self.browser.wait("document.querySelector('[data-map-id=FL] .s-map-cart-status')?.innerText.includes('Downloading')")
        self.finish_job()
        self.browser.wait("document.querySelector('.s-map-success')?.innerText.includes('ready')")
        installed = [m['id'] for m in setup_stub.STUB.current['installed_maps']]
        self.assertEqual(sorted(installed), ['AL', 'AZ', 'FL'])
        starts = [body for action, body in setup_stub.STUB.requests if action == 'start']
        self.assertEqual([body['map'] for body in starts], ['AL', 'AZ', 'FL'])
        self.assertEqual([body['address_id'] for body in starts], ['AL', None, 'FL'])
        self.assertIsNone(self.browser.js("localStorage.getItem('lastbook.mapQueue')"))

    def test_skip_map_starts_only_the_library(self):
        self.first_run()
        self.browser.wait("!!document.querySelector('.rp-map svg')")
        self.places('AZ', 'FL')
        self.browser.click('#skipMap')
        self.browser.click('#start')
        self.browser.wait("!!document.querySelector('.s-items')")
        start = next(body for action, body in setup_stub.STUB.requests if action == 'start')
        self.assertIsNone(start['map'])
        self.assertIsNone(start['address_id'])
        self.assertIsNone(self.browser.js("localStorage.getItem('lastbook.mapQueue')"))

    def test_manage_add_and_remove_wait_for_apply_and_confirmation(self):
        self.first_run('manage-ai')
        self.browser.click('#mapCh')
        self.browser.wait("!!document.querySelector('#regionPicker .rp-map svg')")
        self.browser.click('[data-nav="europe"]')
        self.browser.click('[data-place="DE"]')
        self.browser.click('[data-place="PL"]')
        actions = lambda: [a for a, _ in setup_stub.STUB.requests if a in ('start', 'remove-map')]
        self.assertEqual(actions(), [])
        self.browser.click('#mapDownloadAll')
        self.browser.wait("!!document.querySelector('#confirmMapChanges[open]')")
        self.assertEqual(actions(), [])
        self.browser.click('#keepMaps')
        self.assertEqual(actions(), [])
        self.browser.click('#mapDownloadAll')
        self.browser.click('#removeMaps')
        self.browser.wait("document.querySelector('[data-map-id=eu-pl] .s-map-cart-status')?.innerText.includes('Downloading')")
        self.assertEqual(actions(), ['remove-map', 'start'])
        self.finish_job()
        self.browser.wait("!!document.querySelector('.s-map-success')")
        self.assertEqual(sorted(m['id'] for m in setup_stub.STUB.current['installed_maps']), ['CA', 'eu-pl'])

    def test_picker_totals_use_the_setup_size_units(self):
        self.first_run()
        self.browser.wait("!!document.querySelector('.rp-map svg')")
        self.places('AL', 'FL')
        totals = self.browser.js("""({
            computer: document.querySelector('.s-tile b').innerText,
            pickerFree: document.querySelector('.rp-nums span:last-child b').innerText,
            setupNeed: document.querySelector('.s-nums span:nth-child(2) b').innerText,
            pickerNeed: document.querySelector('.rp-nums span:nth-child(3) b').innerText
        })""")
        self.assertEqual(totals['computer'], totals['pickerFree'])
        self.assertEqual(totals['setupNeed'], totals['pickerNeed'])

    def test_route_uses_the_offline_place_finder(self):
        self.first_run('manage')
        self.browser.click('#mapCh')
        self.browser.wait("!!document.querySelector('.rp-route')")
        self.browser.click('.rp-route summary')
        self.browser.js("""['Montgomery', 'Tallahassee'].forEach((name, i) => {
            const input = document.querySelector('[data-route-query="' + i + '"]');
            input.value = name; input.dispatchEvent(new Event('input', {bubbles:true}));
        })""")
        self.browser.click('[data-action=geocode]')
        self.browser.wait("!document.querySelector('[data-action=route]').disabled")
        self.browser.click('[data-action=route]')
        chips = self.browser.js("document.querySelector('.rp-chips').innerText")
        self.assertIn('Alabama', chips)
        self.assertIn('Florida', chips)
        self.assertEqual(sorted(body for action, body in setup_stub.STUB.requests if action == 'places'), ['Montgomery', 'Tallahassee'])
        self.assertFalse(any(a == 'start' for a, _ in setup_stub.STUB.requests))

    def test_medium_note_and_all_without_a_state(self):
        self.first_run()
        self.browser.js("document.querySelector('[name=pack][value=medium]').click()")
        self.browser.wait("!!document.querySelector('.rp-map svg')")
        self.assertIn('Medium includes California', self.browser.js("document.querySelector('#mapBox').innerText"))
        self.assertFalse(self.browser.js("!!document.querySelector('#skipMap')"))
        # All is unpublished in this scenario; make only that fixture pack available.
        setup_stub.STUB.M = __import__('copy').deepcopy(setup_stub.STUB.M)
        next(p for p in setup_stub.STUB.M['packs'] if p['id'] == 'all')['available'] = True
        self.browser.open(self.origin + '/ui/setup.html')
        self.browser.wait("!!document.querySelector('.rp-map svg')")
        self.browser.click('[name=pack][value=all]')
        self.browser.wait("!!document.querySelector('.rp-map svg')")
        self.browser.click('#chFolder')
        self.browser.wait("document.querySelector('#sum').innerText.includes('Big Disk')")
        self.browser.wait("!document.querySelector('#start').disabled")
        self.browser.click('#start')
        self.browser.wait("!!document.querySelector('.s-items')")
        start = next(body for action, body in setup_stub.STUB.requests if action == 'start')
        self.assertEqual(start['pack'], 'all')
        self.assertIsNone(start['map'])
        self.assertIsNone(start['address_id'])

    def test_installed_maps_are_distinct_in_both_themes(self):
        self.first_run('manage-ai')
        self.browser.click('#mapCh')
        self.browser.wait("!!document.querySelector('.rp-map svg')")
        self.places()
        for theme in ('light', 'dark'):
            self.browser.js(f"Appearance.set('{theme}')")
            colors = self.browser.js("""(() => {
              const color = id => {
                const fill = getComputedStyle(document.querySelector('[data-shape="US-' + id + '"]')).fill;
                const ctx = document.createElement('canvas').getContext('2d');
                ctx.fillStyle = fill; ctx.fillRect(0, 0, 1, 1);
                return [...ctx.getImageData(0, 0, 1, 1).data].slice(0, 3);
              };
              return [color('CA'), color('AZ'), parseFloat(getComputedStyle(document.querySelector('[data-shape="US-CA"]')).strokeWidth)];
            })()""")
            difference = sum(abs(a - b) for a, b in zip(colors[0], colors[1]))
            self.assertGreater(difference, 85, (theme, colors))
            self.assertGreaterEqual(colors[2], 2)

    def test_picker_is_present_in_first_run(self):
        self.first_run()
        self.browser.wait("!!document.querySelector('#regionPicker .rp-map svg')")
        self.assertFalse(self.browser.js("!!document.querySelector('#mapSel')"))
        self.assertIn('Free space', self.browser.js("document.querySelector('.rp-footer').innerText"))


if __name__ == '__main__':
    unittest.main()
