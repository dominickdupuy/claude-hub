/* The Phone page: notifications, the Home Screen widget, other PCs. Uses what app.js shares as
 * window.Hub. All text from the API is escaped. */
'use strict';
(() => {
  const H = window.Hub;
  const { $, esc, api, toast } = H;
  const P = { state: null, err: null, sub: undefined, reg: null, script: '', busy: false };
  const FLAG = 'hub-push';
  const standalone = () => matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
  const ios = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const canPush = () => 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
  const remember = (v) => { try { if (v) localStorage.setItem(FLAG, '1'); else localStorage.removeItem(FLAG); } catch { /* private mode */ } };
  const remembered = () => { try { return localStorage.getItem(FLAG) === '1'; } catch { return false; } };
  const keyBytes = (s) => Uint8Array.from(atob(s.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0));
  const device = () => (ios ? (/iPad/.test(navigator.userAgent) || navigator.platform === 'MacIntel' ? 'iPad' : 'iPhone') : /Android/.test(navigator.userAgent) ? 'Android' : 'This browser');

  async function current() {
    if (!canPush()) return null;
    P.reg = await navigator.serviceWorker.getRegistration() || null;
    return P.reg ? P.reg.pushManager.getSubscription() : null;
  }
  const tell = (sub) => api('/api/push/subscribe', { json: { subscription: sub.toJSON(), origin: location.origin, label: device() } });

  // On every start: tell the hub about this phone again, and notice when iOS dropped the subscription.
  async function sync() {
    if (!remembered()) return;
    try {
      const sub = await current();
      if (sub) await tell(sub);
      else { remember(false); toast('Notifications stopped on this phone. Tap to turn them on again.', 'alert-t', () => { location.hash = '#/phone'; }); }
    } catch { /* next start */ }
  }

  async function load() {
    try {
      [P.state, P.sub] = await Promise.all([api('/api/phone'), current().catch(() => null)]);
      P.err = null;
    } catch (e) {
      if (e.status === 401) return;
      P.err = e.message;
    }
    if (H.view() === 'phone') render();
  }

  const row = (key, label, note) => `<label class="set"><span><b>${esc(label)}</b>${note ? `<small>${esc(note)}</small>` : ''}</span>
    <input type="checkbox" role="switch" data-set="${key}"${P.state.settings[key] ? ' checked' : ''}></label>`;

  function pushHtml() {
    const s = P.state.settings;
    let top;
    if (P.sub) {
      top = `<p class="set-n">Notifications are on for this ${esc(device() === 'This browser' ? 'browser' : device())}.</p>
        <div class="set-b"><button type="button" class="btn small" data-act="push-test">Send a test</button>
        <button type="button" class="btn small" data-act="push-off">Turn off</button></div>`;
    } else if (ios && !standalone()) {
      top = '<p class="set-n">First put the hub on your Home Screen: tap Share, then Add to Home Screen. Open it from there and come back to this page.</p>';
    } else if (!canPush()) {
      top = '<p class="set-n">This browser can\'t show notifications from the hub.</p>';
    } else if (Notification.permission === 'denied') {
      top = '<p class="set-n">Notifications are switched off for this app. On an iPhone, turn them on in Settings, Notifications, Claude Hub.</p>';
    } else {
      top = '<div class="set-b"><button type="button" class="btn primary" data-act="push-on">Turn on notifications</button></div>';
    }
    const others = P.state.devices.length ? `<div class="set-d">${P.state.devices.map((d) => `<div><span>${esc(d.label)}</span><small>${esc(d.last_error || (d.last_ok ? 'last sent ' + H.ago(d.last_ok) : 'nothing sent yet'))}</small>
      <button type="button" class="btn small" data-act="push-remove" data-id="${esc(d.id)}">Remove</button></div>`).join('')}</div>` : '';
    return `<section class="set-s"><h2>Notifications</h2>${top}${others}
      ${row('needs_you', 'Needs you', 'A permission prompt or a question, when it waits for 45 seconds')}
      ${row('failed', 'Failed', 'A turn or a job that failed, or an account at its usage limit')}
      ${row('finished', 'Finished', 'Jobs, and turns of 5 minutes or more')}
      ${row('quiet', 'Quiet hours', 'One summary when they end')}
      ${s.quiet ? `<div class="set set-t"><span>From</span><input type="time" data-time="quiet_from" value="${esc(s.quiet_from)}"><span>to</span><input type="time" data-time="quiet_to" value="${esc(s.quiet_to)}"></div>` : ''}
      ${row('names', 'Show session titles', 'Off: only counts, since the Lock Screen shows them to anyone')}
      <p class="set-n">Several things at once arrive as one notification, at most 8 an hour.</p></section>`;
  }
  function widgetHtml() {
    const script = P.script ? `<textarea class="mono set-c" id="w-script" readonly rows="5" aria-label="Widget script">${esc(P.script)}</textarea>
      <div class="set-b"><button type="button" class="btn primary" data-act="w-copy">Copy the script</button></div>
      <ol class="set-n"><li>Open Scriptable, tap +, paste, and tap the play button once within 10 minutes.</li>
      <li>Name the script Claude Hub.</li>
      <li>On the Home Screen: hold, Edit, Add Widget, Scriptable. Then hold the new widget, Edit Widget, and choose Claude Hub.</li></ol>` : '';
    return `<section class="set-s"><h2>Widget</h2>
      <p class="set-n">${P.state.widget_connected ? 'A widget is connected. A new script replaces it.' : 'It needs the free app <a href="https://apps.apple.com/app/id1405459188" target="_blank" rel="noopener">Scriptable</a>.'}</p>
      ${script || `<div class="set-b"><button type="button" class="btn${P.state.widget_connected ? ' small' : ' primary'}" data-act="w-make">Make the widget script</button>
        ${P.state.widget_connected ? '<button type="button" class="btn small" data-act="w-forget">Disconnect</button>' : ''}</div>`}
      ${row('widget_names', 'Show session titles', 'On the Home Screen only, never on the Lock Screen')}</section>`;
  }
  function pcsHtml() {
    const pcs = P.state.pcs;
    return `<section class="set-s"><h2>Other PCs</h2><p class="set-n">${pcs.length ? `Sessions on ${esc(pcs.join(', '))} show up here too, to look at only.`
      : 'Sessions on another PC of yours can show up here too. On this hub\'s PC, run <code>python -m hub remote add laptop</code>.'}</p></section>`;
  }
  function render() {
    const v = $('#view');
    if (P.err) v.innerHTML = H.errBox(P.err);
    else if (!P.state) v.innerHTML = '<div class="skeleton"></div>'.repeat(3);
    else v.innerHTML = pushHtml() + widgetHtml() + pcsHtml();
  }
  H.views.phone = () => {
    H.setTop({ title: 'Phone', back: true });
    P.script = '';
    render();
    load();
  };

  async function guard(fn) {
    if (P.busy) return;
    P.busy = true;
    try { await fn(); } catch (e) { if (e.status !== 401) toast(e.name === 'NotAllowedError' ? 'Notifications were not allowed' : e.message, 'error'); } finally { P.busy = false; }
  }
  Object.assign(H.actions, {
    phone: () => { location.hash = '#/phone'; },
    // subscribe() has to be the first thing the tap does: iOS asks its question only then
    'push-on': () => guard(async () => {
      const reg = P.reg || await navigator.serviceWorker.ready;
      const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(P.state.public_key) });
      await tell(sub);
      remember(true);
      toast('Notifications are on');
      await load();
    }),
    'push-off': () => guard(async () => {
      const sub = await current();
      remember(false);
      if (sub) { await api('/api/push/unsubscribe', { json: { endpoint: sub.endpoint } }); await sub.unsubscribe(); }
      await load();
    }),
    'push-test': () => guard(async () => { await api('/api/push/test', { json: {} }); toast('Sent. It should arrive in a few seconds.'); }),
    'push-remove': (el) => guard(async () => { await api('/api/push/unsubscribe', { json: { id: el.dataset.id } }); await load(); }),
    'w-make': () => guard(async () => { P.script = (await api('/api/widget/script', { json: {} })).script; render(); }),
    'w-copy': () => {
      const t = $('#w-script');
      navigator.clipboard.writeText(P.script).then(() => toast('Copied. Paste it into Scriptable.'), () => { t.focus(); t.select(); toast('Hold the text and copy it'); });
    },
    'w-forget': () => guard(async () => { await api('/api/widget/forget', { json: {} }); await load(); }),
  });
  document.addEventListener('change', (e) => {
    const t = e.target;
    const patch = t.dataset.set ? { [t.dataset.set]: t.checked } : t.dataset.time && t.value ? { [t.dataset.time]: t.value } : null;
    if (!patch) return;
    guard(async () => { P.state.settings = (await api('/api/phone/settings', { json: patch })).settings; render(); });
  });
  if ('serviceWorker' in navigator) navigator.serviceWorker.addEventListener('message', (e) => {
    if (e.data && typeof e.data.open === 'string' && e.data.open.startsWith('#/')) location.hash = e.data.open;
  });
  H.onStart = sync;
})();
