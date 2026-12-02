import assert from 'node:assert/strict';
import fs from 'node:fs';
import {createRequire} from 'node:module';
const require = createRequire(import.meta.url);
const corePath = new URL('../../web/region-picker-core.js', import.meta.url);
assert.ok(fs.existsSync(corePath), 'The pure region picker core exists');
const C = require(corePath.pathname);
const createI18n = require(new URL('../../web/i18n-core.js', import.meta.url).pathname);
const catalogs = Object.fromEntries(['en', 'zh-Hans', 'vi'].map(locale => [locale,
  JSON.parse(fs.readFileSync(new URL('../../translations/desktop/' + locale + '.json', import.meta.url), 'utf8'))]));
const translator = createI18n({catalogs});
for (const locale of ['en', 'zh-Hans']) {
  translator.usePreferredLocales(locale);
  for (const count of [0, 1, 2]) {
    assert.deepEqual(translator.resolve('regionPicker.selectedCount', {count}), {
      text: count + (count === 1 ? ' place selected' : ' places selected'), locale: 'en'
    }, locale + ' resolves the picker count through the English catalogue');
  }
}
translator.usePreferredLocales('vi');
for (const count of [0, 1, 2]) assert.equal(translator.t('regionPicker.selectedCount', {count}), 'Đã chọn ' + count + ' địa điểm');
console.log('Picker catalogue counts and untranslated sample fallback passed.');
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
assert.equal(typeof C.unwrapShape, 'function', 'Dateline-aware geometry is available');
const seam = [[[178, -18], [-179, -18], [-179, -16], [178, -16], [178, -18]]];
const unwrapped = C.unwrapShape(seam);
assert(Math.max(...unwrapped.flat().map(p => p[0])) - Math.min(...unwrapped.flat().map(p => p[0])) < 4, 'Fiji-like rings fit across the antimeridian');
assert.deepEqual(seam[0][1], [-179, -18], 'Unwrapping does not mutate source coordinates');
const real = JSON.parse(fs.readFileSync(new URL('../../web/regions.json', import.meta.url), 'utf8'));
for (const id of ['FJ', 'RU']) {
  const rings = C.unwrapShape(C.decodeShape(real.countries[id].shape));
  const lons = rings.flat().map(p => p[0]);
  assert(Math.max(...lons) - Math.min(...lons) < 200, id + ' fits without the near-global dateline box');
}
for (const [level, id] of [['world',''], ['continent','north-america'], ['country','US'], ['country','BR'], ['country','MX'], ['country','CA']]) {
  const layout = C.mapLayout(real, level, id, 900, 520);
  const points = layout.shapes.flatMap(s => s.rings.flat());
  assert(points.length > 0);
  for (const [x,y] of points) assert(x >= -0.1 && x <= 900.1 && y >= -0.1 && y <= 520.1, id + ' stays in its canvas');
  const width = Math.max(...points.map(p=>p[0])) - Math.min(...points.map(p=>p[0]));
  const height = Math.max(...points.map(p=>p[1])) - Math.min(...points.map(p=>p[1]));
  assert(width > 500 && height > 350, id + ' fills its canvas');
  if (id === 'north-america') {
    assert(!layout.insets.some(i => i.id === 'UM'), 'No empty Other islands inset');
    const canada=layout.shapes.find(s=>s.id==='CA').rings.flat();
    assert(Math.max(...canada.map(p=>p[0]))-Math.min(...canada.map(p=>p[0]))>400, 'Pacific outlying islands do not shrink North America');
  }
  if (id === 'US') {
    assert.deepEqual(layout.insets.map(i=>i.id), ['US-AK','US-HI','US-PR']);
    const hawaii=layout.shapes.find(s=>s.id==='US-HI');
    assert(Math.max(...hawaii.rings.map(r=>Math.max(...r.map(p=>p[0]))-Math.min(...r.map(p=>p[0]))))>15, 'Hawaii inset keeps the main islands readable');
    const mainland = layout.shapes.filter(s=>!['US-AK','US-HI','US-PR'].includes(s.id)).flatMap(s=>s.rings.flat());
    assert(Math.max(...mainland.map(p=>p[0])) - Math.min(...mainland.map(p=>p[0])) > 600, 'Contiguous US is not shrunk by Alaska');
  }
}
const europe = C.mapLayout(real, 'continent', 'europe', 900, 520);
const germany = europe.shapes.find(s => s.id === 'DE').rings.flat();
assert(Math.max(...germany.map(p => p[0])) - Math.min(...germany.map(p => p[0])) >= 65,
  'Germany is readable in Europe, not shrunk by overseas territories or eastern Russia');
