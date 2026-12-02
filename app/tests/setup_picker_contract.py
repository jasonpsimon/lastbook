"""Setup's picker integration in Chromium with a contract stub, not a second picker implementation.

Kept in test_setup's suite so the branch's documented test command runs these checks.
All API replies come from setup_stub; nothing downloads or touches a real library.
"""
import copy
import json
import os
import shutil
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.parse import urlparse

from app.tests import picker_browser, setup_stub


PICKER = r"""
window.pickerMounts = [];
window.RegionPicker = {mount(host, options) {
  const instance = {
    options, changes: [], destroyed: false,
    value: {add: [...options.selected], remove: [], downloadBytes: 0, diskBytes: 0, needBytes: 0, fits: true},
    state() { return this.value },
    emit(next) { this.value = {...this.value, ...next}; this.options.onChange(this.value) },
    set(next) {
      this.changes.push(next); Object.assign(this.options, next);
      this.emit('selected' in next ? {add: [...next.selected]} : {});
    },
    destroy() { this.destroyed = true }
  };
  pickerMounts.push(instance);
  window.picker = instance;
  host.textContent = 'Picker contract stub';
  instance.emit({});
  return instance;
}};
"""


class Handler(setup_stub.H):
    outlines_fail = False

    def do_GET(self):
        path = urlparse(self.path).path
        if path == '/ui/region-picker.js':
            return self.send(200, PICKER.encode('utf-8'), 'text/javascript')
        if path == '/ui/regions.json' and self.outlines_fail:
            return self.send(500, {'error': 'Fixture outlines are unavailable.'})
        if path == '/api/places':
            return self.send(200, [dict(name='Springfield', detail='Illinois', lat=39.8, lon=-89.6),
                                   dict(name='Springfield', lat=44.0, lon=-123.0)])
        return super().do_GET()


