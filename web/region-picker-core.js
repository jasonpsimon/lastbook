/* Pure geometry and selection logic. Coordinates are [longitude, latitude], in degrees. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.RegionPickerCore = factory();
}(typeof window === 'object' ? window : globalThis, function () {
  'use strict';
  const rad = Math.PI / 180;
  function decodeShape(shape) {
    return (shape || []).map(ring => {
      let x = 0, y = 0;
      const points = [];
      for (let i = 0; i + 1 < ring.length; i += 2) {
        x += ring[i]; y += ring[i + 1]; points.push([x / 100, y / 100]);
      }
      return points;
    });
  }
  function equalEarth([lon, lat]) {
    const a1 = 1.340264, a2 = -0.081106, a3 = 0.000893, a4 = 0.003796;
    const theta = Math.asin(Math.sqrt(3) / 2 * Math.sin(lat * rad));
    const t2 = theta * theta, t6 = t2 * t2 * t2;
    return [2 * Math.sqrt(3) * lon * rad * Math.cos(theta) /
      (3 * (a1 + 3 * a2 * t2 + t6 * (7 * a3 + 9 * a4 * t2))),
    -theta * (a1 + a2 * t2 + t6 * (a3 + a4 * t2)) || 0];
  }
  function fitProjection(points, project, width, height, padding = 20) {
    const ps = points.map(project);
    if (!ps.length) return () => [width / 2, height / 2];
    let w = Infinity, s = Infinity, e = -Infinity, n = -Infinity;
    for (const [x, y] of ps) { w = Math.min(w, x); s = Math.min(s, y); e = Math.max(e, x); n = Math.max(n, y) }
    const scale = Math.min((width - 2 * padding) / Math.max(e - w, 1e-9),
      (height - 2 * padding) / Math.max(n - s, 1e-9));
    return p => { const [x, y] = project(p); return [width / 2 + (x - (w + e) / 2) * scale, height / 2 + (y - (s + n) / 2) * scale] };
  }
  function countryFit(box, width, height, padding = 20) {
    const [w, s, e, n] = box, cos = Math.max(0.01, Math.cos((s + n) / 2 * rad));
    return fitProjection([[w, s], [e, n]], ([lon, lat]) => [lon * cos, -lat], width, height, padding);
  }
  function pointInPolygon([x, y], rings) {
    let inside = false;
    for (const ring of rings) {
      for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
        const [xi, yi] = ring[i], [xj, yj] = ring[j];
        if ((yi > y) !== (yj > y) && x < (xj - xi) * (y - yi) / (yj - yi) + xi) inside = !inside;
      }
    }
    return inside;
  }
  function extraPlaces(data, maps) {
    const known = new Set(Object.values({...data.countries, ...data.regions}).flatMap(p => p.map_ids || []));
    return Object.fromEntries(maps.filter(m => !known.has(m.id) && ['state', 'country', 'region'].includes(m.kind)).map(m => {
      const country = Object.entries(data.countries).find(([id, p]) => id === m.country || p.name === m.country);
      return ['map:' + m.id, {name: m.title || m.id, map_ids: [m.id], country: country?.[0],
        countryName: country?.[1].name || m.country || '', continent: country?.[1].continent, extra: true}];
    }));
  }
  function createModel(opts) {
    const data = opts.regions, maps = new Map((opts.maps || []).map(m => [m.id, m]));
    const continents = new Map(data.continents.map(c => [c.id, c]));
    const extras = extraPlaces(data, opts.maps || []);
    const places = {...data.countries, ...data.regions, ...extras};
    let installed = new Set(), add = new Set(), remove = new Set();
    const mode = opts.mode || 'setup';
    const bytes = (id, key) => Math.max(0, Number((maps.get(id) || {})[key]) || 0);
    const allMapIds = new Set(Object.values(places).flatMap(p => p.map_ids || []));
    const availableIds = id => (places[id]?.map_ids || []).filter(k => maps.has(k) && maps.get(k).available !== false);
    // Several map ids may publish the same place. Prefer an installed one, otherwise the first available one.
    const mapId = id => (places[id]?.map_ids || []).find(k => installed.has(k)) || availableIds(id)[0];
    const available = id => availableIds(id).length > 0;
    const actionable = id => available(id) || (mode === 'manage' && (places[id]?.map_ids || []).some(k => installed.has(k)));
    function leafIds(id) {
      const continent = continents.get(id);
      if (continent) return continent.countries.flatMap(leafIds);
      const p = places[id];
      if (!p) return [];
      const base = p.children?.length ? p.children.slice() : [id];
      return data.countries[id] ? base.concat(Object.keys(extras).filter(k => extras[k].country === id)) : base;
    }
    const chosen = id => {
      const k = mapId(id);
      return !!k && (add.has(k) || (installed.has(k) && !remove.has(k)));
    };
    function triState(id) {
      const ids = leafIds(id).filter(actionable), n = ids.filter(chosen).length;
      return n === 0 ? 'none' : n === ids.length ? 'all' : 'partial';
    }
    function setPlace(id, want) {
      const k = mapId(id);
      if (!k || !actionable(id)) return;
      if (installed.has(k)) {
        if (mode === 'manage') { if (want) remove.delete(k); else remove.add(k) }
      } else { if (want && available(id)) add.add(k); else add.delete(k) }
    }
    function selectAll(id, want = true) { leafIds(id).forEach(k => setPlace(k, want)) }
    function set(next) {
      if (next.installed !== undefined) installed = new Set(next.installed);
      if (next.selected !== undefined) add = new Set(next.selected);
      add = new Set([...add].filter(k => allMapIds.has(k) && !installed.has(k) && maps.has(k) && maps.get(k).available !== false));
      remove = new Set();
    }
    function state() {
      const sum = (ids, key) => [...ids].reduce((n, k) => n + bytes(k, key), 0);
      const downloadBytes = sum(add, 'download_bytes'), addedDisk = sum(add, 'installed_bytes');
      const freed = sum(remove, 'installed_bytes');
      const needBytes = Math.max(0, (opts.baseNeedBytes ?? 0) + downloadBytes + addedDisk + (opts.marginBytes ?? 2e9) - freed);
      return {add: [...add].sort(), remove: [...remove].sort(), downloadBytes,
        diskBytes: addedDisk - freed, needBytes, fits: opts.freeBytes != null && needBytes <= opts.freeBytes};
    }
    function neighbors() {
      const result = new Set();
      for (const [id, p] of Object.entries(places)) {
        if (!chosen(id)) continue;
        for (const n of p.neighbors || []) {
          for (const k of leafIds(n)) if (available(k) && !chosen(k)) result.add(k);
        }
      }
      return [...result].sort();
    }
    set({selected: opts.selected || [], installed: opts.installed || []});
    return {data, places, extras, maps, mode, available, actionable, availableIds, mapId, leafIds, chosen, triState, neighbors,
      setPlace, selectAll, set, state, toggle: id => setPlace(id, !chosen(id)),
      isInstalled: id => (places[id]?.map_ids || []).some(k => installed.has(k)),
      isRemoved: id => (places[id]?.map_ids || []).some(k => remove.has(k)),
      sizes: id => ({downloadBytes: bytes(mapId(id), 'download_bytes'), diskBytes: bytes(mapId(id), 'installed_bytes')})};
  }
  // Great-circle interpolation. Adjacent samples are at most ten kilometres apart.
  function route(data, from, to) {
    for (const p of [from, to]) if (!Number.isFinite(p.lat) || !Number.isFinite(p.lon) || Math.abs(p.lat) > 90 || Math.abs(p.lon) > 180) throw new Error('Invalid route coordinate');
    const vector = p => [Math.cos(p.lat * rad) * Math.cos(p.lon * rad), Math.cos(p.lat * rad) * Math.sin(p.lon * rad), Math.sin(p.lat * rad)];
    const a = vector(from), b = vector(to);
    const dot = Math.max(-1, Math.min(1, a.reduce((s, x, i) => s + x * b[i], 0)));
    const angle = Math.acos(dot), steps = Math.max(1, Math.ceil(angle * 6371.009 / 10));
    // An orthogonal tangent also gives an unambiguous semicircle for antipodal endpoints.
    let tangent = b.map((x, i) => x - dot * a[i]);
    let length = Math.hypot(...tangent);
    if (length < 1e-10) {
      const axis = Math.abs(a[2]) < 0.9 ? [0, 0, 1] : [1, 0, 0];
      const d = axis.reduce((s, x, i) => s + x * a[i], 0);
      tangent = axis.map((x, i) => x - d * a[i]); length = Math.hypot(...tangent);
    }
    tangent = tangent.map(x => x / length);
    const candidates = [...Object.entries(data.regions), ...Object.entries(data.countries).filter(([, p]) => !p.children?.length)]
      .map(([id, p]) => ({id, box: p.box, rings: decodeShape(p.shape)}));
    const found = new Set();
    for (let i = 0; i <= steps; i++) {
      const t = angle * i / steps;
      const v = a.map((x, j) => x * Math.cos(t) + tangent[j] * Math.sin(t));
      const point = i === steps ? [to.lon, to.lat] : [Math.atan2(v[1], v[0]) / rad, Math.atan2(v[2], Math.hypot(v[0], v[1])) / rad];
      for (const p of candidates) {
        const [w, s, e, n] = p.box;
        if (!found.has(p.id) && point[0] >= w && point[0] <= e && point[1] >= s && point[1] <= n && pointInPolygon(point, p.rings)) found.add(p.id);
      }
    }
    return [...found];
  }
  const normalize = text => String(text).normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
  function search(data, query, maps = []) {
    const q = normalize(query).trim();
    if (!q) return [];
    const continents = Object.fromEntries(data.continents.map(c => [c.id, c]));
    const hits = [];
    for (const c of data.continents) if (normalize(c.name).includes(q)) hits.push({id: c.id, name: c.name, type: 'continent'});
    for (const [id, p] of Object.entries({...data.countries, ...data.regions, ...extraPlaces(data, maps)})) {
      const country = p.country ? data.countries[p.country] : p;
      const continent = continents[country.continent];
      if (normalize([p.name, p.countryName, country.name, continent?.name].join(' ')).includes(q)) hits.push({id, name: p.name, type: p.extra ? 'map' : p.country ? 'region' : 'country', country: p.country, countryName: p.countryName, continent: country.continent});
    }
    return hits.sort((a, b) => Number(normalize(b.name).includes(q)) - Number(normalize(a.name).includes(q)) || a.name.localeCompare(b.name));
  }
  return {decodeShape, equalEarth, fitProjection, countryFit, pointInPolygon, createModel, route, search};
}));
