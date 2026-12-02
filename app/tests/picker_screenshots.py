"""Capture picker previews without ever running the downloader.

python app/tests/picker_screenshots.py --library /path/to/library --out /path/to/shots
Setup uses the setup stub. Manage reads installed maps from the supplied real library,
but every mutation is refused. Availability and download sizes are labelled fixtures.
"""
import argparse
import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from engine.setup import api, manifest
import setup_stub
from picker_browser import Browser


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--library', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    library = args.library.resolve()
    registry = library / 'derived' / 'geo' / 'maps.json'
    before = registry.read_bytes()
    with tempfile.TemporaryDirectory(prefix='picker-readonly-') as settings:
        service = api.Setup('manage', settings, library.parent, current=library,
                            manifest=manifest.Manifest(bundled={'packs': [], 'maps': [], 'models': []}, remote=None))
        current = service.current_info()
    assert {'KS', 'MO'} <= {m['id'] for m in current['installed_maps']}
    current['folder'] = str(library)
    real = setup_stub.Stub('manage')
    real.current = current
    real.folder = str(library)
    real.M = copy.deepcopy(setup_stub.MANIFEST)
    for installed in current['installed_maps']:
        if not any(m['id'] == installed['id'] for m in real.M['maps']):
            real.M['maps'].append({'id': installed['id'], 'title': installed['title'], 'kind': 'state',
                                  'available': True, 'installed_bytes': installed['bytes'], 'download_bytes': 0})
    free = shutil.disk_usage(library).free
    real.s['hardware']['disks'] = [{'path': '/', 'name': 'Library disk', 'free_bytes': free}]
    mode = ['setup']
    attempted = []

    class ReadOnly(setup_stub.H):
        def do_GET(self):
            if urlparse(self.path).path == '/api/setup/state' and mode[0] == 'manage':
                return self.send(200, real.state())
            super().do_GET()

        def do_POST(self):
            attempted.append(self.path)
            self.send(403, {'error': 'Read-only screenshot preview. No files were changed.'})

    server = ThreadingHTTPServer(('127.0.0.1', 0), ReadOnly)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    browser = Browser(width=1440, height=1100)
    origin = f'http://lastbook.invalid:{server.server_port}'
    paths = []
    try:
        for theme in ('light', 'dark'):
            mode[0] = 'setup'
            setup_stub.STUB = setup_stub.Stub('mac-small')
            browser.open(origin + '/ui/setup.html')
            browser.wait("!!document.querySelector('.rp-map svg')")
            browser.js(f"Appearance.set('{theme}')")
            browser.js("document.querySelector('h1').insertAdjacentHTML('afterend', '<p class=\"s-hint\">Setup preview. Availability and download sizes are test fixtures.</p>')")
            browser.click('[data-nav="north-america"]')
            browser.click('[data-nav="US"]')
            for state in ('AL', 'AZ', 'FL', 'OR'):
                browser.click(f'[data-place="US-{state}"]')
            for view in ('us', 'world'):
                if view == 'world':
                    browser.click('[data-nav="world"]')
                    browser.click('[data-nav="europe"]')
                    browser.click('[data-place="DE"]')
                    browser.click('[data-place="PL"]')
                    browser.click('[data-nav="world"]')
                browser.js('scrollTo(0, 0)')
                assert browser.js("document.querySelector('.rp-footer').getBoundingClientRect().bottom < innerHeight")
                path = args.out / f'setup-{view}-{theme}.png'
                browser.screenshot(path)
                paths.append(str(path))
            mode[0] = 'manage'
            browser.open(origin + '/ui/setup.html#manage-maps')
            browser.wait("!!document.querySelector('.rp-map svg')")
            browser.js(f"Appearance.set('{theme}')")
            browser.js("document.querySelector('#mapDialogTitle').insertAdjacentHTML('afterend', '<p class=\"s-hint\">Installed maps read from the real library. Other availability and sizes are test fixtures.</p>')")
            browser.click('[data-nav="north-america"]')
            browser.click('[data-nav="US"]')
            assert browser.js("document.querySelector('[data-row=\"US-KS\"]').classList.contains('installed')")
            assert browser.js("document.querySelector('[data-row=\"US-MO\"]').classList.contains('installed')")
            browser.click('[data-place="US-KS"]')
            browser.click('[data-place="US-AZ"]')
            assert browser.js("document.querySelector('[data-row=\"US-KS\"]').classList.contains('remove')")
            assert browser.js("document.querySelector('#mapDownloadAll').getBoundingClientRect().bottom < innerHeight")
            path = args.out / f'manage-{theme}.png'
            browser.screenshot(path)
            paths.append(str(path))
            browser.click('#mapDownloadAll')
            browser.wait("!!document.querySelector('#confirmMapChanges[open]')")
            path = args.out / f'remove-confirm-{theme}.png'
            browser.screenshot(path)
            paths.append(str(path))
            browser.click('#keepMaps')
    finally:
        browser.close()
        server.shutdown()
        server.server_close()
        worker.join()
    assert not attempted, attempted
    assert registry.read_bytes() == before, 'The real library registry changed'
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / 'screenshots.json').write_text(json.dumps({'screenshots': paths, 'installed': current['installed_maps'],
        'mutations_attempted': attempted, 'registry_unchanged': True}, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(paths, indent=2))


if __name__ == '__main__':
    main()
