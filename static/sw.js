const CACHE_NAME = 'expenseorbit-v8';
const ASSETS_TO_CACHE = [
  '/static/style.css?v=4.2',
  '/static/offline.js',
  '/static/manifest.json',
  '/static/logo.png?v=4',
  '/static/favicon.png?v=4'
];

self.addEventListener('install', (event) => {
  self.skipWaiting();
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => {
        return cache.addAll(ASSETS_TO_CACHE).catch(err => console.log('Cache addAll error', err));
      })
  );
});

self.addEventListener('activate', (event) => {
  const cacheWhitelist = [CACHE_NAME];
  event.waitUntil(
    caches.keys()
      .then((cacheNames) =>
        Promise.all(
          cacheNames.map((cacheName) => {
            if (!cacheWhitelist.includes(cacheName)) {
              return caches.delete(cacheName);
            }
          })
        )
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  if (event.request.method !== 'GET') return;

  const acceptHeader = event.request.headers.get('accept') || '';

  // Network First for HTML navigation (do not persist authenticated HTML in Cache Storage)
  if (event.request.mode === 'navigate' || acceptHeader.includes('text/html')) {
    event.respondWith(
      fetch(event.request).catch(() => {
        return new Response(`
          <div style="font-family: sans-serif; padding: 20px; text-align: center; color: white; background: #0f172a; height: 100vh; display: flex; flex-direction: column; justify-content: center; align-items: center;">
            <h2>You are offline</h2>
            <p>Please reconnect to continue syncing your expenses.</p>
            <button onclick="window.location.reload()" style="margin-top: 16px; padding: 10px 20px; border-radius: 8px; border: none; background: #6366f1; color: white; cursor: pointer;">Retry</button>
          </div>
        `, {
          headers: { 'Content-Type': 'text/html' }
        });
      })
    );
    return;
  }

  // Cache First for same-origin static assets
  const requestUrl = new URL(event.request.url);
  if (requestUrl.origin === self.location.origin && requestUrl.pathname.startsWith('/static/')) {
    event.respondWith(
      caches.match(event.request).then((response) => {
        return response || fetch(event.request);
      })
    );
  }
});
