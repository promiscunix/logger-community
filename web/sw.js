const cacheName = 'logger-shell-v10';
const assets = ['/', '/app.js', '/style.css', '/manifest.webmanifest', '/icon-192.png', '/icon-512.png',
  '/assets/glass-emblem.png', '/assets/flat-emblem.svg',
  '/assets/fonts/Fredoka-Variable.ttf', '/assets/fonts/SpaceGrotesk-Variable.ttf', '/assets/fonts/JetBrainsMono-Variable.ttf',
  '/assets/fonts/Fredoka-OFL.txt', '/assets/fonts/SpaceGrotesk-OFL.txt', '/assets/fonts/JetBrainsMono-OFL.txt'];
self.addEventListener('install', event => event.waitUntil(caches.open(cacheName).then(cache => cache.addAll(assets))));
self.addEventListener('activate', event => event.waitUntil(caches.keys().then(keys =>
  Promise.all(keys.filter(key => key.startsWith('logger-shell-') && key !== cacheName).map(key => caches.delete(key))))));
self.addEventListener('fetch', event => {
  const url = new URL(event.request.url);
  if (event.request.method === 'GET' && url.origin === self.location.origin && assets.includes(url.pathname))
    event.respondWith(caches.open(cacheName).then(async cache => (await cache.match(url.pathname)) || fetch(event.request)));
});