@unittest.skipUnless(os.name == 'posix' and picker_browser.CHROMIUM and shutil.which('bash'), 'needs Chromium and bash')
class SetupPickerContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()
        cls.origin = f'http://lastbook.invalid:{cls.server.server_port}'
        cls.browser = picker_browser.Browser()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.server.shutdown()
        cls.server.server_close()
        cls.worker.join()

    def setUp(self):
        Handler.outlines_fail = False
        if self.browser.js("location.protocol !== 'about:'"):
            self.browser.js('localStorage.clear()')
        setup_stub.STUB = setup_stub.Stub('mac')
        setup_stub.STUB.M = copy.deepcopy(setup_stub.STUB.M)

    def open(self, scenario=None):
        if scenario:
            setup_stub.STUB = setup_stub.Stub(scenario)
            setup_stub.STUB.M = copy.deepcopy(setup_stub.STUB.M)
        self.browser.open(self.origin + '/ui/setup.html')
        self.browser.wait("!!document.querySelector('#start, #mapCh')")
        if not Handler.outlines_fail and not setup_stub.STUB.current:
            self.browser.wait('pickerMounts.length === 1')

    def manage(self, scenario='manage-ai'):
        self.open(scenario)
        self.browser.click('#mapCh')
        self.browser.wait('pickerMounts.length === 1')

    def test_manage_locks_current_and_manifest_bundled_maps(self):
        self.manage()
        self.assertEqual(self.browser.js('picker.options.locked'), ['CA'])
        self.assertNotIn('eu-de', self.browser.js('picker.options.locked'))
        self.browser.click('#closeMapDialog')
        setup_stub.STUB.current = copy.deepcopy(setup_stub.SCENARIOS['manage-all']['current'])
        for entry in setup_stub.STUB.M['maps']:
            if entry['kind'] == 'state' and len(entry['id']) == 2:
                entry['included'] = True
        self.open()
        self.browser.click('#mapCh')
        self.browser.wait('pickerMounts.length === 1')
        expected = ['us'] + [m['id'] for m in setup_stub.STUB.M['maps'] if m.get('included')]
        self.assertEqual(set(self.browser.js('picker.options.locked')), set(expected))

    def test_ai_toggle_preserves_the_picker_and_selection(self):
        self.open()
        self.browser.js("window.originalPicker = picker; picker.set({selected:['AZ','FL']})")
        base = self.browser.js('picker.options.baseNeedBytes')
        ai = setup_stub.STUB.M['models'][0]['size']
        self.browser.click('#aiBox')
        self.assertTrue(self.browser.js('picker === originalPicker && !originalPicker.destroyed && pickerMounts.length === 1'))
        self.assertEqual(self.browser.js('picker.state().add'), ['AZ', 'FL'])
        self.assertEqual(self.browser.js('picker.options.baseNeedBytes'), base - ai)
        self.assertTrue(self.browser.js('picker.changes.length >= 2'))
        self.browser.click('#aiBox')
        self.assertEqual(self.browser.js('picker.options.baseNeedBytes'), base)

    def test_folder_change_preserves_the_picker_and_selection(self):
        self.open()
        self.browser.js("window.originalPicker = picker; picker.set({selected:['AZ','FL']})")
        self.browser.click('#chFolder')
        self.browser.wait("document.querySelector('#sum').innerText.includes('Big Disk')")
        self.assertTrue(self.browser.js('picker === originalPicker && !originalPicker.destroyed && pickerMounts.length === 1'))
        self.assertEqual(self.browser.js('picker.state().add'), ['AZ', 'FL'])
        self.assertEqual(self.browser.js('picker.options.freeBytes'), 1800e9)

    def test_skip_map_starts_when_the_picker_cannot_load(self):
        Handler.outlines_fail = True
        self.open()
        self.browser.wait("!!document.querySelector('#regionPicker [role=alert]')")
        self.assertTrue(self.browser.js("document.querySelector('#start').disabled"))
        self.browser.click('#skipMap')
        self.assertFalse(self.browser.js("document.querySelector('#start').disabled"))
        self.browser.click('#start')
        self.browser.wait("!!document.querySelector('.s-items')")
        starts = [body for action, body in setup_stub.STUB.requests if action == 'start']
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0]['pack'], 'small')
        self.assertIsNone(starts[0]['map'])
        self.assertIsNone(starts[0]['address_id'])

    def test_pure_removal_is_allowed_with_low_or_unknown_space(self):
        for fits in (False, None):
            with self.subTest(fits=fits):
                self.manage()
                self.browser.js('window.removalPicker = picker; picker.emit({add:[], remove:["eu-de"], fits:' + json.dumps(fits) + '})')
                self.assertFalse(self.browser.js("document.querySelector('#mapDownloadAll').disabled"))
                self.browser.click('#mapDownloadAll')
                self.browser.wait("!!document.querySelector('#confirmMapChanges[open]')")
                self.browser.click('#removeMaps')
                self.browser.wait("document.querySelector('#mapHint').innerText.includes('were removed')")
                self.assertIs(self.browser.js('removalPicker.changes.at(-1).routeEnabled'), True)
                self.assertNotIn('eu-de', [m['id'] for m in setup_stub.STUB.current['installed_maps']])
                self.assertFalse(any(action == 'start' for action, _ in setup_stub.STUB.requests))

    def test_unknown_space_allows_download_but_insufficient_space_does_not(self):
        self.manage()
        self.browser.js('picker.emit({add:["AZ"], remove:[], fits:false})')
        self.assertTrue(self.browser.js("document.querySelector('#mapDownloadAll').disabled"))
        self.browser.js('document.querySelector("#mapDownloadAll").onclick()')
        self.assertFalse(any(action == 'start' for action, _ in setup_stub.STUB.requests))
        self.browser.js('picker.emit({fits:null})')
        self.assertFalse(self.browser.js("document.querySelector('#mapDownloadAll').disabled"))
        self.browser.click('#mapDownloadAll')
        self.browser.wait("!!document.querySelector('[data-map-id=AZ]')")
        self.browser.wait("document.querySelector('[data-map-id=AZ]').innerText.includes('Downloading')")
        self.assertTrue(any(action == 'start' and body['map'] == 'AZ' for action, body in setup_stub.STUB.requests))

    def test_offline_places_include_region_details(self):
        self.open()
        names = self.browser.js("picker.options.geocode('Springfield').then(results => results.map(p => p.name))")
        self.assertEqual(names, ['Springfield — Illinois', 'Springfield'])

    def test_route_availability_tracks_the_installed_library(self):
        self.open()
        self.assertIs(self.browser.js('picker.options.routeEnabled'), False)
        self.assertEqual(self.browser.js('picker.options.routeDisabledText'), 'Available after a library is installed')
        self.browser.click('#skipMap')
        self.browser.click('#start')
        self.browser.wait("!!document.querySelector('.s-items')")
        assert setup_stub.STUB.job is not None
        for item in setup_stub.STUB.job['items']:
            item['state'] = 'done'
        setup_stub.STUB.job['state'] = 'done'
        self.browser.wait("!!document.querySelector('#open')")
        self.browser.click('#open')
        self.browser.wait("(async () => !!(await (await fetch('/api/setup/state')).json()).current)()")
        self.browser.open(self.origin + '/ui/setup.html')
        self.browser.wait("!!document.querySelector('#mapCh')")
        self.browser.click('#mapCh')
        self.browser.wait('pickerMounts.length === 1')
        self.assertIs(self.browser.js('picker.options.routeEnabled'), True)
        self.open('manage')
        self.browser.click('#addAi')
        self.browser.wait('pickerMounts.length === 1')
        self.browser.click('#aiBox')
        self.assertIs(self.browser.js('picker.changes.at(-1).routeEnabled'), True)

    def test_unknown_disk_is_passed_as_null(self):
        setup_stub.STUB.s['hardware']['disks'] = []
        self.open()
        self.assertIsNone(self.browser.js('picker.options.freeBytes'))
        self.assertTrue(self.browser.js('picker.options.freeBytes === null'))
