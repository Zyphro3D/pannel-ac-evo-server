// Vue d'ensemble des serveurs : rafraîchissement toutes les 10 s et actions par serveur.
const _ovBox = document.getElementById('overview');
const _ovBusy = new Map();   // id du serveur → libellé de l'action en cours (réappliqué après chaque rafraîchissement)
let _ovSeq = 0;

function _ovApplyBusy() {
  _ovBusy.forEach((b, id) => {
    _ovBox.querySelectorAll(`button[data-id="${id}"]`).forEach((el) => {
      el.disabled = true;
      if (el.dataset.action === b.action) el.textContent = b.label;
    });
  });
}

// Ne remplace que les blocs qui ont changé : les photos ne clignotent pas, la sélection de texte reste.
const _ovSource = new Map();
function _ovSwap(html) {
  const next = document.createElement('template');
  next.innerHTML = html;
  const ids = (root) => [...root.querySelectorAll('.ov-top, .ov-card')].map((b) => b.id);
  if (ids(next.content).join() !== ids(_ovBox).join()) { _ovSource.clear(); _ovBox.innerHTML = html; return; }
  next.content.querySelectorAll('.ov-top, .ov-card').forEach((b) => {
    const src = b.outerHTML.replace(/name="csrf_token" value="[^"]*"/g, '');   // le jeton change à chaque réponse
    if (_ovSource.get(b.id) === src) return;
    _ovSource.set(b.id, src);
    document.getElementById(b.id).replaceWith(b);
  });
}

async function refreshOverview() {
  const seq = ++_ovSeq;
  const stale = document.getElementById('ov-stale');
  try {
    const r = await fetch(_ovBox.dataset.url, { cache: 'no-store' });
    if (r.redirected) { window.location.reload(); return; }   // session expirée : page de connexion
    if (!r.ok) throw new Error(r.status);
    const html = await r.text();
    if (seq !== _ovSeq) return;                               // une réponse plus récente est attendue
    const focus = _ovBox.contains(document.activeElement) ? document.activeElement.id : '';
    const details = new Map([..._ovBox.querySelectorAll('details')].map((d) => [d.id, d.open]));
    _ovSwap(html);
    details.forEach((open, id) => { const d = document.getElementById(id); if (d) d.open = open; });
    _ovApplyBusy();
    if (focus) document.getElementById(focus)?.focus({ preventScroll: true });
    stale.hidden = true;
  } catch (_) {
    if (seq === _ovSeq) stale.hidden = false;
  }
}

async function overviewAction(el) {
  const { id, action, name, players, active } = el.dataset;
  if (_ovBusy.has(id)) return;
  if (action !== 'start') {
    let msg = name + '\n' + (action === 'stop' ? I18N.confirmStop : I18N.confirmRestart);
    if (players !== '0') msg += '\n' + _ovBox.dataset.confirmPlayers + ' ' + players;
    if (!await showConfirm(msg)) return;
  }
  const busy = { start: I18N.serverStarting, stop: I18N.serverStopping, restart: I18N.serverRestarting };
  const done = { start: I18N.serverStarted, stop: I18N.serverStopped, restart: I18N.serverRestarted };
  _ovBusy.set(id, { action, label: busy[action] });
  _ovApplyBusy();
  try {
    const r = await fetch(`/api/servers/${id}/${action}`, { method: 'POST', headers: _csrfHeaders(), body: JSON.stringify({ use_active: !!active }) });
    const d = await r.json();
    showToast(name + ' : ' + (d.ok ? done[action] : (d.detail || d.error || I18N.error)), d.ok ? 'success' : 'error');
  } catch (_) {
    showToast(name + ' : ' + I18N.networkError, 'error');
  }
  _ovBusy.delete(id);
  _ovSource.delete('ov-card-' + id);
  refreshOverview();
}

setInterval(() => { if (!document.hidden) refreshOverview(); }, 10000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshOverview(); });
