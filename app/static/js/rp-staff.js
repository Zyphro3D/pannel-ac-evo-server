/* Page RP du staff : onglets, carte en direct (rafraîchie toutes les 2 s), joueurs, journal, zones, concession, barèmes, Discord. */
(function () {
  const root = document.getElementById('rp-staff');
  if (!root || !document.getElementById('rp-map')) return;
  const T = JSON.parse(document.getElementById('rp-t').textContent);
  const $ = (id) => document.getElementById(id);
  const fmt = (n) => Number(n).toLocaleString();
  const NS = 'http://www.w3.org/2000/svg';
  let live = { players: [], zones: [] };

  function el(tag, attrs, ...kids) {
    const e = tag.startsWith('svg:') ? document.createElementNS(NS, tag.slice(4)) : document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => { if (k === 'class') e.setAttribute('class', v); else if (k.startsWith('on')) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v); });
    kids.flat().forEach((k) => e.append(k instanceof Node ? k : document.createTextNode(String(k ?? ''))));
    return e;
  }
  const say = (id, text, ok) => { const m = $(id); m.textContent = text || ''; m.className = 'rp-msg ' + (ok ? 'ok' : 'err'); };
  async function api(url, method, body) {
    try {
      const r = await fetch(url, { method: method || 'GET', headers: _csrfHeaders(), body: body ? JSON.stringify(body) : undefined });
      return await r.json();
    } catch (e) { return { ok: false, error: 'net' }; }
  }
  const when = (iso) => new Date(iso + 'Z').toLocaleString([], { dateStyle: 'short', timeStyle: 'short' });

  // onglets
  const tabs = [...root.querySelectorAll('[role=tab]')];
  tabs.forEach((b) => b.addEventListener('click', () => {
    tabs.forEach((x) => { x.setAttribute('aria-selected', x === b); $('rp-pane-' + x.dataset.tab).hidden = x !== b; });
    ({ players: loadPlayers, log: loadLog, zones: loadZones, cars: loadCars, config: loadConfig, access: loadAccess }[b.dataset.tab] || (() => {}))();
  }));

  // carte : cadre ajusté aux zones et aux joueurs (plan x, z ; z vers le bas : dans le repère du jeu, z vers le haut donnerait une carte en miroir)
  // Fond : routes de la carte libre lues par le panneau dans le paquet du jeu (basemap.py). Molette, glisser et boutons : zoom et
  // déplacement ; « Recentrer » rend le cadre automatique.
  // Pack de carte (déposé par le propriétaire, fabriqué par l'outil app/rp/mappack_tool.py) : fond rendu par le jeu, villages, lieux, Nordschleife ;
  // il remplace les routes lues sur le serveur, qui restent le repli sans pack.
  let base = null, baseState = 'building', view = null, pack = null;
  async function loadBase() {
    const d = await api('/admin/rp/api/basemap');
    if (!d.ok) return;
    baseState = d.state;
    pack = d.pack || null;
    showPack(d.can_upload);
    if (d.map) {
      base = d.map;
      base.roads.forEach((r) => {
        let a = Infinity, b = Infinity, c = -Infinity, e = -Infinity;
        for (let i = 0; i < r.p.length; i += 2) { a = Math.min(a, r.p[i]); c = Math.max(c, r.p[i]); b = Math.min(b, r.p[i + 1]); e = Math.max(e, r.p[i + 1]); }
        r.bb = [a, b, c, e];
      });
      drawMap();
    } else if (d.state === 'building' && !pack) setTimeout(loadBase, 10000);
    drawMap();
  }
  function showPack(canUpload) {
    const box = $('rp-pack'); if (!box) return;
    box.hidden = !canUpload;
    $('rp-pack-state').textContent = pack ? T.pack_on.replace('{l}', pack.labels.length).replace('{p}', pack.poi.length) : T.pack_off;
    $('rp-pack-del').hidden = !pack;
  }
  function autoView() {
    const pts = live.zones.map((z) => [z.x, z.z, z.r]).concat(live.players.map((p) => [p.x, p.z, 30]));
    let x0, x1, z0, z1;
    if (pts.length) {
      x0 = Math.min(...pts.map((p) => p[0] - p[2])); x1 = Math.max(...pts.map((p) => p[0] + p[2]));
      z0 = Math.min(...pts.map((p) => p[1] - p[2])); z1 = Math.max(...pts.map((p) => p[1] + p[2]));
    } else if (pack && pack.labels.length) {   // cadre des villages (± 1,5 km) : le fond entier ferait 30 km, noms illisibles
      const L = pack.labels; x0 = Math.min(...L.map((l) => l.x)) - 1500; x1 = Math.max(...L.map((l) => l.x)) + 1500;
      z0 = Math.min(...L.map((l) => l.z)) - 1500; z1 = Math.max(...L.map((l) => l.z)) + 1500;
    } else if (pack) { const im = pack.image; x0 = im.x0; z0 = im.z0; x1 = im.x0 + im.width * im.m_per_px; z1 = im.z0 + im.height * im.m_per_px; }
    else if (base) [x0, z0, x1, z1] = base.bounds;
    else return null;
    const pad = Math.max(x1 - x0, z1 - z0, 200) * 0.08; x0 -= pad; x1 += pad; z0 -= pad; z1 += pad;
    return { cx: (x0 + x1) / 2, cz: (z0 + z1) / 2, k: Math.min(800 / (x1 - x0), 420 / (z1 - z0)) };
  }
  function polyline(p, X, Y) { let s = ''; for (let i = 0; i < p.length; i += 2) s += X(p[i]).toFixed(1) + ',' + Y(p[i + 1]).toFixed(1) + ' '; return s; }
  // thèmes de points cachés par l'admin (demande du 11/12/2026) : mémorisés dans le navigateur
  const THEME = { gas: 'station', station: 'station', garage: 'garage', dealer: 'dealer', radar: 'radar', toll: 'toll', landmark: 'landmark', statue: 'landmark',
    meet: 'meet', hotel: 'food', restaurant: 'food', pickup: 'mission', dropoff: 'mission' };
  let hiddenThemes;
  try { hiddenThemes = new Set(JSON.parse(localStorage.getItem('rp_map_hidden') || '[]')); } catch (e) { hiddenThemes = new Set(); }
  const shown = (kind) => !hiddenThemes.has(THEME[kind] || kind);
  T.themes.forEach(([k, label]) => {
    const cb = el('input', { type: 'checkbox', id: 'rp-th-' + k });
    cb.checked = !hiddenThemes.has(k);
    cb.addEventListener('change', () => { cb.checked ? hiddenThemes.delete(k) : hiddenThemes.add(k);
      localStorage.setItem('rp_map_hidden', JSON.stringify([...hiddenThemes])); drawMap(); });
    $('rp-map-themes').append(el('label', { for: 'rp-th-' + k }, cb, ' ' + label));
  });

  let drawn = null;   // cadre du dernier dessin complet : tant qu'il ne bouge pas, seules les voitures sont redessinées
  const sameView = (a, b) => a && b && a.k === b.k && a.cx === b.cx && a.cz === b.cz;
  function drawMap() {
    const svg = $('rp-map'); svg.replaceChildren();
    const v = view || autoView();
    drawn = v;
    if (!v) { svg.append(el('svg:text', { x: 400, y: 210, 'text-anchor': 'middle', class: 't-landmark' }, baseState === 'building' ? T.map_loading : T.none)); return; }
    const k = v.k;
    const X = (x) => (x - v.cx) * k + 400, Y = (z) => (z - v.cz) * k + 210;
    svg.classList.toggle('poster', !!pack);
    const loopW = Math.min(12, Math.max(1.5, k * 9));
    if (pack) {
      const im = pack.image;
      svg.append(el('svg:image', { href: '/admin/rp/api/basemap/image?v=' + pack.stamp, x: X(im.x0), y: Y(im.z0),
        width: im.width * im.m_per_px * k, height: im.height * im.m_per_px * k, preserveAspectRatio: 'none' }));
      pack.loop.forEach((l) => svg.append(el('svg:polyline', { points: polyline(l, X, Y), class: 'loop', 'stroke-width': loopW })));
      const vis = (x, z) => X(x) > -50 && X(x) < 850 && Y(z) > -20 && Y(z) < 440;
      if (k > 0.08) pack.poi.forEach((p) => {   // lieux : à partir d'une vue de ~10 km de large ; noms en zoom serré
        if (!vis(p.x, p.z) || !shown(p.kind)) return;
        svg.append(el('svg:circle', { cx: X(p.x), cy: Y(p.z), r: 4, class: 'poi p-' + p.kind }, el('svg:title', {}, p.name)));
        if (k > 0.3) svg.append(el('svg:text', { x: X(p.x) + 7, y: Y(p.z) + 4, 'font-size': 11, class: 'poi-t p-' + p.kind,
          'paint-order': 'stroke', stroke: 'var(--bg-input)', 'stroke-width': 3 }, p.name));
      });
      pack.labels.forEach((l) => {
        if (!vis(l.x, l.z) || (l.kind === 1 && k < 0.04) || hiddenThemes.has('town')) return;
        svg.append(el('svg:text', { x: X(l.x), y: Y(l.z), 'text-anchor': 'middle', 'font-size': l.kind === 2 ? 15 : 12, 'font-weight': 700,
          class: 'town', 'paint-order': 'stroke', stroke: 'var(--bg-input)', 'stroke-width': 4 }, l.name.toUpperCase()));
      });
    } else if (base) {
      const vx0 = v.cx - 400 / k, vx1 = v.cx + 400 / k, vz0 = v.cz - 210 / k, vz1 = v.cz + 210 / k;
      const w = Math.min(10, Math.max(1, k * 7));
      base.roads.forEach((r) => {
        if (r.bb[2] < vx0 || r.bb[0] > vx1 || r.bb[3] < vz0 || r.bb[1] > vz1) return;   // hors du cadre
        svg.append(el('svg:polyline', { points: polyline(r.p, X, Y), class: 'road k' + r.k, 'stroke-width': w }));
      });
      base.loop.forEach((l) => svg.append(el('svg:polyline', { points: polyline(l, X, Y), class: 'loop', 'stroke-width': loopW })));
    }
    live.zones.forEach((z) => {
      if (!shown(z.kind)) return;
      svg.append(el('svg:circle', { cx: X(z.x), cy: Y(z.z), r: Math.max(5, z.r * k), class: 'z-' + z.kind }));
      const zy = Y(z.z) - Math.max(5, z.r * k) - 5;
      svg.append(el('svg:text', { x: Math.min(790, Math.max(10, X(z.x))), y: zy < 14 ? Y(z.z) + Math.max(5, z.r * k) + 14 : zy,
        'text-anchor': X(z.x) < 60 ? 'start' : X(z.x) > 740 ? 'end' : 'middle', 'font-size': 12, class: 't-' + z.kind,
        'paint-order': 'stroke', stroke: 'var(--bg-input)', 'stroke-width': 3 }, z.name));
    });
    const cars = el('svg:g', { id: 'rp-map-cars' }); svg.append(cars);
    drawCars(v, cars);
  }
  function drawCars(v, cars) {
    cars = cars || $('rp-map-cars'); cars.replaceChildren();
    const k = v.k;
    const X = (x) => (x - v.cx) * k + 400, Y = (z) => (z - v.cz) * k + 210;
    live.players.forEach((p) => {
      const tr = p.trail.concat([[p.x, p.z]]);   // trace prolongée jusqu'à la voiture (elle ne garde qu'un point par seconde)
      if (tr.length > 1) cars.append(el('svg:polyline', { points: tr.map((t) => X(t[0]) + ',' + Y(t[1])).join(' '), class: 'trail', 'stroke-width': 3 }));
      cars.append(el('svg:circle', { cx: X(p.x), cy: Y(p.z), r: 7, class: 'car' }));
      const right = X(p.x) > 560;  // étiquette du côté libre : jamais coupée par le bord de la carte
      cars.append(el('svg:text', { x: X(p.x) + (right ? -10 : 10), y: Math.max(14, Y(p.z) - 10), 'font-size': 12, 'font-weight': 600,
        'text-anchor': right ? 'end' : 'start', class: 't-car', 'paint-order': 'stroke', stroke: 'var(--bg-input)', 'stroke-width': 4 },
        p.name + (p.speed === null || p.speed === undefined ? '' : ' · ' + p.speed) + (p.mission ? ' · ' + p.mission : '')));
    });
  }
  async function loadLive() {
    const d = await api('/admin/rp/api/live');
    if (!d.ok) return;
    live = d;
    $('rp-online').textContent = d.players.length;
    $('rp-presence').textContent = d.presence_checked ? T.presence_on : T.presence_off;
    $('rp-presence').className = 'rp-pill ' + (d.presence_checked ? 'ok' : 'bad');
    const list = $('rp-live-list'); list.replaceChildren();
    d.players.forEach((p) => list.append(el('div', { class: 'rp-row' }, el('span', {}, p.name + ' · ' + (p.car || '?')), el('span', { class: 'rp-num' }, p.speed === null || p.speed === undefined ? '—' : p.speed + ' km/h'))));
    const sel = $('rz-from'), keep = sel.value, who = d.players.map((p) => p.steam_id + p.name).join('|');
    if (sel.dataset.who !== who) {   // reconstruite seulement si la liste change : sinon elle se refermerait sous la souris
      sel.dataset.who = who;
      sel.replaceChildren(el('option', { value: '' }, '—'), ...d.players.map((p) => el('option', { value: p.steam_id }, p.name)));
      sel.value = keep;
    }
    const v = view || autoView();
    if (sameView(v, drawn) && $('rp-cars')) drawCars(v); else drawMap();
  }
  $('rz-from').addEventListener('change', (e) => {
    const p = live.players.find((x) => x.steam_id === e.target.value);
    if (p) { $('rz-x').value = p.x.toFixed(1); $('rz-z').value = p.z.toFixed(1); }
  });

  async function loadPlayers() {
    const d = await api('/admin/rp/api/players'); const tb = $('rp-players'); tb.replaceChildren();
    (d.players || []).forEach((p) => {
      const amt = el('input', { class: 'form-control', type: 'number', step: '1', style: 'max-width:110px', 'aria-label': T.amount });
      const note = el('input', { class: 'form-control', maxlength: '200', style: 'max-width:200px', 'aria-label': T.reason });
      tb.append(el('tr', {}, el('td', {}, p.name), el('td', { class: 'rp-num' }, fmt(p.balance)), el('td', { class: 'rp-num' }, p.points), el('td', { class: 'rp-num' }, p.xp),
        el('td', {}, el('span', { class: 'flex gap-2' }, amt, note, el('button', { type: 'button', class: 'btn btn-secondary', onclick: async () => {
          const r = await api('/admin/rp/api/players/' + p.steam_id + '/adjust', 'POST', { amount: parseInt(amt.value, 10), note: note.value });
          say('rp-players-msg', r.ok ? T.done : T.err + ' ' + (r.error || ''), r.ok); if (r.ok) loadPlayers();
        } }, T.adjust))),
        el('td', {}, el('button', { type: 'button', class: 'btn btn-ghost', onclick: async () => {
          await api('/admin/rp/api/players/' + p.steam_id + '/freeze', 'POST', { on: !p.frozen }); loadPlayers();
        } }, p.frozen ? T.unfreeze : T.freeze),
          el('button', { type: 'button', class: 'btn btn-ghost', 'aria-pressed': p.role === 'police' ? 'true' : 'false', onclick: async () => {
            const r = await api('/admin/rp/api/players/' + p.steam_id + '/role', 'POST', { role: p.role === 'police' ? null : 'police' });
            say('rp-players-msg', r.ok ? T.done : T.err + ' ' + (r.error || ''), r.ok); loadPlayers();
          } }, p.role === 'police' ? T.police_off : T.police_on))));
    });
  }

  async function loadLog() {
    const d = await api('/admin/rp/api/activity');
    const f = $('rp-log-fines'); f.replaceChildren();
    (d.fines || []).forEach((x) => f.append(el('tr', {}, el('td', {}, when(x.at)), el('td', {}, x.who), el('td', {}, (T.reasons[x.reason] || x.reason) + (x.detail ? ' · ' + x.detail : '')),
      el('td', { class: 'rp-num' }, fmt(x.amount)), el('td', {}, T.states[x.state] || x.state),
      el('td', {}, x.state !== 'cancelled' ? el('button', { type: 'button', class: 'btn btn-ghost', onclick: async () => { await api('/admin/rp/api/fines/' + x.id + '/cancel', 'POST'); loadLog(); } }, T.cancel) : ''))));
    const t = $('rp-log-tx'); t.replaceChildren();
    (d.transactions || []).forEach((x) => t.append(el('tr', {}, el('td', {}, when(x.at)), el('td', {}, x.who), el('td', {}, (T.kinds[x.kind] || x.kind) + (x.note ? ' · ' + x.note : '')),
      el('td', { class: 'rp-num ' + (x.amount >= 0 ? 'rp-pos' : 'rp-neg') }, fmt(x.amount)), el('td', {}, x.actor || ''))));
  }

  async function loadZones() {
    const d = await api('/admin/rp/api/zones'); const tb = $('rp-zones'); tb.replaceChildren();
    (d.zones || []).filter((z) => z.enabled).forEach((z) => tb.append(el('tr', {}, el('td', {}, T.zkinds[z.kind] || z.kind), el('td', {}, z.name),
      el('td', { class: 'rp-num' }, z.x.toFixed(1)), el('td', { class: 'rp-num' }, z.z.toFixed(1)), el('td', { class: 'rp-num' }, z.r),
      el('td', {}, el('button', { type: 'button', class: 'btn btn-ghost', onclick: async () => { await api('/admin/rp/api/zones/' + z.id, 'DELETE'); loadZones(); } }, T.delete)))));
  }
  $('rp-zone-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const params = {};
    if ($('rz-limit').value) params.limit = parseFloat($('rz-limit').value);
    if ($('rz-price').value) params.price = parseFloat($('rz-price').value);
    const r = await api('/admin/rp/api/zones', 'POST', { kind: $('rz-kind').value, name: $('rz-name').value, x: parseFloat($('rz-x').value),
      z: parseFloat($('rz-z').value), r: parseFloat($('rz-r').value), params });
    say('rp-zone-msg', r.ok ? T.done : T.err + ' ' + r.error, r.ok);
    if (r.ok) { $('rz-name').value = ''; loadZones(); }
  });
  $('rp-import-btn').addEventListener('click', async () => {
    let data;
    try { data = JSON.parse($('rp-import').value); } catch (e) { return say('rp-import-msg', T.err + ' JSON', false); }
    const r = await api('/admin/rp/api/zones/import', 'POST', data);
    say('rp-import-msg', r.ok ? T.done + ' (' + r.count + ')' : T.err + ' ' + r.error + (r.index !== undefined ? ' #' + r.index : ''), r.ok);
    if (r.ok) loadZones();
  });

  async function loadCars() {
    const d = await api('/admin/rp/api/cars'); const tb = $('rp-cars'); tb.replaceChildren();
    (d.cars || []).forEach((c) => tb.append(el('tr', { style: 'cursor:pointer', onclick: () => {
      $('rc-key').value = c.key; $('rc-label').value = c.label; $('rc-price').value = c.price; $('rc-class').value = c.klass || ''; $('rc-sale').checked = c.on_sale;
    } }, el('td', { class: 'rp-num' }, c.key), el('td', {}, c.label), el('td', { class: 'rp-num' }, fmt(c.price)), el('td', {}, c.klass || ''), el('td', {}, c.on_sale ? T.yes : T.no))));
  }
  $('rp-car-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const r = await api('/admin/rp/api/cars', 'POST', { key: $('rc-key').value, label: $('rc-label').value, price: parseInt($('rc-price').value, 10),
      klass: $('rc-class').value, on_sale: $('rc-sale').checked });
    say('rp-car-msg', r.ok ? T.done : T.err + ' ' + r.error, r.ok);
    if (r.ok) { e.target.reset(); $('rc-sale').checked = true; loadCars(); }
  });

  $('rp-cars-fill').addEventListener('click', async () => {
    const r = await api('/admin/rp/api/cars/fill', 'POST');
    say('rp-car-msg', r.ok ? T.done + ' (+' + r.added + ')' : T.err, r.ok); if (r.ok) loadCars();
  });

  async function loadSeason() {
    const d = await api('/admin/rp/api/season'); const s = d.season;
    $('rp-season-n').textContent = s ? s.number : '';
    $('rp-season-info').textContent = s ? T.season_info.replace('{s}', when(s.started)).replace('{e}', when(s.ends)) : T.season_off;
    $('rp-season-close').hidden = !s;
    const top = $('rp-season-top'); top.replaceChildren();
    if (s) {
      s.top.forEach((r) => top.append(el('div', { class: 'rp-row' }, el('span', {}, r.rank + '. ' + r.name), el('span', { class: 'rp-num' }, fmt(r.score)))));
      if (!s.top.length) top.append(el('p', { class: 'rp-empty' }, T.season_empty));
    }
  }
  $('rp-season-close').addEventListener('click', async () => {
    if (!confirm(T.season_confirm)) return;
    const r = await api('/admin/rp/api/season/close', 'POST');
    say('rp-season-msg', r.ok ? '✓' : (r.error || '✗'), r.ok); loadSeason();
  });

  async function loadConfig() {
    loadSeason();
    const d = await api('/admin/rp/api/config'); const f = $('rp-config-form'); f.replaceChildren();
    f.append(el('label', { for: 'rcfg-currency' }, T.curLabel,
      el('input', { id: 'rcfg-currency', class: 'form-control', type: 'text', maxlength: '8', value: d.currency })));
    Object.keys(T.cfg).forEach((k) => f.append(el('label', { for: 'rcfg-' + k }, T.cfg[k],
      el('input', { id: 'rcfg-' + k, class: 'form-control', type: 'number', min: '0', step: 'any', value: d.config[k] }))));
    $('rp-speeding').value = d.config.speeding.map((r) => r.join(' ; ')).join('\n');
  }
  $('rp-config-save').addEventListener('click', async () => {
    const body = {};
    Object.keys(T.cfg).forEach((k) => { const v = parseFloat($('rcfg-' + k).value); if (Number.isFinite(v) && v >= 0) body[k] = v; });
    const rows = $('rp-speeding').value.split('\n').map((l) => l.split(';').map((x) => parseFloat(x))).filter((r) => r.length === 3 && r.every(Number.isFinite));
    if (rows.length) body.speeding = rows.sort((a, b) => a[0] - b[0]);
    body.currency = $('rcfg-currency').value;
    const r = await api('/admin/rp/api/config', 'POST', body);
    if (r.ok) { $('rp-config-cur').textContent = r.currency; $('rcfg-currency').value = r.currency; }
    say('rp-config-msg', r.ok ? T.done : T.err, r.ok);
  });

  const ACCESS = ['zcoach', 'car', 'licence', 'frozen', 'staff'];
  function showAccess(d) {
    const box = $('ra-servers'); box.replaceChildren();
    d.servers.forEach((s) => {
      const i = el('input', { type: 'checkbox', id: 'ra-s' + s.id, value: s.id }); i.checked = d.access.servers.includes(s.id);
      box.append(el('label', { class: 'rp-switch', for: 'ra-s' + s.id }, i, s.name));
    });
    ACCESS.forEach((k) => { $('ra-' + k).checked = d.access[k]; });
    $('ra-grace').value = d.access.grace_s; $('ra-bot').hidden = d.bot; $('ra-admin').hidden = d.admin_password !== false;
    const k = $('ra-kicks'); k.replaceChildren();
    d.kicks.forEach((x) => k.append(el('div', { class: 'rp-row' }, el('span', {}, x.name + ' · ' + T.kickWhy[x.reason] + (x.sent ? '' : ' · ' + T.kickFail)),
      el('span', { class: 'rp-num' }, new Date(x.at * 1000).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' })))));
    if (!d.kicks.length) k.append(el('p', { class: 'rp-empty' }, T.none));
  }
  async function loadAccess() { const d = await api('/admin/rp/api/access'); if (d.ok) showAccess(d); else say('ra-msg', T.net, false); }
  $('ra-save').addEventListener('click', async () => {
    const body = { servers: [...$('ra-servers').querySelectorAll('input:checked')].map((i) => parseInt(i.value, 10)) };
    ACCESS.forEach((k) => { body[k] = $('ra-' + k).checked; });
    const g = parseInt($('ra-grace').value, 10); if (Number.isFinite(g)) body.grace_s = g;
    const r = await api('/admin/rp/api/access', 'POST', body);
    if (r.ok) showAccess(r);
    say('ra-msg', r.ok ? T.done : T.err, r.ok);
  });

  $('rp-endpoint').textContent = location.origin + '/api/rp/v1/discord';
  $('rp-discord-register').addEventListener('click', async () => {
    const r = await api('/admin/rp/api/discord/register', 'POST');
    say('rp-discord-msg', r.ok ? T.done + ' (' + r.commands + ')' : T.err + ' ' + (r.detail || r.error), r.ok);
  });

  // zoom et déplacement : la position du curseur reste fixe sous le zoom
  const mapSvg = $('rp-map');
  const toMap = (ev) => { const r = mapSvg.getBoundingClientRect(), s = Math.max(800 / r.width, 420 / r.height);
    return [(ev.clientX - r.left - r.width / 2) * s + 400, (ev.clientY - r.top - r.height / 2) * s + 210]; };
  function zoom(f, px = 400, py = 210) {
    const v = view || autoView(); if (!v) return;
    const k = Math.min(40, Math.max(0.005, v.k * f));
    view = { k, cx: v.cx + (px - 400) / v.k - (px - 400) / k, cz: v.cz + (py - 210) / v.k - (py - 210) / k };
    drawMap();
  }
  mapSvg.addEventListener('wheel', (ev) => { ev.preventDefault(); const [px, py] = toMap(ev); zoom(ev.deltaY < 0 ? 1.25 : 0.8, px, py); }, { passive: false });
  let drag = null;
  mapSvg.addEventListener('pointerdown', (ev) => { const v = view || autoView(); if (!v) return;
    drag = { at: toMap(ev), v }; mapSvg.setPointerCapture(ev.pointerId); mapSvg.classList.add('drag'); });
  mapSvg.addEventListener('pointermove', (ev) => { if (!drag) return; const [px, py] = toMap(ev);
    view = { k: drag.v.k, cx: drag.v.cx - (px - drag.at[0]) / drag.v.k, cz: drag.v.cz - (py - drag.at[1]) / drag.v.k }; drawMap(); });
  const stop = () => { drag = null; mapSvg.classList.remove('drag'); };
  mapSvg.addEventListener('pointerup', stop); mapSvg.addEventListener('pointercancel', stop);
  $('rp-zoom-in').addEventListener('click', () => zoom(1.5));
  $('rp-zoom-out').addEventListener('click', () => zoom(1 / 1.5));
  $('rp-zoom-fit').addEventListener('click', () => { view = null; drawMap(); });
  if ($('rp-pack')) {
    const token = document.querySelector('meta[name="csrf-token"]')?.content || '';
    $('rp-pack-send').addEventListener('click', async () => {
      const f = $('rp-pack-file').files[0]; if (!f) return say('rp-pack-msg', T.pack_pick, false);
      const fd = new FormData(); fd.append('pack', f);
      say('rp-pack-msg', T.pack_sending, true);
      let r;
      try { r = await (await fetch('/admin/rp/api/basemap/pack', { method: 'POST', headers: { 'X-CSRFToken': token }, body: fd })).json(); } catch (e) { r = { ok: false, error: 'net' }; }
      say('rp-pack-msg', r.ok ? T.done : T.err + ' ' + (T.pack_err[r.error] || r.error), r.ok);
      if (r.ok) { $('rp-pack-file').value = ''; view = null; loadBase(); }
    });
    $('rp-pack-del').addEventListener('click', async () => {
      if (!confirm(T.pack_del_confirm)) return;
      const r = await api('/admin/rp/api/basemap/pack', 'DELETE');
      say('rp-pack-msg', r.ok ? T.done : T.err, r.ok); if (r.ok) { view = null; loadBase(); }
    });
  }
  loadBase();
  loadLive();
  let polling = false;   // une requête lente ne s'empile pas sous la suivante
  setInterval(async () => {
    if (polling || document.hidden || $('rp-pane-map').hidden) return;
    polling = true;
    try { await loadLive(); } finally { polling = false; }
  }, 500);   // le bot reçoit ~17 positions/s : 0,5 s = ~28 m entre deux points à 200 km/h
})();
