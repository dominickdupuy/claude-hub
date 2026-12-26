// Claude Hub service worker: keeps the app shell available offline (network first,
// cache as fallback). API calls are never cached.
const CACHE = 'hub-shell-v3';
const SHELL = ['/', '/static/app.css', '/static/app.js', '/static/phone.js', '/static/icon.svg', '/manifest.webmanifest', '/icon-180.png'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()));
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  const url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== self.location.origin || url.pathname.startsWith('/api/')) return;
  e.respondWith(
    fetch(req)
      .then((res) => {
        if (res.ok) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(req, copy));
        }
        return res;
      })
      .catch(() => caches.match(req).then((hit) => hit || caches.match('/'))));
});

// Notifications (hub/push.py). iOS 18.4 and later shows the declarative message by itself; other
// browsers hand it to this worker. The text was decrypted on this device.
self.addEventListener('push', (e) => {
  let n = {};
  try { n = e.data.json().notification || {}; } catch { /* still has to show something */ }
  const badge = Number(n.app_badge);
  e.waitUntil(Promise.all([
    self.registration.showNotification(String(n.title || 'Claude Hub'), {
      body: String(n.body || ''), icon: '/icon-192.png', data: { url: String(n.navigate || '/#/alerts') },
    }),
    Number.isFinite(badge) && self.navigator.setAppBadge
      ? (badge > 0 ? self.navigator.setAppBadge(badge) : self.navigator.clearAppBadge()).catch(() => {}) : null,
  ]));
});

self.addEventListener('notificationclick', (e) => {
  e.notification.close();
  let url = new URL('/#/alerts', self.location.origin);
  try {
    const u = new URL(e.notification.data.url);
    if (u.origin === self.location.origin) url = u;     // never anywhere else
  } catch { /* keep the alerts page */ }
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((all) => {
    if (!all.length) return self.clients.openWindow(url.href);
    all[0].postMessage({ open: url.hash || '#/alerts' });
    return all[0].focus();
  }));
});
