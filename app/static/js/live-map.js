/* Carte live du freeroam (page /live/carte).
 *
 * Repère : coordonnées du jeu en mètres, x vers la droite et z vers le bas — même convention que la carte du staff RP
 * (dans le repère du jeu z monte, l'afficher tel quel donnerait une carte en miroir).
 * Le groupe #fm-view porte un seul transform (translation + échelle) : tout le dessin reste en mètres monde, et les
 * traits gardent leur épaisseur grâce à vector-effect="non-scaling-stroke".
 *
 * Deux sources de position, renvoyées par /api/live/carte (champ `source`) :
 *   'udp' — état relayé au bot par le serveur : position précise, vitesse, régime, rapport, trace ;
 *   'map' — carte du monde du freeroam (serveur 0.10.2) : toutes les voitures, au mètre près, sans vitesse.
 */
(function () {
  'use strict';
  const T = window.FM_T || {};
  const VB_W = 1600, VB_H = 900;
  const REFRESH_MS = 1000;
  // Sens du cap : le jeu donne un angle en radians (octet * 2*pi/256 - pi pour la carte du monde). Le signe et l'origine
  // restent à caler sur une voiture réelle (todo #7534) ; ces deux constantes suffisent à le corriger.
  const HEADING_SIGN = -1, HEADING_OFFSET_DEG = 0;

  const $ = (id) => document.getElementById(id);
  const svgEl = (tag, attrs, ...kids) => {
    const n = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const k in attrs || {}) if (attrs[k] !== null && attrs[k] !== undefined) n.setAttribute(k, attrs[k]);
    kids.forEach((c) => n.append(c));
    return n;
  };

  let pack = null;          // { image, labels, poi, loop }
  let view = null;          // { cx, cz, k } en mètres monde
  let userMoved = false;    // l'admin a zoomé ou déplacé : on ne recadre plus tout seul
  let cars = [];

  function worldBounds() {
    if (cars.length) {
      const xs = cars.map((c) => c.x), zs = cars.map((c) => c.z);
      return [Math.min(...xs), Math.min(...zs), Math.max(...xs), Math.max(...zs)];
    }
    if (pack && pack.labels && pack.labels.length) {
      const L = pack.labels;
      return [Math.min(...L.map((l) => l.x)), Math.min(...L.map((l) => l.z)),
              Math.max(...L.map((l) => l.x)), Math.max(...L.map((l) => l.z))];
    }
    if (pack && pack.image) {
      const im = pack.image;
      return [im.x0, im.z0, im.x0 + im.width * im.m_per_px, im.z0 + im.height * im.m_per_px];
    }
    return null;
  }

  function autoView() {
    const b = worldBounds();
    if (!b) return null;
    let [x0, z0, x1, z1] = b;
    const pad = Math.max(x1 - x0, z1 - z0, 400) * 0.12;
    x0 -= pad; z0 -= pad; x1 += pad; z1 += pad;
    return { cx: (x0 + x1) / 2, cz: (z0 + z1) / 2,
             k: Math.min(VB_W / Math.max(x1 - x0, 1), VB_H / Math.max(z1 - z0, 1)) };
  }

  function applyView() {
    const v = view || autoView();
    if (!v) return;
    view = v;
    $('fm-view').setAttribute('transform',
      'translate(' + (VB_W / 2) + ',' + (VB_H / 2) + ') scale(' + v.k + ') translate(' + (-v.cx) + ',' + (-v.cz) + ')');
  }

  function drawBackground() {
    const img = $('fm-bg'), loop = $('fm-loop'), poi = $('fm-poi');
    loop.replaceChildren(); poi.replaceChildren();
    if (!pack || !pack.image || !pack.image.url) { img.removeAttribute('href'); img.setAttribute('width', 0); return; }
    const im = pack.image;
    img.setAttribute('href', im.url);
    img.setAttribute('x', im.x0); img.setAttribute('y', im.z0);
    img.setAttribute('width', im.width * im.m_per_px);
    img.setAttribute('height', im.height * im.m_per_px);
    (pack.loop || []).forEach((line) => {
      let pts = '';
      for (let i = 0; i < line.length; i += 2) pts += line[i].toFixed(1) + ',' + line[i + 1].toFixed(1) + ' ';
      loop.append(svgEl('polyline', { points: pts, 'vector-effect': 'non-scaling-stroke' }));
    });
    (pack.labels || []).forEach((l) => poi.append(svgEl('circle',
      { cx: l.x, cy: l.z, r: 60 / Math.max(view ? view.k : 1, 0.001), fill: '#fbbf24', 'fill-opacity': 0.55 },
      svgEl('title', {}, document.createTextNode(l.name)))));
  }

  function drawCars() {
    const g = $('fm-cars');
    g.replaceChildren();
    const r = 9 / Math.max(view ? view.k : 1, 0.0001);     // rayon constant à l'écran
    cars.forEach((c) => {
      const live = c.source === 'udp';
      const deg = HEADING_SIGN * (c.heading || 0) * 180 / Math.PI + HEADING_OFFSET_DEG;
      const marker = svgEl('g', { transform: 'translate(' + c.x + ',' + c.z + ') rotate(' + deg.toFixed(1) + ')' },
        svgEl('circle', { r: r, fill: live ? '#38bdf8' : '#a3a3a3', 'fill-opacity': live ? 0.95 : 0.65 }),
        svgEl('line', { x1: 0, y1: 0, x2: 0, y2: -r * 2.2, stroke: live ? '#38bdf8' : '#a3a3a3',
                        'stroke-width': 2, 'vector-effect': 'non-scaling-stroke' }));
      const label = c.name + (c.speed === null || c.speed === undefined
        ? ' — ' + (T.nospeed || '') : ' — ' + Math.round(c.speed) + ' km/h');
      marker.append(svgEl('title', {}, document.createTextNode(label)));
      if (c.trail && c.trail.length > 1) {
        g.append(svgEl('polyline', { points: c.trail.map((p) => p[0] + ',' + p[1]).join(' '), fill: 'none',
                                     stroke: '#38bdf8', 'stroke-opacity': 0.35, 'stroke-width': 2,
                                     'vector-effect': 'non-scaling-stroke' }));
      }
      g.append(marker);
    });
  }

  function drawList() {
    const list = $('fm-list');
    list.replaceChildren();
    cars.slice().sort((a, b) => a.name.localeCompare(b.name)).forEach((c) => {
      const row = document.createElement('div');
      row.className = 'flex items-center justify-between gap-3 border-b border-white/5 py-1';
      const left = document.createElement('span');
      left.textContent = c.name;
      const right = document.createElement('span');
      right.className = 'text-dim';
      right.textContent = (c.speed === null || c.speed === undefined)
        ? (T.nospeed || '') : Math.round(c.speed) + ' km/h';
      row.append(left, right);
      list.append(row);
    });
  }

  function render(d) {
    cars = d.cars || [];
    pack = (d.image || (d.labels && d.labels.length)) ? { image: d.image, labels: d.labels, poi: d.poi, loop: d.loop } : null;
    if (!userMoved) view = autoView();
    applyView();
    drawBackground();
    drawCars();
    drawList();
    $('fm-count').textContent = cars.length + ' ' + (T.cars || '');
    const empty = $('fm-empty');
    if (!d.connected) empty.textContent = T.offline || '';
    else if (!cars.length) empty.textContent = T.waiting || '';
    else if (!pack) empty.textContent = '';
    else empty.textContent = '';
    empty.hidden = !empty.textContent;
    $('fm-state').textContent = d.connected ? '' : (T.offline || '');
  }

  async function refresh() {
    try {
      const r = await fetch(window.FM_URL + '?server=' + encodeURIComponent(window.FM_SERVER_ID),
                            { headers: { 'Accept': 'application/json' } });
      if (!r.ok) return;
      const d = await r.json();
      if (d && d.ok) render(d);
    } catch (e) { /* réseau : on retentera au prochain tour */ }
  }

  // Zoom à la molette et déplacement au glisser, sur le cadre de la carte.
  const wrap = $('fm-wrap');
  wrap.addEventListener('wheel', (ev) => {
    if (!view) return;
    ev.preventDefault();
    userMoved = true;
    view = { cx: view.cx, cz: view.cz, k: Math.min(50, Math.max(0.002, view.k * (ev.deltaY < 0 ? 1.2 : 1 / 1.2))) };
    applyView(); drawBackground(); drawCars();
  }, { passive: false });

  let drag = null;
  wrap.addEventListener('pointerdown', (ev) => {
    if (!view) return;
    drag = { x: ev.clientX, y: ev.clientY, cx: view.cx, cz: view.cz, w: wrap.clientWidth || VB_W };
    wrap.setPointerCapture(ev.pointerId);
  });
  wrap.addEventListener('pointermove', (ev) => {
    if (!drag || !view) return;
    userMoved = true;
    const scale = (VB_W / drag.w) / view.k;          // pixels écran -> mètres monde
    view = { cx: drag.cx - (ev.clientX - drag.x) * scale, cz: drag.cz - (ev.clientY - drag.y) * scale, k: view.k };
    applyView();
  });
  const endDrag = () => { drag = null; };
  wrap.addEventListener('pointerup', endDrag);
  wrap.addEventListener('pointercancel', endDrag);

  $('fm-reset').addEventListener('click', () => { userMoved = false; view = autoView(); applyView(); drawBackground(); drawCars(); });

  $('fm-svg').setAttribute('viewBox', '0 0 ' + VB_W + ' ' + VB_H);
  refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, REFRESH_MS);
})();
