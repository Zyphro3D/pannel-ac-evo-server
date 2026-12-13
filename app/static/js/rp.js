/* Page RP du joueur : lit /rp/api/me et envoie les actions (CSRF par _csrfHeaders d'app.js). Textes traduits dans #rp-t. */
(function () {
  const root = document.getElementById('rp-player');
  if (!root || !document.getElementById('rp-consent')) return;   // sans compte Steam lié, la page n'a que son message
  const T = JSON.parse(document.getElementById('rp-t').textContent);
  const $ = (id) => document.getElementById(id);
  const fmt = (n) => Number(n).toLocaleString();

  function el(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => { if (k === 'class') e.className = v; else if (k.startsWith('on')) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v); });
    kids.flat().forEach((k) => e.append(k instanceof Node ? k : document.createTextNode(String(k ?? ''))));
    return e;
  }
  function say(id, text, ok) { const m = $(id); if (!m) return; m.textContent = text || ''; m.className = 'rp-msg ' + (ok ? 'ok' : 'err'); }
  async function post(url, body) {
    try {
      const r = await fetch(url, { method: 'POST', headers: _csrfHeaders(), body: JSON.stringify(body || {}) });
      return await r.json();
    } catch (e) { return { ok: false, error: 'net' }; }
  }
  const errText = (d) => T.err[d.error] || T.err.net;

  function row(left, right) { return el('div', { class: 'rp-row' }, left, right); }

  let placesOpen = false;
  function renderPassport(s) {
    $('rp-stamps').textContent = s.count;
    $('rp-stamps-total').textContent = '/ ' + s.total;
    $('rp-stamps-bar').style.width = (s.total ? Math.min(100, 100 * s.count / s.total) : 0) + '%';
    const box = $('rp-places'); box.replaceChildren();
    const shown = placesOpen ? s.places : s.places.slice(0, 10);
    shown.forEach((p) => box.append(row(el('span', {}, p.name), el('span', { class: 'rp-num' }, new Date(p.at + 'Z').toLocaleDateString()))));
    const left = s.total - s.count;
    box.append(el('p', { class: 'rp-empty' }, !s.count ? T.no_stamp : left > 0 ? T.left.replace('{n}', left) : T.all_done));
    const more = $('rp-places-more');
    more.hidden = s.places.length <= 10;
    more.textContent = placesOpen ? T.less : T.more.replace('{n}', s.places.length);
    more.onclick = () => { placesOpen = !placesOpen; renderPassport(s); };
  }
  function renderToll(t) {
    $('rp-toll').hidden = !t.zones;
    $('rp-toll-laps').textContent = t.laps;
    $('rp-toll-rows').replaceChildren(row(el('span', {}, T.paid7), el('span', { class: 'rp-num' }, fmt(t.paid) + ' ' + T.cur)));
    if (t.price !== null) $('rp-toll-rows').append(row(el('span', {}, T.price), el('span', { class: 'rp-num' }, fmt(t.price) + ' ' + T.cur)));
  }

  function renderSeason(s) {
    $('rp-season').hidden = !s;
    if (!s) return;
    $('rp-season-n').textContent = s.number;
    $('rp-season-me').textContent = s.me ? T.season_me.replace('{r}', s.me.rank).replace('{n}', s.players).replace('{s}', fmt(s.me.score) + ' ' + T.cur) : T.season_none;
    $('rp-season-info').textContent = T.season_info.replace('{e}', new Date(s.ends + 'Z').toLocaleString([], { dateStyle: 'short', timeStyle: 'short' }))
      .replace('{p}', s.prizes.map((p) => fmt(p)).join(' / ') + ' ' + T.cur);
    $('rp-season-last').replaceChildren(s.last && s.last.podium.length
      ? el('p', { class: 'rp-empty' }, T.season_last.replace('{n}', s.last.number).replace('{p}', s.last.podium.map((r) => r.rank + '. ' + r.name).join(', '))) : '');
    const top = $('rp-season-top'); top.replaceChildren();
    s.top.forEach((r) => top.append(row(el('span', {}, r.rank + '. ' + r.name), el('span', { class: 'rp-num' }, fmt(r.score) + ' ' + T.cur))));
  }

  function renderLoan(l, share) {
    $('rp-loan').hidden = !l;
    if (!l) return;
    $('rp-loan-car').textContent = T.loan_car.replace('{c}', l.car);
    $('rp-loan-due').textContent = T.loan_due.replace('{d}', fmt(l.due) + ' ' + T.cur).replace('{t}', fmt(l.total) + ' ' + T.cur);
    $('rp-loan-bar').style.width = (l.total ? 100 * (l.total - l.due) / l.total : 0) + '%';
    const n = $('rp-loan-note');
    n.textContent = l.overdue ? T.loan_late : T.loan_note.replace('{d}', new Date(l.deadline + 'Z').toLocaleString()).replace('{s}', share);
    n.className = l.overdue ? 'rp-msg err' : 'rp-empty';
    const pay = async (amount) => {
      const r = await post('/rp/api/loan/repay', amount ? { amount } : {});
      say('rp-shop-msg', r.ok ? T.done : errText(r), r.ok); load();
    };
    $('rp-loan-pay').onclick = () => { const a = parseInt($('rp-loan-amount').value, 10); if (a > 0) pay(a); else say('rp-shop-msg', T.err.amount, false); };
    $('rp-loan-all').onclick = () => pay(null);
  }

  function renderPolice(po) {
    $('rp-police').hidden = !po;
    if (!po) return;
    $('rp-police-amount').max = po.fine_max;
    $('rp-police-note').textContent = T.police_note.replace('{max}', fmt(po.fine_max) + ' ' + T.cur).replace('{r}', po.range_m).replace('{c}', po.chase_m);
  }
  async function policeAct(path, body, chase) {
    const r = await post('/rp/api/police/' + path, Object.assign({ to_name: $('rp-police-name').value.trim() }, body));
    if (!r.ok && chase && r.error === 'busy') r.error = 'chased';
    say('rp-police-msg', r.ok ? T.done : errText(r), r.ok);
    if (r.ok) load();
  }
  $('rp-police-fine').addEventListener('click', () => policeAct('fine', { amount: parseInt($('rp-police-amount').value, 10), why: $('rp-police-why').value }));
  $('rp-police-chase').addEventListener('click', () => policeAct('chase', {}, true));

  function renderInsurance(i) {
    $('rp-ins').hidden = !i.premium;
    $('rp-ins-state').textContent = i.until ? T.ins_until.replace('{d}', new Date(i.until + 'Z').toLocaleString([], { dateStyle: 'short', timeStyle: 'short' })) : T.ins_none;
    $('rp-ins-rows').replaceChildren(
      row(el('span', {}, T.ins_premium), el('span', { class: 'rp-num' }, fmt(i.premium) + ' ' + T.cur + ' / ' + T.ins_days.replace('{n}', i.days))),
      row(el('span', {}, T.ins_cover), el('span', { class: 'rp-num' }, i.pct + ' %')));
    const b = $('rp-ins-buy');
    b.textContent = i.until ? T.ins_extend.replace('{n}', i.days) : T.ins_buy;
    b.onclick = async () => {
      b.disabled = true;
      const r = await post('/rp/api/insurance');
      b.disabled = false;
      say('rp-ins-msg', r.ok ? T.done : errText(r), r.ok); load();
    };
  }

  // garage (mes voitures, achetées ou louées) à part de la concession, qui se cherche, se filtre et se déplie
  const SHOP_N = 12;
  let shopOpen = false, shopData = null;
  function carCard(d, c, mine) {
    const act = (what, label, cls) => el('button', { type: 'button', class: 'btn ' + cls, onclick: async (ev) => {
      ev.target.disabled = true;
      const r = await post('/rp/api/cars/' + c.id + '/' + what);
      say('rp-shop-msg', r.ok ? T.done : errText(r), r.ok); load();
    } }, label);
    const pic = c.img ? el('img', { src: c.img, alt: '', loading: 'lazy', width: 752, height: 423 }) : el('div', { class: 'rp-nopic', 'aria-hidden': 'true' }, c.label.slice(0, 1));
    if (mine) return el('div', { class: 'rp-car' }, pic, el('b', {}, c.label), el('span', { class: 'rp-pill ok' }, T.yours));
    return el('div', { class: 'rp-car' }, pic, el('b', {}, c.label),
      c.rented ? el('span', { class: 'rp-pill ok' },
        T.rented.replace('{d}', new Date(c.rented + 'Z').toLocaleString([], { dateStyle: 'short', timeStyle: 'short' }))) : '',
      el('span', { class: 'rp-num' }, fmt(c.price) + ' ' + T.cur),
      el('div', { class: 'rp-acts' }, act('buy', T.buy, 'btn-secondary'),
        c.credit && !d.loan ? el('button', { type: 'button', class: 'btn btn-ghost',
          title: T.credit_terms.replace('{d}', fmt(c.credit.down) + ' ' + T.cur).replace('{t}', fmt(c.credit.total) + ' ' + T.cur).replace('{n}', c.credit.days),
          onclick: async (ev) => {
            if (!confirm(ev.target.title)) return;
            ev.target.disabled = true;
            const r = await post('/rp/api/cars/' + c.id + '/credit');
            say('rp-shop-msg', r.ok ? T.done : errText(r), r.ok); load();
          } }, T.credit.replace('{p}', fmt(c.credit.down) + ' ' + T.cur)) : '',
        c.rent ? act('rent', (c.rented ? T.rent_more : T.rent).replace('{h}', d.rental_hours).replace('{p}', fmt(c.rent) + ' ' + T.cur), 'btn-ghost') : ''));
  }
  function renderShop() {
    const d = shopData, owned = new Set(d.cars.map((c) => c.id)), q = $('rp-shop-q').value.trim().toLowerCase(), can = $('rp-shop-can').checked;
    // « dans mon budget » : achat comptant possible avec le solde
    const list = d.shop.filter((c) => !owned.has(c.id) && !c.rented && (!q || c.label.toLowerCase().includes(q)) && (!can || c.price <= d.balance));
    const shown = shopOpen || q ? list : list.slice(0, SHOP_N);
    $('rp-shop').replaceChildren(...(shown.length ? shown.map((c) => carCard(d, c, false)) : [el('p', { class: 'rp-empty' }, q || can ? T.cars_none : T.none)]));
    const more = $('rp-shop-more');
    more.hidden = !!q || list.length <= SHOP_N;
    more.textContent = shopOpen ? T.less : T.cars_more.replace('{n}', list.length);
  }
  function renderCars(d) {
    shopData = d;
    const owned = new Set(d.cars.map((c) => c.id));
    const mine = d.cars.map((c) => carCard(d, c, true)).concat(d.shop.filter((c) => c.rented && !owned.has(c.id)).map((c) => carCard(d, c, false)));
    $('rp-mine').replaceChildren(...(mine.length ? mine : [el('p', { class: 'rp-empty' }, T.none)]));
    renderShop();
  }
  $('rp-shop-q')?.addEventListener('input', () => shopData && renderShop());
  $('rp-shop-can')?.addEventListener('change', () => shopData && renderShop());
  $('rp-shop-more')?.addEventListener('click', () => { shopOpen = !shopOpen; renderShop(); });

  function render(d) {
    $('rp-consent').hidden = d.consented;
    $('rp-main').hidden = !d.consented;
    if (!d.consented) return;
    $('rp-balance').textContent = fmt(d.balance);
    $('rp-points').textContent = d.points;
    const unpaid = d.fines.filter((f) => f.state === 'unpaid');
    $('rp-fines-n').textContent = unpaid.length;
    $('rp-fines-n').parentElement.classList.toggle('rp-neg', unpaid.length > 0);
    $('rp-fines-total').textContent = '· ' + fmt(unpaid.reduce((a, f) => a + f.amount, 0)) + ' ' + T.cur;
    $('rp-available').checked = d.available;
    renderPassport(d.stamps); renderToll(d.toll); renderInsurance(d.insurance); renderPolice(d.police); renderLoan(d.loan, d.credit_share); renderSeason(d.season);

    const tx = $('rp-tx'); tx.replaceChildren();
    d.transactions.slice(0, 12).forEach((t) => tx.append(row(
      el('span', {}, (T.kinds[t.kind] || t.kind) + (t.note ? ' · ' + t.note : '')),
      el('span', { class: 'rp-num ' + (t.amount >= 0 ? 'rp-pos' : 'rp-neg') }, (t.amount >= 0 ? '+' : '−') + fmt(Math.abs(t.amount))))));
    if (!d.transactions.length) tx.append(el('p', { class: 'rp-empty' }, T.none));

    const fl = $('rp-fines'); fl.replaceChildren();
    d.fines.slice(0, 12).forEach((f) => {
      const label = el('span', {}, (T.reasons[f.reason] || f.reason) + (f.detail ? ' · ' + f.detail : ''),
        f.points ? el('span', { class: 'rp-pill bad', style: 'margin-left:6px' }, '−' + f.points + ' ' + T.points) : '');
      let right;
      if (f.state === 'unpaid') {
        right = el('span', { class: 'flex gap-2 items-center' }, el('span', { class: 'rp-num' }, fmt(f.amount) + ' ' + T.cur),
          el('button', { type: 'button', class: 'btn btn-danger', onclick: async () => {
            const r = await post('/rp/api/fines/' + f.id + '/pay');
            say('rp-fines-msg', r.ok ? T.done : errText(r), r.ok); load();
          } }, T.pay));
      } else {
        right = el('span', { class: 'rp-pill ' + (f.state === 'paid' ? 'ok' : '') }, f.state === 'paid' ? T.paid : T.cancelled);
      }
      fl.append(row(label, right));
    });
    if (!d.fines.length) fl.append(el('p', { class: 'rp-empty' }, T.none));

    renderCars(d);
    devices(d);
  }

  // témoin de ZCoach : vert dès qu'un appareil relié a parlé au panneau il y a moins de 45 s ; revu toutes les 10 s
  function devices(d) {
    const on = d.devices.some((v) => v.online), z = $('rp-zc');
    if (z) { z.textContent = on ? T.zc_on : d.devices.length ? T.zc_off : T.zc_none; z.className = 'rp-zc' + (on ? ' on' : ''); }
    const dv = $('rp-devices'); dv.replaceChildren();
    d.devices.forEach((v) => dv.append(row(el('span', {}, v.label + ' · ' + (v.last_seen ? T.seen + ' ' + new Date(v.last_seen + 'Z').toLocaleString() : T.never)),
      el('button', { type: 'button', class: 'btn btn-ghost', onclick: async () => { await post('/rp/api/devices/' + v.id + '/revoke'); load(); } }, T.remove))));
  }

  setInterval(async () => {
    if (document.hidden || !$('rp-zc')) return;
    try { const d = await (await fetch('/rp/api/me', { headers: { Accept: 'application/json' } })).json(); if (d.consented) devices(d); } catch (e) { /* prochain essai */ }
  }, 10000);

  async function load() {
    try {
      const r = await fetch('/rp/api/me', { headers: { Accept: 'application/json' } });
      render(await r.json());
    } catch (e) { /* page laissée telle quelle : le prochain clic réessaie */ }
  }

  $('rp-consent-btn')?.addEventListener('click', async () => {
    if (!$('rp-accept').checked) return say('rp-consent-msg', T.accept_first, false);
    const r = await post('/rp/api/consent', { accept: true, lang: $('rp-lang').value });
    if (r.ok) load(); else say('rp-consent-msg', errText(r), false);
  });
  $('rp-available')?.addEventListener('change', (e) => post('/rp/api/available', { on: e.target.checked }));
  $('rp-code-btn')?.addEventListener('click', async () => {
    const r = await post('/rp/api/link-code');
    if (r.ok) { $('rp-code').textContent = r.code; $('rp-code').hidden = false; }
  });
  $('rp-discord-btn')?.addEventListener('click', async () => {
    const r = await post('/rp/api/discord-code');
    if (r.ok) { $('rp-discord-code').textContent = '/rp lier ' + r.code; $('rp-discord-code').hidden = false; }
  });
  $('rp-transfer')?.addEventListener('submit', async (e) => {
    e.preventDefault();
    const r = await post('/rp/api/transfer', { to_name: $('rp-to').value, amount: parseInt($('rp-amount').value, 10) });
    say('rp-transfer-msg', r.ok ? T.done : errText(r), r.ok);
    if (r.ok) { e.target.reset(); load(); }
  });
  $('rp-del-btn')?.addEventListener('click', async () => {
    const r = await post('/rp/api/delete', { confirm: $('rp-del').value.trim() });
    if (r.ok) location.reload(); else say('rp-transfer-msg', errText(r), false);
  });
  load();
})();
