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
    const [w, s, e, n] = box;
    // Cap the standard parallel for polar countries so their mainland stays readable.
    const parallel = Math.max(-55, Math.min(55, (s+n)/2));
    const cos = Math.max(0.01, Math.cos(parallel * rad));
    return fitProjection([[w, s], [e, n]], ([lon, lat]) => [lon * cos, -lat], width, height, padding);
  }
  // Use the shortest circular longitude interval, then keep each ring continuous.
  function unwrapShape(rings) {
    const lons = rings.flat().map(p => ((p[0] % 360) + 360) % 360).sort((a,b) => a-b);
    if (!lons.length) return [];
    let gap = -1, start = lons[0];
    for (let i=0; i<lons.length; i++) {
      const next = i+1 < lons.length ? lons[i+1] : lons[0]+360;
      if (next-lons[i] > gap) { gap=next-lons[i]; start=next%360 }
    }
    const rawCenter = start + (360-gap)/2;
    const center = rawCenter - 360*Math.round(rawCenter/360);
    return rings.map(ring => {
      let previous = center;
      const result = ring.map(([lon,lat]) => { const x=lon+360*Math.round((previous-lon)/360); previous=x; return [x,lat] });
      const mean = result.reduce((n,p)=>n+p[0],0)/Math.max(1,result.length);
      const shift = 360*Math.round((center-mean)/360);
      return result.map(([x,y])=>[x+shift,y]);
    });
  }
  function boundsOf(points) {
    const box = [Infinity,Infinity,-Infinity,-Infinity];
    for (const [x,y] of points) { box[0]=Math.min(box[0],x); box[1]=Math.min(box[1],y); box[2]=Math.max(box[2],x); box[3]=Math.max(box[3],y) }
    return box;
  }
  // Clip copies at the world seam instead of drawing an edge through the map.
  function worldShape(rings) {
    function clip(ring, edge, keepRight) {
      const result=[];
      for (let i=0; i<ring.length; i++) {
        const a=ring[i], b=ring[(i+1)%ring.length], ain=keepRight?a[0]>=edge:a[0]<=edge, bin=keepRight?b[0]>=edge:b[0]<=edge;
        if (ain) result.push(a);
        if (ain!==bin) { const t=(edge-a[0])/(b[0]-a[0]); result.push([edge,a[1]+t*(b[1]-a[1])]) }
      }
      return result;
    }
    const result=[];
    for (const ring of unwrapShape(rings)) {
      const box=boundsOf(ring);
      for (let k=Math.ceil((-180-box[2])/360); k<=Math.floor((180-box[0])/360); k++) {
        const copy=clip(clip(ring.map(([x,y])=>[x+360*k,y]),-180,true),180,false);
        if (copy.length>=3) result.push(copy);
      }
    }
    return result;
  }
  // Geographic display windows frame a continent's main land mass, not its
  // countries' overseas possessions. Source shapes and route geometry stay intact.
  const continentWindows = {europe: [-25, 34, 65, 82]};
  function clipBox(ring, box) {
    let result = ring;
    for (const [axis, edge, direction] of [[0,box[0],1],[0,box[2],-1],[1,box[1],1],[1,box[3],-1]]) {
      const input = result; result = [];
      for (let i=0; i<input.length; i++) {
        const a=input[i], b=input[(i+1)%input.length];
        const ain=(a[axis]-edge)*direction>=0, bin=(b[axis]-edge)*direction>=0;
        if (ain) result.push(a);
        if (ain!==bin) {
          const t=(edge-a[axis])/(b[axis]-a[axis]);
          result.push(a.map((v,j)=>j===axis?edge:v+t*(b[j]-v)));
        }
      }
    }
    return result.length>=3 ? result : [];
  }
  function mapLayout(data, level, id, width=900, height=520) {
    const places={...data.countries,...data.regions};
    const continents=Object.fromEntries(data.continents.map(c=>[c.id,c]));
    const ids=level==='country' ? (places[id].children?.length?places[id].children:[id]) : level==='continent'?continents[id].countries:Object.keys(data.countries);
    const shapes=ids.map(k=>({id:k,rings:decodeShape(places[k].shape)}));
    const insets=[];
    const usa=level==='country'&&id==='US', north=level==='continent'&&id==='north-america';
    const insetIds=['US-AK','US-HI','US-PR'].filter(k=>data.regions[k]&&(usa||north));
    // Tiny remote islands have no readable outline at this level. Leave out their empty inset.
    let main=shapes;
    const windowBox = level==='continent' && continentWindows[id];
    if (windowBox) main=main.map(s=>({...s,rings:worldShape(s.rings).map(r=>clipBox(r,windowBox)).filter(r=>r.length)}));
    if (usa) main=shapes.filter(s=>!insetIds.includes(s.id));
    if (north) main=shapes.filter(s=>s.id!=='UM').map(s=>s.id==='US'?{...s,rings:s.rings.filter(r=>{
      const b=boundsOf(r); return b[0]>-130&&b[2]<-60&&b[1]>24&&b[3]<51;
    })}:s);
    if (level==='world') {
      main=main.map(s=>({...s,rings:worldShape(s.rings)}));
      const project=fitProjection(main.flatMap(s=>s.rings.flat()),equalEarth,width,height,16);
      return {shapes:main.map(s=>({...s,rings:s.rings.map(r=>r.map(project))})),insets};
    }
    // Unwrap all rings together so nearby countries share one longitude frame.
    const all=main.flatMap(s=>s.rings), unwrapped=unwrapShape(all);
    let offset=0;
    main=main.map(s=>{const rings=unwrapped.slice(offset,offset+s.rings.length);offset+=s.rings.length;return {...s,rings}});
    const points=main.flatMap(s=>s.rings.flat());
    const mainHeight=usa&&insetIds.length?height*.80:height;
    const box=boundsOf(points), central=(box[0]+box[2])/2;
    const localEqualEarth=([lon,lat])=>equalEarth([lon-central,lat]);
    const project=level==='country'?countryFit(box,width,mainHeight,18):fitProjection(points,localEqualEarth,width,height,18);
    const result=main.map(s=>({...s,rings:s.rings.map(r=>r.map(project))}));
    const slots=north?[[.015,.50,.18,.20],[.015,.75,.18,.12],[.015,.90,.18,.07],[.80,.86,.17,.10]]:[[.025,.79,.22,.19],[.27,.84,.15,.13],[.46,.86,.13,.1]];
    insetIds.forEach((key,i)=>{
      const [x,y,w,h]=slots[i].map((v,j)=>v*(j%2?height:width));
      const decoded=decodeShape(places[key].shape);
      // The inhabited Hawaiian chain, rather than distant tiny atolls, sets this inset's scale.
      const body=key==='US-HI'?decoded.filter(r=>boundsOf(r)[0]>-162):decoded;
      const rings=unwrapShape(body.length?body:decoded);
      const fit=countryFit(boundsOf(rings.flat()),w,h,6);
      const projected=rings.map(r=>r.map(p=>{const [a,b]=fit(p);return [a+x,b+y]}));
      if (north&&key.startsWith('US-')) {
        const us=result.find(s=>s.id==='US'); if (us) us.rings.push(...projected);
      } else result.push({id:key,rings:projected});
      insets.push({id:key,box:[x,y,w,h]});
    });
    return {shapes:result,insets,fitBox:box};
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
      if (data.countries[id]&&chosen(id)) return 'all';
      const ids = leafIds(id).filter(actionable), n = ids.filter(k=>chosen(k)||chosen(places[k]?.country)).length;
      return n === 0 ? 'none' : n === ids.length ? 'all' : 'partial';
    }
    function setPlace(id, want) {
      const k = mapId(id);
      if (!k || !actionable(id) || (opts.locked || []).includes(k)) return;
      if (installed.has(k)) {
        if (mode === 'manage') { if (want) remove.delete(k); else remove.add(k) }
      } else { if (want && available(id)) add.add(k); else add.delete(k) }
    }
    function selectAll(id, want = true) {
      leafIds(id).forEach(k => setPlace(k, want));
      if (!want && data.countries[id]?.map_ids?.length) setPlace(id, false);
    }
    function set(next) {
      for (const key of ['locked','freeBytes','baseNeedBytes','marginBytes','routeEnabled']) if (key in next) opts[key] = next[key];
      if (next.installed !== undefined) installed = new Set(next.installed);
      if (next.selected !== undefined) add = new Set(next.selected);
      add = new Set([...add].filter(k => allMapIds.has(k) && !installed.has(k) && maps.has(k) && maps.get(k).available !== false));
      if ('installed' in next || 'selected' in next) remove = new Set();
      remove = new Set([...remove].filter(k => !(opts.locked || []).includes(k)));
    }
    function state() {
      const sum = (ids, key) => [...ids].reduce((n, k) => n + bytes(k, key), 0);
      const downloadBytes = sum(add, 'download_bytes'), addedDisk = sum(add, 'installed_bytes');
      const freed = sum(remove, 'installed_bytes');
      const staging = add.size > 0 || (opts.baseNeedBytes ?? 0) > 0;
      const needBytes = staging ? Math.max(0, (opts.baseNeedBytes ?? 0) + downloadBytes + addedDisk + (opts.marginBytes ?? 2e9)) : 0;
      return {add: [...add].sort(), remove: [...remove].sort(), downloadBytes,
        diskBytes: addedDisk - freed, needBytes, fits: !staging ? true : opts.freeBytes == null ? null : needBytes <= opts.freeBytes};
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
    function listIds(level, id) {
      if (level==='world') return data.continents.map(c=>c.id);
      if (level==='continent') return continents.get(id)?.countries.slice() || [];
      if (level==='country') {
        const result=leafIds(id);
        if (places[id]?.children?.length && (available(id)||isInstalled(id))) result.unshift(id);
        return result;
      }
      return Object.keys(extras).filter(k=>(extras[k].countryName||'')===id);
    }
    function renderState(id) {
      const ids=leafIds(id), group=continents.has(id)||!!places[id]?.children?.length;
      if (!group) return ids.some(k=>isRemoved(k))?'remove':ids.some(k=>isInstalled(k))?'installed':chosen(id)?'selected':available(id)?'available':'unavailable';
      if (ids.some(isRemoved)) return 'remove';
      if (chosen(id) && available(id)) return 'selected';
      const state=triState(id);
      if (state==='partial') return 'partial';
      if (state==='all') return ids.filter(actionable).every(isInstalled)?'installed':'selected';
      return ids.some(available)?'available':'unavailable';
    }
    const isInstalled=id=>(places[id]?.map_ids||[]).some(k=>installed.has(k));
    const isRemoved=id=>(places[id]?.map_ids||[]).some(k=>remove.has(k));
    set({selected: opts.selected || [], installed: opts.installed || []});
    return {data, places, extras, maps, mode, available, actionable, availableIds, mapId, leafIds, chosen, triState, neighbors, listIds, renderState,
      setPlace, selectAll, set, state, toggle: id => setPlace(id, !chosen(id)),
      isInstalled, isRemoved,
      sizes: id => ({downloadBytes: bytes(mapId(id), 'download_bytes'), diskBytes: bytes(mapId(id), 'installed_bytes')})};
  }
  // Prefer subdivisions for shared manifest ids, so a territory opens in its
  // parent checklist. Country outlines still share selection and availability.
  function uniquePlaces(entries) {
    const seen = new Set();
    return entries.filter(([,p]) => {
      const ids = p.map_ids || [];
      if (ids.length && ids.some(id=>seen.has(id))) return false;
      ids.forEach(id=>seen.add(id)); return true;
    });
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
    const candidates = uniquePlaces([...Object.entries(data.regions), ...Object.entries(data.countries).filter(([, p]) => !p.children?.length)])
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
    for (const [id, p] of uniquePlaces(Object.entries({...data.regions, ...data.countries, ...extraPlaces(data, maps)}))) {
      const country = p.country ? data.countries[p.country] : p;
      const continent = continents[country.continent];
      if (normalize([p.name, p.countryName, country.name, continent?.name].join(' ')).includes(q)) hits.push({id, name: p.name, type: p.extra ? 'map' : p.country ? 'region' : 'country', country: p.country, countryName: p.countryName, continent: country.continent});
    }
    return hits.sort((a, b) => Number(normalize(b.name).includes(q)) - Number(normalize(a.name).includes(q)) || a.name.localeCompare(b.name));
  }
  return {decodeShape, equalEarth, fitProjection, countryFit, pointInPolygon, createModel, route, search, unwrapShape, worldShape, mapLayout};
}));
