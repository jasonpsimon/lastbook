/* Reusable offline map picker. Load the core and app colours before mounting. */
(function (root) {
  'use strict';
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const words = {
    world: 'World', search: 'Find a place', noResults: 'No places found.', places: 'Places',
    map: 'Choose places on the map or in the list.', unavailable: 'Not available yet', available: 'Available',
    selected: 'Selected', installed: 'Installed', remove: 'Will remove', whole: 'Whole country',
    selectAll: 'Select all of {name}', neighbors: 'Add neighbouring places', route: 'Along a route',
    routeHint: 'Adds places crossed by a direct line, not a road route.', from: 'From', to: 'To',
    findPlaces: 'Find places', choosePlace: 'Choose a place', addRoute: 'Add places along this route',
    finding: 'Finding places…', noPlace: 'No place found. Try another name.', routeError: 'Could not find these places. Try again.',
    routeAdded: 'Places added: {names}.', routeSkipped: 'Not available yet: {names}.',
    noCrossing: 'No places found along this line.', neighborsAdded: 'Added neighbouring places: {names}.',
    noNeighbors: 'No more neighbouring places are available.', other: 'Other maps', noShape: 'No map outline',
    download: 'Download', disk: 'On disk, change', needed: 'Space needed', free: 'Free space',
    sizes: '{download} download · {disk} on disk', fit: 'This fits in the free space.',
    noFit: 'Not enough room. Choose fewer places or free some space.', unknownSpace: 'Free space is not known. Check it before downloading.',
    space: '{needed} needed · {free} free', open: 'Open {name}', none: 'None'
  };
  let serial = 0;
  function mount(el, opts) {
    const C = root.RegionPickerCore, model = C.createModel(opts), data = opts.regions;
    const uid = 'rp-' + (++serial), q = s => el.querySelector(s);
    const t = (key, vars = {}) => {
      const translated = opts.t?.(key, vars);
      const text = translated == null || translated === key ? words[key] || key : translated;
      return String(text).replace(/\{(\w+)\}/g, (_, k) => vars[k] ?? '');
    };
    const size = b => { const n = Math.abs(b); return (b < 0 ? '−' : '') + (n >= 1e9 ? (n / 1e9).toFixed(1) + ' GB' : n >= 1e6 ? (n / 1e6).toFixed(1) + ' MB' : Math.round(n) + ' B') };
    const continents = Object.fromEntries(data.continents.map(c => [c.id, c]));
    const geometry = Object.fromEntries(Object.entries({...data.countries, ...data.regions}).map(([id, p]) => [id, C.decodeShape(p.shape)]));
    let level = 'world', continent = '', country = '', highlight = '', message = '', destroyed = false;
    let routeChoices = [[], []], routePoints = [null, null], routeVersion = 0;
    const sizes = id => { const s = model.sizes(id); return t('sizes', {download: size(s.downloadBytes), disk: size(s.diskBytes)}) };
    const status = id => model.isRemoved(id) ? 'remove' : model.isInstalled(id) ? 'installed' : model.chosen(id) ? 'selected' : model.available(id) ? 'available' : 'unavailable';
    function navigate(id, focus = true) {
      highlight = '';
      if (id === 'world') { level = 'world'; continent = ''; country = '' }
      else if (continents[id]) { level = 'continent'; continent = id; country = '' }
      else if (data.countries[id]) { level = 'country'; country = id; continent = data.countries[id].continent }
      draw();
      if (focus) q('.rp-heading').focus({preventScroll: true});
    }
    function jump(id) {
      const p = model.places[id];
      if (continents[id]) navigate(id, false);
      else if (p?.extra) navigate(p.country || 'world', false);
      else if (p?.country) navigate(p.country, false);
      else if (p) navigate(data.countries[id].children?.length ? id : data.countries[id].continent, false);
      highlight = id; draw();
      q('.rp-results').hidden = true;
      const row = [...el.querySelectorAll('[data-row]')].find(n => n.dataset.row === id);
      if (row) {
        let parent = row.parentElement;
        while (parent && parent !== el) { if (parent.tagName === 'DETAILS') parent.open = true; parent = parent.parentElement }
        row.scrollIntoView({block: 'nearest'});
        row.querySelector('input,button')?.focus({preventScroll: true});
      }
    }
    function changed(focusKey) {
      draw();
      if (focusKey) [...el.querySelectorAll('[data-focus]')].find(n => n.dataset.focus === focusKey)?.focus({preventScroll: true});
      opts.onChange?.(model.state());
    }
    const btn = (label, attrs = '') => `<button type="button" ${attrs}>${esc(label)}</button>`;
    el.classList.add('region-picker');
    el.innerHTML = `<div class="rp-search"><label for="${uid}-search">${esc(t('search'))}</label><input id="${uid}-search" type="search" autocomplete="off" aria-controls="${uid}-results"><div id="${uid}-results" class="rp-results" hidden></div></div>
      <nav class="rp-crumbs" aria-label="${esc(t('places'))}"></nav>
      <div class="rp-work"><section class="rp-map-panel"><h2 class="rp-heading" tabindex="-1"></h2><p class="rp-hint">${esc(t('map'))}</p><div class="rp-map"></div><div class="rp-tooltip" role="tooltip" hidden></div><div class="rp-legend"></div></section>
      <section class="rp-list" aria-label="${esc(t('places'))}"></section></div>
      <div class="rp-shortcuts">${btn(t('neighbors'), 'data-action="neighbors"')}<details class="rp-route"><summary>${esc(t('route'))}</summary><p class="rp-hint">${esc(t('routeHint'))}</p><div class="rp-route-fields">${['from', 'to'].map((key, i) => `<div><label for="${uid}-${key}">${esc(t(key))}</label><input id="${uid}-${key}" data-route-query="${i}" autocomplete="off"><select data-route-choice="${i}" aria-label="${esc(t(key))}" hidden></select></div>`).join('')}</div>
      ${btn(t('findPlaces'), 'data-action="geocode"')}${btn(t('addRoute'), 'data-action="route" disabled')}</details></div>
      <p class="rp-message" role="status" aria-live="polite"></p><footer class="rp-footer" aria-live="polite"></footer>`;
    function checkbox(id, group = false) {
      const checked = group ? model.triState(id) === 'all' : model.chosen(id);
      const enabled = group ? model.leafIds(id).some(model.actionable) : model.actionable(id);
      const locked = !group && opts.mode !== 'manage' && model.isInstalled(id);
      return `<input type="checkbox" data-${group ? 'group' : 'place'}="${esc(id)}" data-focus="${group ? 'group:' : 'place:'}${esc(id)}"${checked ? ' checked' : ''}${!enabled || locked ? ' disabled' : ''}>`;
    }
    function row(id, label) {
      const p = model.places[id], state = status(id);
      return `<div class="rp-row ${esc(state)}${highlight === id ? ' rp-highlight' : ''}" data-row="${esc(id)}"><label>${checkbox(id)}<span><b>${esc(label || p.name)}</b><small>${esc(model.available(id) || model.isInstalled(id) ? sizes(id) : t('unavailable'))}</small></span></label><span class="rp-badge">${esc(t(state))}</span></div>`;
    }
    function countryList(id) {
      const p = data.countries[id], extras = Object.keys(model.extras).filter(k => model.extras[k].country === id);
      if (!p.children?.length && !extras.length) return `<div class="rp-country-leaf">${row(id)}${btn(t('open', {name: p.name}), `class="rp-open" data-nav="${esc(id)}"`)}</div>`;
      const opened = country === id || highlight === id || p.children?.includes(highlight) || extras.includes(highlight);
      return `<details class="rp-country" data-detail="${esc(id)}"${opened ? ' open' : ''}><summary><span>${esc(p.name)}</span></summary><div class="rp-group"><label>${checkbox(id, true)}<span>${esc(t('selectAll', {name: p.name}))}</span></label>${btn(t('open', {name: p.name}), `class="rp-open" data-nav="${esc(id)}"`)}</div>
        ${(p.children || []).map(k => row(k)).join('')}${p.children?.length && p.map_ids?.length ? row(id, t('whole')) : !p.children?.length ? row(id) : ''}${extras.map(k => row(k)).join('')}</details>`;
    }
    function drawList() {
      // Preserve opened branches while checking a place, including branches outside the current map view.
      const listScroll = q('.rp-list').scrollTop;
      const opened = new Set([...el.querySelectorAll('.rp-list details[open]')].map(d => d.dataset.detail));
      q('.rp-list').innerHTML = data.continents.map(c => `<details class="rp-continent" data-detail="${esc(c.id)}"${continent === c.id || !continent && c === data.continents[0] ? ' open' : ''}><summary>${esc(c.name)}</summary><div class="rp-group"><label>${checkbox(c.id, true)}<span>${esc(c.name)}</span></label>${btn(t('open', {name: c.name}), `class="rp-open" data-nav="${esc(c.id)}"`)}</div>${c.countries.map(countryList).join('')}</details>`).join('');
      const groups = new Map();
      for (const [id, p] of Object.entries(model.extras)) if (!p.country) {
        const name = p.countryName || t('other');
        if (!groups.has(name)) groups.set(name, []);
        groups.get(name).push(id);
      }
      for (const [name, ids] of groups) q('.rp-list').insertAdjacentHTML('beforeend', `<details data-detail="${esc('extra:' + name)}"${ids.includes(highlight) ? ' open' : ''}><summary>${esc(name)}</summary>${ids.map(k => row(k)).join('')}</details>`);
      q('.rp-list').querySelectorAll('details').forEach(d => { if (opened.has(d.dataset.detail)) d.open = true });
      q('.rp-list').querySelectorAll('[data-group]').forEach(input => { input.indeterminate = model.triState(input.dataset.group) === 'partial' });
      q('.rp-list').scrollTop = listScroll;
    }
    function drawMap() {
      const ids = level === 'country' ? (data.countries[country].children?.length ? data.countries[country].children : [country]) :
        level === 'continent' ? continents[continent].countries : Object.keys(data.countries);
      const points = ids.flatMap(id => geometry[id].flat());
      const boxes = ids.map(id => model.places[id].box);
      const bounds = [Math.min(...boxes.map(b => b[0])), Math.min(...boxes.map(b => b[1])), Math.max(...boxes.map(b => b[2])), Math.max(...boxes.map(b => b[3]))];
      const project = level === 'country' ? C.countryFit(bounds, 800, 420, 30) : C.fitProjection(points, C.equalEarth, 800, 420, 24);
      const d = id => geometry[id].map(ring => ring.map((p, i) => { const [x, y] = project(p); return (i ? 'L' : 'M') + x.toFixed(2) + ',' + y.toFixed(2) }).join('') + 'Z').join('');
      q('.rp-map').innerHTML = `<svg viewBox="0 0 800 420" role="group" aria-label="${esc(t('map'))}"><defs><pattern id="${uid}-off" width="8" height="8" patternUnits="userSpaceOnUse"><rect width="8" height="8" class="rp-hatch-bg"/><path d="M-2 2L2-2M0 8L8 0M6 10L10 6" class="rp-hatch-line"/></pattern><pattern id="${uid}-remove" width="8" height="8" patternUnits="userSpaceOnUse"><rect width="8" height="8" class="rp-remove-bg"/><path d="M0 8L8 0" class="rp-remove-line"/></pattern></defs>
        ${ids.map(id => {
          const p = model.places[id], group = !!p.children?.length;
          let state = group ? model.triState(id) === 'none' ? model.leafIds(id).some(model.available) ? 'available' : 'unavailable' : 'selected' : status(id);
          if (group && model.leafIds(id).some(model.isRemoved)) state = 'remove';
          else if (group && model.leafIds(id).some(model.isInstalled) && model.triState(id) === 'all') state = 'installed';
          const drill = level === 'world' || level === 'continent' && group;
          const can = drill || model.actionable(id), paint = state === 'unavailable' ? ` fill="url(#${uid}-off)"` : state === 'remove' ? ` fill="url(#${uid}-remove)"` : '';
          const total = model.leafIds(id).filter(model.available).map(model.sizes).reduce((sum, s) => ({downloadBytes: sum.downloadBytes + s.downloadBytes, diskBytes: sum.diskBytes + s.diskBytes}), {downloadBytes: 0, diskBytes: 0});
          const tip = p.name + ' · ' + (group ? t('sizes', {download: size(total.downloadBytes), disk: size(total.diskBytes)}) : state === 'unavailable' ? t('unavailable') : sizes(id));
          return `<path d="${esc(d(id))}" class="rp-shape ${esc(state)}${highlight === id ? ' rp-highlight' : ''}" data-shape="${esc(id)}" data-focus="shape:${esc(id)}" data-tip="${esc(tip)}"${paint} fill-rule="evenodd" role="button" tabindex="${can ? '0' : '-1'}" aria-disabled="${!can}" aria-label="${esc(tip)}"${!drill ? ` aria-pressed="${model.chosen(id)}"` : ''}><title>${esc(tip)}</title></path>`;
        }).join('')}
        ${level === 'country' ? ids.map(id => { const p = model.places[id], [w, s, e, n] = p.box, [x, y] = project([(w + e) / 2, (s + n) / 2]); return `<text x="${x.toFixed(2)}" y="${y.toFixed(2)}" class="rp-map-label">${esc(p.name)}</text>` }).join('') : ''}</svg>`;
    }
    function drawFooter() {
      const s = model.state(), free = opts.freeBytes;
      const percent = free > 0 ? Math.min(100, s.needBytes / free * 100) : s.needBytes ? 100 : 0;
      q('.rp-footer').innerHTML = `<div class="rp-nums">${[['download', s.downloadBytes], ['disk', s.diskBytes], ['needed', s.needBytes], ['free', free]].map(([key, value]) => `<span><small>${esc(t(key))}</small><b>${esc(value == null ? '—' : size(value))}</b></span>`).join('')}</div>
      <div class="rp-meter${s.fits ? '' : ' bad'}" role="meter" aria-label="${esc(t('needed'))}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(percent)}" aria-valuetext="${esc(t('space', {needed: size(s.needBytes), free: free == null ? '—' : size(free)}))}"><i style="width:${percent}%"></i></div><p class="${s.fits ? 'rp-fit' : 'rp-no-fit'}">${esc(t(free == null ? 'unknownSpace' : s.fits ? 'fit' : 'noFit'))}</p>`;
      el.dataset.fits = String(s.fits);
    }
    function draw() {
      if (destroyed) return;
      q('.rp-heading').textContent = level === 'country' ? data.countries[country].name : level === 'continent' ? continents[continent].name : t('world');
      const crumbs = [['world', t('world')], ...(continent ? [[continent, continents[continent].name]] : []), ...(country ? [[country, data.countries[country].name]] : [])];
      q('.rp-crumbs').innerHTML = crumbs.map(([id, name], i) => btn(name, `data-nav="${esc(id)}"${i === crumbs.length - 1 ? ' aria-current="page" disabled' : ''}`)).join('<span aria-hidden="true">›</span>');
      drawMap(); drawList(); drawFooter();
      q('.rp-legend').innerHTML = ['available', 'selected', ...(opts.mode === 'manage' ? ['installed', 'remove'] : []), 'unavailable'].map(k => `<span><i class="${k}"></i>${esc(t(k))}</span>`).join('');
      q('.rp-message').textContent = message;
      q('.rp-tooltip').hidden = true;
    }
    function onChange(e) {
      const n = e.target;
      if (n.dataset.place) { model.setPlace(n.dataset.place, n.checked); changed(n.dataset.focus) }
      if (n.dataset.group) { model.selectAll(n.dataset.group, n.checked); changed(n.dataset.focus) }
      if (n.dataset.routeChoice !== undefined) {
        const i = +n.dataset.routeChoice; routePoints[i] = n.value === '' ? null : routeChoices[i][+n.value] || null;
        q('[data-action="route"]').disabled = !routePoints.every(Boolean);
      }
    }
    function onInput(e) {
      if (e.target.id === uid + '-search') {
        const hits = C.search(data, e.target.value, opts.maps).slice(0, 80), out = q('.rp-results');
        out.hidden = !e.target.value.trim();
        out.innerHTML = hits.length ? hits.map(p => btn(p.name + (p.countryName ? ' · ' + p.countryName : p.country ? ' · ' + data.countries[p.country].name : ''), `data-jump="${esc(p.id)}"`)).join('') : `<p>${esc(t('noResults'))}</p>`;
      }
      if (e.target.dataset.routeQuery !== undefined) {
        routeVersion++; routePoints = [null, null]; routeChoices = [[], []];
        el.querySelectorAll('[data-route-choice]').forEach(n => { n.hidden = true });
        q('[data-action="route"]').disabled = true;
      }
    }
    async function findRoute() {
      if (!opts.geocode) return;
      const version = ++routeVersion, button = q('[data-action="geocode"]');
      button.disabled = true; q('.rp-message').textContent = t('finding');
      routePoints = [null, null]; q('[data-action="route"]').disabled = true;
      try {
        const queries = [...el.querySelectorAll('[data-route-query]')].map(n => n.value.trim());
        const found = await Promise.all(queries.map(text => text ? opts.geocode(text) : []));
        if (destroyed || version !== routeVersion) return;
        routeChoices = found.map(list => (list || []).filter(p => Number.isFinite(p.lat) && Number.isFinite(p.lon)));
        routeChoices.forEach((list, i) => {
          const select = q(`[data-route-choice="${i}"]`); select.hidden = !list.length;
          select.innerHTML = `<option value="">${esc(t('choosePlace'))}</option>` + list.map((p, j) => `<option value="${j}">${esc(p.name)}</option>`).join('');
          if (list.length === 1) { select.value = '0'; routePoints[i] = list[0] }
        });
        message = routeChoices.some(list => !list.length) ? t('noPlace') : '';
        q('[data-action="route"]').disabled = !routePoints.every(Boolean);
      } catch { if (!destroyed && version === routeVersion) message = t('routeError') }
      finally { if (!destroyed) { button.disabled = false; q('.rp-message').textContent = message } }
    }
    function onClick(e) {
      const n = e.target.closest('button,[data-shape]');
      if (!n || !el.contains(n) || n.disabled || n.getAttribute('aria-disabled') === 'true') return;
      if (n.dataset.nav) navigate(n.dataset.nav);
      if (n.dataset.jump) jump(n.dataset.jump);
      if (n.dataset.shape) {
        const id = n.dataset.shape;
        if (level === 'world') navigate(data.countries[id].continent);
        else if (level === 'continent' && data.countries[id]?.children?.length) navigate(id);
        else { model.toggle(id); changed('shape:' + id) }
      }
      if (n.dataset.action === 'neighbors') {
        const ids = model.neighbors(); ids.forEach(id => model.setPlace(id, true));
        message = ids.length ? t('neighborsAdded', {names: ids.map(id => model.places[id].name).join(', ')}) : t('noNeighbors'); changed();
      }
      if (n.dataset.action === 'geocode') findRoute();
      if (n.dataset.action === 'route' && routePoints.every(Boolean)) {
        try {
          const ids = C.route(data, ...routePoints), added = ids.filter(model.available), skipped = ids.filter(id => !model.available(id));
          added.forEach(id => model.setPlace(id, true));
          message = [added.length ? t('routeAdded', {names: added.map(id => model.places[id].name).join(', ')}) : '', skipped.length ? t('routeSkipped', {names: skipped.map(id => model.places[id].name).join(', ')}) : ''].filter(Boolean).join(' ') || t('noCrossing'); changed();
        } catch { message = t('routeError'); q('.rp-message').textContent = message }
      }
    }
    function onKey(e) {
      if (e.key === 'Escape') { q('.rp-results').hidden = true; q('.rp-tooltip').hidden = true }
      if (e.target.dataset.shape && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); e.target.dispatchEvent(new MouseEvent('click', {bubbles: true})) }
    }
    function showTip(e) {
      const n = e.target.closest('[data-tip]');
      if (!n) return;
      const tip = q('.rp-tooltip'); tip.textContent = n.dataset.tip; tip.hidden = false;
    }
    function hideTip() { q('.rp-tooltip').hidden = true }
    el.addEventListener('change', onChange); el.addEventListener('input', onInput); el.addEventListener('click', onClick);
    el.addEventListener('keydown', onKey); el.addEventListener('pointerover', showTip); el.addEventListener('pointerout', hideTip);
    el.addEventListener('focusin', showTip); el.addEventListener('focusout', hideTip);
    if (!opts.geocode) q('.rp-route').hidden = true;
    draw(); opts.onChange?.(model.state());
    return {state: () => model.state(), set: next => { model.set(next); changed() }, destroy() {
      destroyed = true; routeVersion++;
      for (const [name, fn] of [['change', onChange], ['input', onInput], ['click', onClick], ['keydown', onKey], ['pointerover', showTip], ['pointerout', hideTip], ['focusin', showTip], ['focusout', hideTip]]) el.removeEventListener(name, fn);
      el.replaceChildren(); el.classList.remove('region-picker'); delete el.dataset.fits;
    }};
  }
  root.RegionPicker = {mount};
}(window));
