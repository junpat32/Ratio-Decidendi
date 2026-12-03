// Ratio service worker: installable only.
// Authenticated pages are NEVER cached — everything goes to the network.
self.addEventListener('install', () => {
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener('fetch', (event) => {
  // network-only: no respondWith, the browser handles the request normally
});
