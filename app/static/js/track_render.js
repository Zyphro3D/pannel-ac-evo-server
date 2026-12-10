// Plan d'un circuit au style « D4 » (choix de Florian, 10/12) : bords de piste gris, trait au centre de la couleur du secteur,
// ligne d'arrivée en damier, limites de secteur en trait sombre ; pilotes en petite flèche blanche dans le sens de course.
// Tracé : chemin de static/img/tracks/<slug>.svg (viewBox 400×400) ; secteurs : app/services/track_sectors.py.
(function () {
  const NS = 'http://www.w3.org/2000/svg';
  const COLORS = ['#ff3b45', '#ffc400', '#38a8ff', '#3fd28a'];
  const cache = {};

  function parse(txt) {
    const m = /<path[^>]*\sd="([^"]+)"/.exec(txt || '');
    if (!m) return [];
    const out = [], re = /(-?[\d.]+),(-?[\d.]+)/g;
    let p;
    while ((p = re.exec(m[1]))) out.push([+p[1], +p[2]]);
    return out;
  }
  // points du chemin d'un plan, lus une fois par adresse
  function load(url) {
    if (!cache[url]) cache[url] = fetch(url).then((r) => (r.ok ? r.text() : '')).then(parse).catch(() => []);
    return cache[url];
  }
  function add(svg, tag, attrs) {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    svg.appendChild(e);
    return e;
  }
  // indices du chemin dans l'ordre de course, ligne d'arrivée en tête ; null si les secteurs ne vont pas avec ce plan
  function raceOrder(n, sec) {
    if (!sec || sec.n !== n) return null;
    let seq = Array.from({ length: n }, (_, i) => i);
    if (sec.rev) seq.reverse();
    const k = seq.indexOf(sec.start);
    return k < 0 ? null : seq.slice(k).concat(seq.slice(0, k));
  }
  function across(pts, i, half) {   // segment perpendiculaire à la piste au point i
    const n = pts.length, a = pts[(i - 3 + n) % n], b = pts[(i + 3) % n], p = pts[i];
    let tx = b[0] - a[0], ty = b[1] - a[1];
    const l = Math.hypot(tx, ty) || 1; tx /= l; ty /= l;
    return { x1: p[0] - ty * half, y1: p[1] + tx * half, x2: p[0] + ty * half, y2: p[1] - tx * half };
  }
  // pilots : [{x, y, heading (radians, sens de la marche), label}] en coordonnées du plan
  function draw(svg, pts, sec, pilots) {
    svg.replaceChildren();
    const n = pts.length;
    if (!n) return;
    const seq = raceOrder(n, sec);
    const line = (idx) => idx.map((i) => pts[i][0].toFixed(1) + ',' + pts[i][1].toFixed(1)).join(' ');
    const all = Array.from({ length: n }, (_, i) => i);
    add(svg, 'polyline', { points: line(all.concat([0])), class: 'trk-edge' });
    if (!seq) {
      add(svg, 'polyline', { points: line(all.concat([0])), class: 'trk-line', stroke: '#f4f4f4' });
      return;
    }
    const cuts = [0].concat(sec.splits.map((i) => seq.indexOf(i)).filter((k) => k > 0).sort((a, b) => a - b), [n]);
    for (let s = 0; s < cuts.length - 1; s++) {
      const idx = seq.slice(cuts[s], cuts[s + 1] + 1);
      if (cuts[s + 1] === n) idx.push(seq[0]);
      add(svg, 'polyline', { points: line(idx), class: 'trk-line', stroke: COLORS[s % COLORS.length] });
    }
    cuts.slice(1, -1).forEach((k) => add(svg, 'line', Object.assign(across(pts, seq[k], 7), { class: 'trk-split' })));
    const fin = across(pts, sec.start, 8);
    add(svg, 'line', Object.assign({}, fin, { class: 'trk-finish' }));
    add(svg, 'line', Object.assign({}, fin, { class: 'trk-finish-check' }));
    (pilots || []).forEach((p) => {
      const c = Math.cos(p.heading || 0), s = Math.sin(p.heading || 0);
      const tri = [[7, 0], [-5, 5], [-5, -5]].map(([u, v]) => (p.x + u * c - v * s).toFixed(1) + ',' + (p.y + u * s + v * c).toFixed(1)).join(' ');
      const g = add(svg, 'polygon', { points: tri, class: 'trk-car' });
      if (p.label) { const t = document.createElementNS(NS, 'title'); t.textContent = p.label; g.appendChild(t); }
    });
  }
  // nombre de secteurs dessinés (0 = plan d'une seule couleur), pour la légende
  function sectorCount(n, sec) { return raceOrder(n, sec) ? sec.splits.length + 1 : 0; }

  window.TrackRender = { load, draw, sectorCount, COLORS };
})();
