// Momamouse Service Worker
const CACHE_NAME = 'momamouse-v1';
const urlsToCache = [
  '/',
  '/static/css/dist/output.css',
  '/static/css/dist/datatables.css',
  '/static/icons/favicon.svg',
  '/static/js/notifications.js',
  '/static/js/tables.js',
  '/static/js/tutorial-banner.js',
  '/static/js/theme-toggle.js'
];

// Install event - cache resources
self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => {
        console.log('[Service Worker] Caching app shell');
        return cache.addAll(urlsToCache);
      })
      .then(() => self.skipWaiting())
  );
});

// Activate event - clean up old caches
self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((cacheNames) => {
      return Promise.all(
        cacheNames.map((cacheName) => {
          if (cacheName !== CACHE_NAME) {
            console.log('[Service Worker] Removing old cache:', cacheName);
            return caches.delete(cacheName);
          }
        })
      );
    }).then(() => self.clients.claim())
  );
});

// Fetch event - network first, then cache fallback
self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  
  // CRITICAL: Bypass service worker for these requests
  const shouldBypass = 
    event.request.method !== 'GET' ||                    // Never cache POST, PUT, DELETE, etc.
    url.pathname.startsWith('/api/') ||                  // Never cache API endpoints
    url.pathname.startsWith('/admin') ||                 // Never cache admin panel
    url.pathname.includes('/login') ||                   // Never cache login/auth
    url.pathname.includes('/logout') ||
    url.pathname.includes('/profile') ||                 // Never cache profile (shows a new API key once)
    url.pathname.includes('/change_password') ||
    url.pathname.includes('/update') ||                  // Never cache update endpoints
    url.pathname.includes('/settings') ||                // Never cache settings
    url.pathname.includes('/ping') ||                    // Never cache ping actions
    url.pathname.includes('/search_mam') ||              // Never cache search results
    url.pathname.includes('/mam_results') ||
    url.hostname !== self.location.hostname;             // Never cache external requests (MAM, CDNs)
  
  if (shouldBypass) {
    // Let these requests go directly to network without caching
    event.respondWith(fetch(event.request));
    return;
  }
  
  // For static GET requests (CSS, JS, images): network first, cache fallback
  event.respondWith(
    fetch(event.request)
      .then((response) => {
        // Only cache successful responses
        if (response && response.status === 200) {
          const responseToCache = response.clone();
          caches.open(CACHE_NAME).then((cache) => {
            cache.put(event.request, responseToCache);
          });
        }
        return response;
      })
      .catch(() => {
        // If network fails, try cache (offline support for static assets)
        return caches.match(event.request);
      })
  );
});