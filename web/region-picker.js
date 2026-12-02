/* Reusable offline map picker. Load the core and app colours before mounting. */
(function (root) {
  'use strict';
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  // English fallback for the standalone demo. App mounts supply their translator.
  const words = {
    world: 'World', search: 'Find a place', noResults: 'No places found.', places: 'Places',
    map: 'Choose places on the map or in the list.', unavailable: 'Not available yet', available: 'Available',
    otherIslands: 'Other islands', partial: 'Partly selected', count: '{n} selected', inset: 'Inset', clear: 'Remove {name}', keep: 'Keep {name}', noSelection: 'No places selected.', listNote: 'Grey places are not available yet.', selectedPlaces: 'Selected places', selectedCount: {one: '{count} place selected', other: '{count} places selected'}, diskChange: 'Disk change', selected: 'Selected', installed: 'Installed', remove: 'Will remove', whole: 'Whole country',
    selectAll: 'Select all of {name}', neighbors: 'Add neighbouring places', route: 'Along a route',
    routeDisabled: 'Available after a library is installed', routeHint: 'Adds places crossed by a direct line, not a road route.', from: 'From', to: 'To',
    findPlaces: 'Find places', choosePlace: 'Choose a place', addRoute: 'Add places along this route',
    finding: 'Finding places…', noPlace: 'No place found. Try another name.', routeError: 'Could not find these places. Try again.',
    routeAdded: 'Places added: {names}.', routeSkipped: 'Not available yet: {names}.',
    noCrossing: 'No places found along this line.', neighborsAdded: 'Added neighbouring places: {names}.',
    noNeighbors: 'No more neighbouring places are available.', other: 'Other maps', noShape: 'No map outline',
    download: 'Download', disk: 'On disk', needed: 'Space needed', free: 'Free space',
    installedSize: 'Installed · {disk} on disk', frees: 'Frees {disk}',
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
      if (translated != null && translated !== key) return String(translated);
      const fallback = words[key] || key;
      const text = typeof fallback === 'object' ? fallback[vars.count === 1 ? 'one' : 'other'] : fallback;
      return String(text).replace(/\{(\w+)\}/g, (_, k) => vars[k] ?? '');
    };
    const size = b => { if (opts.formatBytes) return opts.formatBytes(b); const n = Math.abs(b); return (b < 0 ? '−' : '') + (n >= 1e9 ? (n / 1e9).toFixed(1) + ' GB' : n >= 1e6 ? (n / 1e6).toFixed(1) + ' MB' : n >= 1e3 ? (n / 1e3).toFixed(1) + ' KB' : Math.round(n) + ' B') };
    const continents = Object.fromEntries(data.continents.map(c => [c.id, c]));
    const mapCache = new Map();
    let level = 'world', continent = '', country = '', highlight = '', message = [], finding = false, destroyed = false;
    let routeChoices = [[], []], routePoints = [null, null], routeVersion = 0;
    const sizes = id => { const s = model.sizes(id); return t('sizes', {download: size(s.downloadBytes), disk: size(s.diskBytes)}) };
    const status = id => model.isRemoved(id) ? 'remove' : model.isInstalled(id) ? 'installed' : model.chosen(id) ? 'selected' : model.available(id) ? 'available' : 'unavailable';
    const viewId = () => level==='country'?country:level==='continent'?continent:level==='extra'?country:'';
    const viewName = () => level==='country'?data.countries[country].name:level==='continent'?continents[continent].name:level==='extra'?country||t('other'):t('world');
    function navigate(id, focus = true) {
      highlight = '';
      if (id === 'world') { level='world'; continent=''; country='' }
      else if (continents[id]) { level='continent'; continent=id; country='' }
      else if (data.countries[id]) { level='country'; country=id; continent=data.countries[id].continent }
      else if (id.startsWith('extra:')) { level='extra'; continent=''; country=id.slice(6) }
      q('input[type=search]').value='';
      q('.rp-list-body').scrollTop=0;
      draw();
      if (focus) q('.rp-heading').focus({preventScroll:true});
    }
    function jump(id) {
      const p=model.places[id];
      if (continents[id]) navigate(id,false);
      else if (p?.extra) navigate(p.country || 'extra:'+(p.countryName||''),false);
      else if (p?.country) navigate(p.country,false);
      else if (p) navigate(data.countries[id].children?.length?id:data.countries[id].continent,false);
      highlight=id; draw();
      const row=[...el.querySelectorAll('[data-row]')].find(n=>n.dataset.row===id);
      if (row) { row.scrollIntoView({block:'nearest'}); row.querySelector('input:not(:disabled),button')?.focus({preventScroll:true}) }
    }
    function changed(focusKey) {
      const action=el.ownerDocument.activeElement?.dataset?.action;
      draw();
      if (!focusKey&&action) [...el.querySelectorAll('[data-action]')].find(n=>n.dataset.action===action)?.focus({preventScroll:true});
      if (focusKey) [...el.querySelectorAll('[data-focus]')].find(n => n.dataset.focus === focusKey)?.focus({preventScroll: true});
      opts.onChange?.(model.state());
    }
    const btn = (label, attrs = '') => `<button type="button" ${attrs}>${esc(label)}</button>`;
    el.classList.add('region-picker');
    el.innerHTML = `<div class="rp-toolbar"><nav class="rp-crumbs" aria-label="${esc(t('places'))}"></nav><div class="rp-actions"><span class="rp-all"></span>${btn(t('neighbors'),'data-action="neighbors"')}<details class="rp-route"><summary>${esc(t('route'))}…</summary><div class="rp-route-box"><p class="rp-hint">${esc(t('routeHint'))}</p><div class="rp-route-fields">${['from','to'].map((key,i)=>`<div><label for="${uid}-${key}">${esc(t(key))}</label><input id="${uid}-${key}" data-route-query="${i}" autocomplete="off"><select data-route-choice="${i}" aria-label="${esc(t(key))}" hidden></select></div>`).join('')}</div>${btn(t('findPlaces'),'data-action="geocode"')}${btn(t('addRoute'),'data-action="route" disabled')}</div></details>${btn(t('route'),'class="rp-route-disabled" disabled hidden aria-describedby="'+uid+'-route-disabled"')}<small class="rp-route-disabled-text" id="${uid}-route-disabled" hidden></small></div><div class="rp-search"><label class="rp-sr" for="${uid}-search">${esc(t('search'))}</label><input id="${uid}-search" type="search" placeholder="${esc(t('search'))}" autocomplete="off" aria-controls="${uid}-results"></div></div>
      <div class="rp-work"><section class="rp-map-panel"><h2 class="rp-heading rp-sr" tabindex="-1"></h2><div class="rp-map"></div><div class="rp-tooltip" role="tooltip" hidden></div><div class="rp-legend"></div></section><section class="rp-list" aria-label="${esc(t('places'))}"><div class="rp-list-head"></div><div class="rp-list-body"></div><div id="${uid}-results" class="rp-results" hidden></div><p class="rp-list-note">${esc(t('listNote'))}</p></section></div><p class="rp-message" role="status" aria-live="polite"></p><footer class="rp-footer" tabindex="-1" aria-live="polite"></footer>`;
    function checkbox(id, group = false) {
      const checked = group ? model.triState(id) === 'all' : model.chosen(id);
      const enabled = group ? model.leafIds(id).some(model.actionable) || model.actionable(id) : model.actionable(id);
      const locked = !group && (opts.mode !== 'manage' && model.isInstalled(id) || (opts.locked || []).includes(model.mapId(id)));
      return `<input type="checkbox" id="${uid}-check-${group?'group-':''}${esc(id)}" aria-label="${esc((model.places[id]||continents[id]).name)}" data-${group ? 'group' : 'place'}="${esc(id)}" data-focus="${group ? 'group:' : 'place:'}${esc(id)}"${checked ? ' checked' : ''}${!enabled || locked ? ' disabled' : ''}>`;
    }
    function selectionCount(id) { return new Set([...model.leafIds(id),id].filter(model.chosen).map(model.mapId)).size }
    function row(id, label) {
      const p=model.places[id]||continents[id];
      const group=!!continents[id] || level!=='country'&&!!data.countries[id]?.children?.length;
      const state=group?model.renderState(id):status(id);
      const nav=!!continents[id] || level==='continent'&&!!data.countries[id];
      const title=label||p.name;
      const count=selectionCount(id);
      const detail=group?t('count',{n:count}):model.isInstalled(id)?t(model.isRemoved(id)?'frees':'installedSize',{disk:size(model.sizes(id).diskBytes)}):model.actionable(id)?sizes(id):'';
      const name=nav?btn(title,`class="rp-name" data-nav="${esc(id)}"`):`<label class="rp-name-label" for="${uid}-check-${esc(id)}">${esc(title)}</label>`;
      return `<div class="rp-row ${esc(state)}${highlight===id?' rp-highlight':''}" data-row="${esc(id)}">${checkbox(id,group)}<div class="rp-row-main">${name}${detail?`<small>${esc(detail)}</small>`:''}</div>${nav?`<span class="rp-chevron" aria-hidden="true">›</span>`:state==='remove'||state==='installed'?`<span class="rp-badge">${esc(t(state))}</span>`:''}</div>`;
    }
    function drawList() {
      const body=q('.rp-list-body'), scroll=body.scrollTop;
      const ids=model.listIds(level,viewId());
      if (level==='country') ids.sort((a,b)=>Number(model.isInstalled(b))-Number(model.isInstalled(a)) || Number(model.actionable(b))-Number(model.actionable(a)) || model.places[a].name.localeCompare(model.places[b].name));
      let html=ids.map(id=>row(id,level==='country'&&id===country&&data.countries[country].children?.length?t('whole'):null)).join('');
      if (level==='world') {
        const groups=[...new Set(Object.values(model.extras).filter(p=>!p.country).map(p=>p.countryName||''))];
        html+=groups.map(name=>`<div class="rp-row" data-row="extra:${esc(name)}">${btn(name||t('other'),`class="rp-name" data-nav="extra:${esc(name)}"`)}<span class="rp-chevron" aria-hidden="true">›</span></div>`).join('');
      }
      body.innerHTML=html; body.scrollTop=scroll;
      q('.rp-list-head').innerHTML=`${level==='country'?`<label>${checkbox(country,true)}<b>${esc(viewName())}</b></label>`:`<b>${esc(viewName())}</b>`}<small>${esc(t('count',{n:level==='world'?new Set(Object.keys(model.places).filter(model.chosen).map(model.mapId)).size:level==='extra'?ids.filter(model.chosen).length:selectionCount(viewId())}))}</small>`;
      el.querySelectorAll('[data-group]').forEach(input=>{input.indeterminate=model.triState(input.dataset.group)==='partial'});
      drawSearch();
    }
    function drawSearch() {
      const query=q('input[type=search]').value.trim(), out=q('.rp-results');
      out.hidden=!query; q('.rp-list-body').hidden=!!query;
      if (!query) return;
      const hits=C.search(data,query,opts.maps).slice(0,100);
      out.innerHTML=hits.length?hits.map(p=>btn(p.name+(p.countryName?' · '+p.countryName:p.country?' · '+data.countries[p.country].name:''),`data-jump="${esc(p.id)}"`)).join(''):`<p>${esc(t('noResults'))}</p>`;
    }
    function drawMap() {
      const key=level+':'+viewId(), mapLevel=level==='extra'?'world':level;
      if (!mapCache.has(key)) mapCache.set(key,C.mapLayout(data,mapLevel,viewId(),900,520));
      const layout=mapCache.get(key);
      const path=rings=>rings.map(r=>r.map(([x,y],i)=>(i?'L':'M')+x.toFixed(2)+','+y.toFixed(2)).join('')+'Z').join('');
      const pattern=(key,bg,line)=>`<pattern id="${uid}-${key}" width="8" height="8" patternUnits="userSpaceOnUse"><rect width="8" height="8" class="${bg}"/><path d="M-2 2L2-2M0 8L8 0M6 10L10 6" class="${line}"/></pattern>`;
      q('.rp-map').innerHTML=`<svg viewBox="0 0 900 520" preserveAspectRatio="xMidYMid meet" role="group" aria-label="${esc(t('map'))}"><defs>${pattern('off','rp-hatch-bg','rp-hatch-line')}${pattern('remove','rp-remove-bg','rp-remove-line')}${pattern('partial','rp-partial-bg','rp-partial-line')}</defs>${layout.insets.map(i=>`<rect class="rp-inset-frame" x="${i.box[0]}" y="${i.box[1]}" width="${i.box[2]}" height="${i.box[3]}"/><text class="rp-inset-label" x="${i.box[0]+4}" y="${i.box[1]-5}">${esc(i.id==='UM'?t('otherIslands'):model.places[i.id].name)} · ${esc(t('inset'))}</text>`).join('')}${layout.shapes.map(shape=>{
        const id=shape.id, p=model.places[id], group=!!p.children?.length, state=model.renderState(id);
        const drill=level==='world'||level==='extra'||level==='continent'&&group;
        const can=drill||model.actionable(id), paint={unavailable:'off',remove:'remove',partial:'partial'}[state];
        const selectedPlaces=[...new Map([...model.leafIds(id),id].filter(model.chosen).map(k=>[model.mapId(k),k])).values()];
        const total=selectedPlaces.map(model.sizes).reduce((a,s)=>({downloadBytes:a.downloadBytes+s.downloadBytes,diskBytes:a.diskBytes+s.diskBytes}),{downloadBytes:0,diskBytes:0});
        const tip=p.name+' · '+(state==='unavailable'?t('unavailable'):group?t('count',{n:selectionCount(id)})+' · '+t('sizes',{download:size(total.downloadBytes),disk:size(total.diskBytes)}):sizes(id));
        return `<path d="${esc(path(shape.rings))}" class="rp-shape ${esc(state)}${highlight===id?' rp-highlight':''}" data-shape="${esc(id)}" data-focus="shape:${esc(id)}" data-tip="${esc(tip)}"${paint?` fill="url(#${uid}-${paint})"`:''} fill-rule="evenodd" role="button" tabindex="${can?'0':'-1'}" aria-disabled="${!can}" aria-label="${esc(tip)}"${!drill?` aria-pressed="${model.chosen(id)}"`:''}><title>${esc(tip)}</title></path>`;
      }).join('')}</svg>`;
    }
    function drawFooter() {
      const s=model.state(), free=opts.freeBytes, percent=free>0?Math.min(100,s.needBytes/free*100):free==null?0:s.needBytes?100:0;
      const chosen=new Map();
      for (const [id,p] of Object.entries(model.places)) if (model.chosen(id)||model.isRemoved(id)) chosen.set(model.mapId(id),{id,p});
      const chips=[...chosen.values()].map(({id,p})=>btn(p.name+(model.isRemoved(id)?' · '+t('remove'):'')+' ×',`class="rp-chip${model.isRemoved(id)?' remove':''}" data-chip="${esc(id)}" aria-label="${esc(t(model.isRemoved(id)?'keep':'clear',{name:p.name}))}"`)).join('');
      const selectedCount = [...chosen.values()].filter(({id})=>model.chosen(id)).length;
      q('.rp-footer').innerHTML=`<section class="rp-selection" aria-label="${esc(t('selectedPlaces'))}"><b>${esc(t('selectedCount',{count:selectedCount}))}</b><div class="rp-chips">${chips||`<span>${esc(t('noSelection'))}</span>`}</div></section><div class="rp-space"><div class="rp-nums">${[['download',s.downloadBytes],[opts.mode==='manage'?'diskChange':'disk',s.diskBytes],['needed',s.needBytes],['free',free]].map(([key,value])=>`<span><small>${esc(t(key))}</small><b>${esc(value==null?'—':size(value))}</b></span>`).join('')}</div><div class="rp-meter${s.fits===false?' bad':''}" role="meter" aria-label="${esc(t('needed'))}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(percent)}" aria-valuetext="${esc(t('space',{needed:size(s.needBytes),free:free==null?'—':size(free)}))}"><i style="width:${percent}%"></i></div><p class="${s.fits===false?'rp-no-fit':s.fits===true?'rp-fit':'rp-unknown'}">${esc(t(free==null?'unknownSpace':s.fits?'fit':'noFit'))}</p></div>`;
      el.dataset.fits=String(s.fits);
    }
    function drawRoute() {
      const disabled = opts.routeEnabled === false;
      q('.rp-route').hidden = disabled || !opts.geocode;
      q('.rp-route-disabled').hidden = !disabled;
      const explanation = q('.rp-route-disabled-text');
      explanation.hidden = !disabled; explanation.textContent = opts.routeDisabledText ?? t('routeDisabled');
      if (disabled) {
        q('.rp-route').open = false; routeVersion++; routePoints = [null,null];
        q('[data-action="route"]').disabled = true;
      }
    }
    function draw() {
      if (destroyed) return;
      q('.rp-heading').textContent = viewName();
      const crumbs = [['world', t('world')], ...(continent ? [[continent, continents[continent].name]] : []), ...(country ? [[level==='extra'?'extra:'+country:country, level==='extra'?country||t('other'):data.countries[country].name]] : [])];
      q('.rp-crumbs').innerHTML = crumbs.map(([id, name], i) => btn(name, `data-nav="${esc(id)}"${i === crumbs.length - 1 ? ' aria-current="page" disabled' : ''}`)).join('<span aria-hidden="true">›</span>');
      q('.rp-all').innerHTML=level==='country'?btn(t('selectAll',{name:viewName()}),'data-action="selectall"'):'';
      drawMap(); drawList(); drawFooter(); drawRoute();
      q('.rp-legend').innerHTML = ['available', 'selected', 'partial', ...(opts.mode === 'manage' ? ['installed', 'remove'] : []), 'unavailable'].map(k => `<span><i class="${k}"></i>${esc(t(k))}</span>`).join('');
      q('.rp-message').textContent = messageText();
      q('.rp-tooltip').hidden = true;
    }
    // Refresh labels in place. Rebuilding the shell would discard search/route
    // inputs, native selections and focus; only the derived views need a redraw.
    function refresh() {
      if (destroyed) return;
      const active = el.ownerDocument.activeElement;
      const key = ['focus','nav','action','chip','jump'].find(k => active?.dataset?.[k]);
      const value = key && active.dataset[key];
      const scrolls = ['.rp-list-body','.rp-results','.rp-chips'].map(s => {
        const node = q(s); return [s, node.scrollTop, node.scrollLeft];
      });
      q('.rp-crumbs').setAttribute('aria-label', t('places'));
      q('.rp-list').setAttribute('aria-label', t('places'));
      q('[data-action="neighbors"]').textContent = t('neighbors');
      q('.rp-route summary').textContent = t('route') + '…';
      q('.rp-route-box .rp-hint').textContent = t('routeHint');
      for (const [i, name] of ['from','to'].entries()) {
        q(`[for="${uid}-${name}"]`).textContent = t(name);
        const select = q(`[data-route-choice="${i}"]`);
        select.setAttribute('aria-label', t(name));
        if (select.options.length) select.options[0].textContent = t('choosePlace');
      }
      q('[data-action="geocode"]').textContent = t('findPlaces');
      q('[data-action="route"]').textContent = t('addRoute');
      q('.rp-route-disabled').textContent = t('route');
      q('.rp-search label').textContent = t('search');
      q('input[type=search]').placeholder = t('search');
      q('.rp-list-note').textContent = t('listNote');
      draw();
      if (key && !active.isConnected) [...el.querySelectorAll(`[data-${key}]`)].find(n => n.dataset[key] === value)?.focus({preventScroll:true});
      for (const [selector, top, left] of scrolls) {
        const node = q(selector); node.scrollTop = top; node.scrollLeft = left;
      }
    }
    const messageText = () => finding ? t('finding') : message.map(([key, vars]) => t(key, vars)).join(' ');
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
      if (e.target.id === uid + '-search') drawSearch();
      if (e.target.dataset.routeQuery !== undefined) {
        routeVersion++; routePoints = [null, null]; routeChoices = [[], []];
        el.querySelectorAll('[data-route-choice]').forEach(n => { n.hidden = true });
        q('[data-action="route"]').disabled = true;
      }
    }
    async function findRoute() {
      if (!opts.geocode || opts.routeEnabled === false) return;
      const version = ++routeVersion, button = q('[data-action="geocode"]');
      button.disabled = true; finding = true; q('.rp-message').textContent = messageText();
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
        message = routeChoices.some(list => !list.length) ? [['noPlace']] : [];
        q('[data-action="route"]').disabled = !routePoints.every(Boolean);
      } catch { if (!destroyed && version === routeVersion) message = [['routeError']] }
      finally { finding = false; if (!destroyed) { button.disabled = false; q('.rp-message').textContent = messageText() } }
    }
    function onClick(e) {
      const n = e.target.closest('button,[data-shape]');
      if (!n || !el.contains(n) || n.disabled || n.getAttribute('aria-disabled') === 'true') return;
      if (n.dataset.nav) navigate(n.dataset.nav);
      if (n.dataset.jump) jump(n.dataset.jump);
      if (n.dataset.shape) {
        const id = n.dataset.shape;
        if (level === 'world'||level==='extra') navigate(data.countries[id].continent);
        else if (level === 'continent' && data.countries[id]?.children?.length) navigate(id);
        else { model.toggle(id); changed('shape:' + id) }
      }
      if (n.dataset.chip) { model.toggle(n.dataset.chip); changed(); q('.rp-footer').focus({preventScroll:true}) }
      if (n.dataset.action === 'selectall') { model.selectAll(country,true); changed() }
      if (n.dataset.action === 'neighbors') {
        const ids = model.neighbors(); ids.forEach(id => model.setPlace(id, true));
        message = ids.length ? [['neighborsAdded', {names: ids.map(id => model.places[id].name).join(', ')}]] : [['noNeighbors']]; changed();
      }
      if (n.dataset.action === 'geocode') findRoute();
      if (n.dataset.action === 'route' && opts.routeEnabled !== false && routePoints.every(Boolean)) {
        try {
          const ids = C.route(data, ...routePoints), added = ids.filter(model.available), skipped = ids.filter(id => !model.available(id));
          added.forEach(id => model.setPlace(id, true));
          message = [added.length ? ['routeAdded', {names: added.map(id => model.places[id].name).join(', ')}] : null, skipped.length ? ['routeSkipped', {names: skipped.map(id => model.places[id].name).join(', ')}] : null].filter(Boolean);
          if (!message.length) message = [['noCrossing']];
          changed();
        } catch { message = [['routeError']]; q('.rp-message').textContent = messageText() }
      }
    }
    function onKey(e) {
      if (e.key === 'Escape') { q('input[type=search]').value=''; drawSearch(); q('.rp-tooltip').hidden=true; q('.rp-route').open=false }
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
    draw(); opts.onChange?.(model.state());
    return {state: () => model.state(), refresh, set: next => {
      model.set(next);
      if (['selected','installed','locked'].some(key=>key in next)) changed();
      // Setup recalculates its own summary from onChange and calls set again.
      // Space-only updates must stay silent to avoid recursion and preserve focus.
      else { drawFooter(); if ('routeEnabled' in next) drawRoute() }
    }, destroy() {
      destroyed = true; routeVersion++;
      for (const [name, fn] of [['change', onChange], ['input', onInput], ['click', onClick], ['keydown', onKey], ['pointerover', showTip], ['pointerout', hideTip], ['focusin', showTip], ['focusout', hideTip]]) el.removeEventListener(name, fn);
      el.replaceChildren(); el.classList.remove('region-picker'); delete el.dataset.fits;
    }};
  }
  root.RegionPicker = {mount};
}(window));