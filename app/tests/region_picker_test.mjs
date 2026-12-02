import assert from 'node:assert/strict';
import fs from 'node:fs';
import {createRequire} from 'node:module';
const require = createRequire(import.meta.url);
const corePath = new URL('../../web/region-picker-core.js', import.meta.url);
assert.ok(fs.existsSync(corePath), 'The pure region picker core exists');
const C = require(corePath.pathname);
assert.deepEqual(C.decodeShape([[-10000, 3700, 500, 0, 0, 300, -500, 0, 0, -300]]),
  [[[-100, 37], [-95, 37], [-95, 40], [-100, 40], [-100, 37]]]);
assert(C.pointInPolygon([-98, 38], C.decodeShape([[-10000, 3700, 500, 0, 0, 300, -500, 0]])));
assert(!C.pointInPolygon([-90, 38], C.decodeShape([[-10000, 3700, 500, 0, 0, 300, -500, 0]])));
assert(!C.pointInPolygon([2, 2], [[[0, 0], [4, 0], [4, 4], [0, 4]], [[1, 1], [3, 1], [3, 3], [1, 3]]]), 'Even-odd holes');
assert.deepEqual(C.equalEarth([0, 0]), [0, 0]);
for (const p of [[180, 90], [-180, -90], [42, 20]]) assert(C.equalEarth(p).every(Number.isFinite));
const fit = C.countryFit([-102, 25, -89, 40], 800, 450, 20);
for (const p of [[-102, 25], [-89, 40]]) {
  const [x, y] = fit(p); assert(x >= 19 && x <= 781 && y >= 19 && y <= 431);
}
console.log('Region picker geometry passed.');
const regions = JSON.parse(fs.readFileSync(new URL('fixtures/regions-mini.json', import.meta.url), 'utf8'));
const maps = ['KS', 'MO', 'OK', 'NE', 'TX', 'th', 'sv', 'BR-SP', 'MX-CHH', 'MX-COA'].map(id =>
  ({id, download_bytes: 100, installed_bytes: 200}));
maps.push({id: 'CO', available: false, download_bytes: 500, installed_bytes: 900});
assert.equal(typeof C.createModel, 'function', 'A selection model exists');
const m = C.createModel({regions, maps, freeBytes: 2000, baseNeedBytes: 50, marginBytes: 100});
assert(m.available('US-KS'));
assert(!m.available('US-CO'));
assert(!m.available('BR-RJ'));
assert(!m.available('US'), 'Having available children does not publish a country map');
assert.equal(m.triState('US'), 'none');
m.selectAll('US', true);
assert.equal(m.triState('US'), 'all');
assert.equal(m.triState('north-america'), 'partial');
assert.deepEqual(m.state().add, ['KS', 'MO', 'NE', 'OK', 'TX']);
m.setPlace('US-KS', false);
assert.equal(m.triState('US'), 'partial');
assert.deepEqual(m.state().add, ['MO', 'NE', 'OK', 'TX'], 'Unticking one keeps the rest');
assert.deepEqual(m.state(), {add: ['MO', 'NE', 'OK', 'TX'], remove: [], downloadBytes: 400,
  diskBytes: 800, needBytes: 1350, fits: true});
const tight = C.createModel({regions, maps, selected: ['KS'], baseNeedBytes: 50, marginBytes: 100, freeBytes: 449});
assert.equal(tight.state().needBytes, 450);
assert.equal(tight.state().fits, false);
const exact = C.createModel({regions, maps, selected: ['KS'], baseNeedBytes: 50, marginBytes: 100, freeBytes: 450});
assert.equal(exact.state().fits, true);
const manage = C.createModel({regions, maps, mode: 'manage', installed: ['KS', 'MO'], selected: ['TX'],
  baseNeedBytes: 50, marginBytes: 100, freeBytes: 300});
assert.equal(manage.state().needBytes, 450);
manage.toggle('US-KS');
assert.deepEqual(manage.state(), {add: ['TX'], remove: ['KS'], downloadBytes: 100, diskBytes: 0, needBytes: 250, fits: true});
manage.toggle('US-KS');
assert.deepEqual(manage.state().remove, []);
manage.set({selected: ['MO', 'NE'], installed: ['MO']});
assert.deepEqual(manage.state().add, ['NE']);
assert.deepEqual(manage.state().remove, []);
assert.equal(manage.triState('US-MO'), 'all');
const duplicates = C.createModel({regions, maps, selected: ['KS', 'KS', 'CO', 'unknown'], freeBytes: 1e10, marginBytes: 0});
assert.deepEqual(duplicates.state().add, ['KS']);
assert.equal(duplicates.state().downloadBytes, 100);
console.log('Region picker selection, availability, tri-state and space checks passed.');
assert.equal(typeof m.neighbors, 'function', 'Neighbor shortcut exists');
m.set({selected: ['KS']});
assert.deepEqual(m.neighbors(), ['US-MO', 'US-NE', 'US-OK']);
m.set({selected: ['TX']});
assert(m.neighbors().includes('MX-CHH'));
assert(m.neighbors().includes('MX-COA'));
assert.equal(typeof C.route, 'function', 'Route sampling exists');
assert.deepEqual(C.route(regions, {lat: 31, lon: -100}, {lat: 39, lon: -93}), ['US-TX', 'US-OK', 'US-KS', 'US-MO']);
assert.deepEqual(C.route(regions, {lat: 16, lon: 100}, {lat: 17, lon: 101}), ['TH']);
assert.deepEqual(C.route(regions, {lat: 0, lon: 0}, {lat: 0, lon: 0}), []);
assert.throws(() => C.route(regions, {lat: NaN, lon: 0}, {lat: 0, lon: 0}), /coordinate/i);
assert.equal(C.search(regions, 'sao paulo')[0].id, 'BR-SP');
assert(C.search(regions, 'united states').some(p => p.id === 'US-KS'));
assert(C.search(regions, 'south america').some(p => p.id === 'BR-SP'));
assert.equal(C.search(regions, 'not a place').length, 0);
assert.equal(C.search(regions, '').length, 0);
console.log('Region picker neighbors, routes and accent-insensitive search passed.');
const cityMaps = [...maps, {id: 've-car', title: 'Caracas', country: 'Venezuela', kind: 'region', download_bytes: 300, installed_bytes: 700},
  {id: 'odd-map', title: 'An island', kind: 'country', download_bytes: 20, installed_bytes: 40},
  {id: 'ignore', title: 'Not a map', kind: 'library'}];
