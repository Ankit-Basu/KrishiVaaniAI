// KrishiVaani service worker: makes the app installable and lets the page open offline.
// Pages, JS and CSS: network first (fresh deploys win), cached copy when offline.
// Images and fonts: cache first, refreshed in the background.
// /api/* is never cached; answers always come from the server.
const CACHE = 'kv-v3';
const SHELL = [
  '/', '/css/style.css', '/main.js', '/manifest.webmanifest',
  '/images/hero.jpg', '/images/favicon.svg', '/images/icon-192.png',
];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  const url = new URL(req.url);
  if (req.method !== 'GET' || url.pathname.startsWith('/api/')) return;

  // Pages, scripts and styles: network first so a new deploy shows up at once; cache when offline
  const isCode = url.origin === location.origin && /\.(js|css|webmanifest)$/.test(url.pathname);
  if (req.mode === 'navigate' || isCode) {
    const key = req.mode === 'navigate' ? '/' : req;
    e.respondWith(
      fetch(req)
        .then((res) => {
          if (res.ok) { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(key, copy)); }
          return res;
        })
        .catch(() => caches.match(key)),
    );
    return;
  }

  // Same-origin assets and Google Fonts
  if (url.origin === location.origin || /fonts\.(googleapis|gstatic)\.com$/.test(url.hostname)) {
    e.respondWith(
      caches.match(req).then((hit) => {
        const fresh = fetch(req).then((res) => {
          if (res.ok || res.type === 'opaque') { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(req, copy)); }
          return res;
        }).catch(() => hit);
        return hit || fresh;
      }),
    );
  }
});
