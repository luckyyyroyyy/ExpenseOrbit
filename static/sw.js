const CACHE_NAME = 'expenseorbit-v2';
const ASSETS_TO_CACHE = [
  '/',
  '/dashboard',
  '/add',
  '/static/style.css',
  '/static/offline.js',
  '/static/manifest.json',
  '/static/logo.png',
  '/static/icon-192.png',
  '/static/icon-512.png',
  'https://fonts.googleapis.com/css2?family=Outfit:wght@300;400;500;600;700&display=swap',
  'https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.5.1/css/all.min.css',
  'https://cdn.jsdelivr.net/npm/chart.js'
];

self.addEventListener('install', (event) => {
  self.skipWaiting();
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => {
        // Use catch so it doesn't fail if 3rd party assets block
        return cache.addAll(ASSETS_TO_CACHE).catch(err => console.log('Cache addAll error', err));
      })
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(self.clients.claim());
  const cacheWhitelist = [CACHE_NAME];
  event.waitUntil(
    caches.keys().then((cacheNames) => {
      return Promise.all(
        cacheNames.map((cacheName) => {
          if (cacheWhitelist.indexOf(cacheName) === -1) {
            return caches.delete(cacheName);
          }
        })
      );
    })
  );
});

self.addEventListener('fetch', (event) => {
  // Only handle GET requests
  if (event.request.method !== 'GET') return;

  // Network First for HTML and Navigation
  if (event.request.mode === 'navigate' || event.request.headers.get('accept').includes('text/html')) {
      event.respondWith(
          fetch(event.request).then(response => {
              // Cache the fresh response dynamically
              const clonedResponse = response.clone();
              caches.open(CACHE_NAME).then(cache => cache.put(event.request, clonedResponse));
              return response;
          }).catch(() => {
              return caches.match(event.request).then((cacheResponse) => {
                  return cacheResponse || new Response(`
                      <div style="font-family: sans-serif; padding: 20px; text-align: center; color: white; background: #0f172a; height: 100vh; display: flex; flex-direction: column; justify-content: center; align-items: center;">
                          <h2>You are offline</h2>
                          <p>You can still add expenses which will be saved offline.</p>
                          <a href="/add" style="color: #6366f1; margin-top: 20px;">Go to Add Expense</a>
                      </div>
                  `, {
                      headers: { 'Content-Type': 'text/html' }
                  });
              });
          })
      );
      return;
  }

  // Cache First for other assets (CSS, JS, Images)
  event.respondWith(
    caches.match(event.request)
      .then((response) => {
        return response || fetch(event.request);
      })
  );
});