const cities = C.createModel({regions, maps: cityMaps, marginBytes: 0, freeBytes: 1000});
const caracas = C.search(regions, 'caracas', cityMaps)[0];
assert(caracas, 'An outline-free city map can be searched');
assert.equal(caracas.countryName, 'Venezuela');
assert(C.search(regions, 'venezuela', cityMaps).some(p => p.id === caracas.id));
cities.toggle(caracas.id);
assert.deepEqual(cities.state(), {add: ['ve-car'], remove: [], downloadBytes: 300, diskBytes: 700, needBytes: 1000, fits: true});
assert.equal(C.search(regions, 'not a map', cityMaps).length, 0);
assert.equal(C.search(regions, 'an island', cityMaps)[0].countryName, '');
console.log('Region picker outline-free manifest maps passed.');
const uiPath = new URL('../../web/region-picker.js', import.meta.url);
assert.ok(fs.existsSync(uiPath), 'The DOM component exists');
const ui = fs.readFileSync(uiPath, 'utf8');
assert(!/https?:|www\./i.test(ui), 'Component stays offline');
const vm = await import('node:vm');
const browser = {window: {}};
vm.runInNewContext(fs.readFileSync(corePath, 'utf8'), browser);
assert.equal(typeof browser.window.RegionPickerCore.createModel, 'function', 'Browser UMD export');
vm.runInNewContext(ui, browser);
assert.equal(typeof browser.window.RegionPicker.mount, 'function');
console.log('Region picker browser exports and offline contract passed.');
const cityInCountry = {id: 'br-city', title: 'City map', country: 'Brazil', kind: 'region', download_bytes: 1, installed_bytes: 2};
const withCity = C.createModel({regions, maps: [...maps, cityInCountry], marginBytes: 0, freeBytes: 10000});
withCity.selectAll('BR');
assert(withCity.state().add.includes('br-city'), 'Country select-all includes outline-free child maps');
withCity.toggle('map:br-city');
assert.equal(withCity.triState('BR'), 'partial', 'Country tri-state includes outline-free children');
const fallback = {window: {}};
vm.runInNewContext(fs.readFileSync(new URL('../../tools/region-picker-demo-data.js', import.meta.url), 'utf8'), fallback);
assert.deepEqual(JSON.parse(JSON.stringify(fallback.window.RegionPickerDemoData.regions)), regions, 'File-safe fallback matches the fixture');
const css = fs.readFileSync(new URL('../../web/region-picker.css', import.meta.url), 'utf8');
assert(!/https?:|www\./i.test(css), 'Picker stylesheet stays offline');
// Optional real-browser checks use only the local harness, without a server or browser packages.
const {spawnSync} = await import('node:child_process');
const chromium = ['chromium-browser', 'chromium', 'google-chrome'].find(command => spawnSync(command, ['--version'], {encoding: 'utf8', timeout: 5000}).status === 0);
if (chromium) {
  for (const theme of ['light', 'dark']) {
    const page = new URL('../../tools/region-picker-demo.html', import.meta.url);
    page.search = '?test=1&theme=' + theme;
    const result = spawnSync(chromium, ['--headless=new', '--no-sandbox', '--disable-gpu', '--disable-background-networking', '--no-first-run', '--no-default-browser-check', '--virtual-time-budget=3000', '--dump-dom', page.href], {encoding: 'utf8', timeout: 20000, maxBuffer: 4 * 1024 * 1024});
    assert.equal(result.status, 0, result.stderr || result.error?.message);
    assert.match(result.stdout, /<body[^>]*data-test="passed"/, result.stdout.match(/<pre id="test-output"[^>]*>([\s\S]*?)<\/pre>/)?.[1] || 'Harness failed to run');
  }
  console.log('Region picker real Chromium DOM checks passed in light and dark mode.');
} else console.log('Region picker DOM checks skipped: Chromium is not installed.');