assert(europe.fitBox[2] - europe.fitBox[0] <= 90, 'Europe fit spans at most 90 degrees');
for (const id of ['europe','asia','africa','oceania','south-america']) {
  const layout = C.mapLayout(real, 'continent', id, 900, 520);
  for (const [x,y] of layout.shapes.flatMap(s => s.rings.flat()))
    assert(x >= -0.1 && x <= 900.1 && y >= -0.1 && y <= 520.1, id + ' stays in its canvas');
}
console.log('Real outline fit, antimeridian and US inset checks passed.');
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
assert.deepEqual(m.listIds('world'), ['north-america','south-america','asia']);
assert.deepEqual(m.listIds('continent','north-america'), ['US','MX','SV']);
assert.deepEqual(m.listIds('country','US'), regions.countries.US.children);
assert.equal(m.renderState('US'), 'available');
m.setPlace('US-KS',true);
assert.equal(m.renderState('US'), 'partial', 'Part-selected country is striped, not solid');
assert.equal(m.renderState('north-america'), 'partial');
m.setPlace('US-KS',false);
m.selectAll('US', true);
assert.equal(m.triState('US'), 'all');
assert.equal(m.renderState('US'), 'selected', 'All available children give a solid country');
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
assert.deepEqual(manage.state(), {add: ['TX'], remove: ['KS'], downloadBytes: 100, diskBytes: 0, needBytes: 450, fits: false});
manage.toggle('US-KS');
assert.deepEqual(manage.state().remove, []);
manage.set({selected: ['MO', 'NE'], installed: ['MO']});
assert.deepEqual(manage.state().add, ['NE']);
assert.deepEqual(manage.state().remove, []);
assert.equal(manage.triState('US-MO'), 'all');
const duplicates = C.createModel({regions, maps, selected: ['KS', 'KS', 'CO', 'unknown'], freeBytes: 1e10, marginBytes: 0});
assert.deepEqual(duplicates.state().add, ['KS']);
assert.equal(duplicates.state().downloadBytes, 100);
const locked = C.createModel({regions,maps,mode:'manage',installed:['KS'],locked:['KS']});
locked.toggle('US-KS');
assert.deepEqual(locked.state().remove, [], 'Bundled map cannot be removed');
for (const freeBytes of [0,100,null,undefined]) {
  const removal = C.createModel({regions,maps,mode:'manage',installed:['KS'],freeBytes});
  removal.toggle('US-KS');
  assert.equal(removal.state().needBytes,0,'Pure removal needs no staging space');
  assert.equal(removal.state().fits,true,'Pure removal works on full disks or unknown free space');
  removal.set({freeBytes:20,baseNeedBytes:999,marginBytes:888});
  assert.deepEqual(removal.state().remove,['KS'],'Space updates preserve removal');
  assert.equal(removal.state().needBytes,1887,'External staging work still needs its reserve');
  assert.equal(removal.state().fits,false);
  removal.set({baseNeedBytes:0});
  assert.equal(removal.state().needBytes,0,'Removing the external work restores pure removal');
  assert.equal(removal.state().fits,true);
}
for (const baseNeedBytes of [2e9,5e9]) {
  for (const freeBytes of [0,1e9,null]) {
    const addressOnly = C.createModel({regions,maps,mode:'manage',installed:['KS'],baseNeedBytes,freeBytes});
    assert.deepEqual(addressOnly.state().add,[]);
    assert.equal(addressOnly.state().needBytes,baseNeedBytes+2e9,'Address-only work needs space and reserve');
    assert.equal(addressOnly.state().fits,freeBytes===null?null:false);
    addressOnly.toggle('US-KS');
    assert.equal(addressOnly.state().needBytes,baseNeedBytes+2e9,'Removal does not pay for staging');
  }
}
const unknown=C.createModel({regions,maps,selected:['KS'],freeBytes:null,marginBytes:0});
assert.equal(unknown.state().fits,null,'Unknown free space is not a refusal');
unknown.set({freeBytes:400,baseNeedBytes:50,marginBytes:100});
assert.equal(unknown.state().needBytes,450);
assert.equal(unknown.state().fits,false);
unknown.set({freeBytes:450});
assert.equal(unknown.state().fits,true);
locked.set({locked:[]});locked.toggle('US-KS');
assert.deepEqual(locked.state().remove,['KS'],'Locks can be updated without a remount');
locked.set({locked:['KS']});
assert.deepEqual(locked.state().remove,[],'Newly locked installed map is kept');
console.log('Region picker selection, availability, tri-state and space checks passed.');
const wholeData=structuredClone(regions);wholeData.countries.US.map_ids=['us'];
const whole=C.createModel({regions:wholeData,maps:[...maps,{id:'us',kind:'country',download_bytes:1,installed_bytes:2}],selected:['us'],freeBytes:1e12});
assert.equal(whole.triState('US'),'all','A selected whole-country map covers the country');
assert.equal(whole.renderState('US'),'selected');
assert(whole.listIds('country','US').includes('US'));
whole.selectAll('US', false);
assert.deepEqual(whole.state().add, [], 'Unchecking the group also unchecks its whole-country map');
const wholeManage=C.createModel({regions:wholeData,maps:[...maps,{id:'us'}],mode:'manage',installed:['us']});
wholeManage.selectAll('US',false);
assert.deepEqual(wholeManage.state().remove,['us'], 'Country group can remove an installed whole-country map');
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
const territoryMaps = ['PR','GU','VI','AS','MP'].map(id => ({id,kind:'state'}));
const territories = C.createModel({regions:real,maps:territoryMaps});
for (const id of ['PR','GU','VI','AS','MP']) {
  assert(territories.available(id), id + ' uses its US territory manifest id');
  const hits = C.search(real, real.countries[id].name, territoryMaps).filter(p => p.name === real.countries[id].name);
  assert.equal(hits.length, 1, id + ' is one search result');
}
assert(territories.available('US-PR'));
const puertoRoute = C.route(real, {lat:25.76,lon:-80.19}, {lat:18.4655,lon:-66.1057});
const puertoHits = puertoRoute.filter(id => ['PR','US-PR'].includes(id));
assert.equal(puertoHits.length, 1, 'Miami to San Juan reports Puerto Rico once');
assert(territories.available(puertoHits[0]), 'Puerto Rico is added, never also unavailable');
const overlapping = structuredClone(real);
for (const id of ['GU','VI','AS','MP']) {
  overlapping.regions['US-'+id] = {...overlapping.countries[id],country:'US',map_ids:[id]};
  const box = overlapping.countries[id].box;
  const points = C.decodeShape(overlapping.countries[id].shape).flat();
  const point = points.find(p => C.pointInPolygon(p,C.decodeShape(overlapping.countries[id].shape))) || [box[0],box[1]];
  assert.equal(C.search(overlapping, overlapping.countries[id].name).filter(p => p.name===overlapping.countries[id].name).length, 1, id+' aliases deduplicate');
  const route = C.route(overlapping,{lon:point[0],lat:point[1]},{lon:point[0],lat:point[1]});
  assert.equal(route.filter(k => [id,'US-'+id].includes(k)).length,1,id+' overlapping route deduplicates');
}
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
    const result = spawnSync(chromium, ['--headless=new', '--no-sandbox', '--disable-gpu', '--disable-background-networking', '--no-first-run', '--no-default-browser-check', '--virtual-time-budget=3000', '--window-size=1300,1000', '--dump-dom', page.href], {encoding: 'utf8', timeout: 20000, maxBuffer: 4 * 1024 * 1024});
    assert.equal(result.status, 0, result.stderr || result.error?.message);
    assert.match(result.stdout, /<body[^>]*data-test="passed"/, result.stdout.match(/<pre id="test-output"[^>]*>([\s\S]*?)<\/pre>/)?.[1] || 'Harness failed to run');
  }
  console.log('Region picker real Chromium DOM checks passed in light and dark mode.');
} else console.log('Region picker DOM checks skipped: Chromium is not installed.');
