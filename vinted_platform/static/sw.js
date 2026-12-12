// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Atlas contributors
/* Atlas service worker: app shell cache so the app opens offline; API and MCP always live. */
const VERSION = 'atlas-v9';
const SHELL_CACHE = `${VERSION}-shell`;
const RUNTIME_CACHE = `${VERSION}-runtime`;

const SHELL_ASSETS = [
  '/',
  '/static/styles.css',
  '/static/agent_ui.css',
  '/static/app.js',
  '/static/agent_ui.js',
  '/static/logs.js',
  '/manifest.webmanifest',
  '/favicon.ico',
  '/static/sites/facebook.png',
  '/static/sites/offerup.png',
  '/static/sites/craigslist.png',
  '/static/sites/mercari.png',
  '/static/sites/vinted.png',
  '/static/sites/wallapop.png',
  '/static/sites/kijiji.png',
  '/static/sites/marktplaats.png',
  '/static/icons/icon-192.png',
  '/static/icons/apple-touch-icon.png',
];

const NETWORK_ONLY_PREFIXES = ['/api/', '/mcp', '/auth/', '/healthz'];

self.addEventListener('install', (event) => {
  event.waitUntil(
    (async () => {
      const cache = await caches.open(SHELL_CACHE);
      await Promise.all(
        SHELL_ASSETS.map(async (url) => {
          try {
            const res = await fetch(new Request(url, { cache: 'reload' }));
            if (res && res.ok) await cache.put(url, res.clone());
          } catch (err) {
            /* missing asset must not block install */
          }
        })
      );
      await self.skipWaiting();
    })()
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const keys = await caches.keys();
      await Promise.all(
        keys
          .filter((key) => key !== SHELL_CACHE && key !== RUNTIME_CACHE)
          .map((key) => caches.delete(key))
      );
      await self.clients.claim();
    })()
  );
});

function isNetworkOnly(url) {
  if (url.origin !== self.location.origin) return true;
  const path = url.pathname;
  return NETWORK_ONLY_PREFIXES.some((prefix) => path === prefix || path.startsWith(prefix));
}

async function networkFirst(request, fallbackKey) {
  const cache = await caches.open(RUNTIME_CACHE);
  try {
    const res = await fetch(request);
    if (res && res.ok) cache.put(request, res.clone());
    return res;
  } catch (err) {
    const cached = await cache.match(request);
    if (cached) return cached;
    if (fallbackKey) {
      const shell = await caches.open(SHELL_CACHE);
      const shellHit = await shell.match(fallbackKey);
      if (shellHit) return shellHit;
    }
    throw err;
  }
}

/* Serve the cached copy at once, refresh it in the background so updates land on the next load. */
async function staleWhileRevalidate(request) {
  const cache = await caches.open(RUNTIME_CACHE);
  const cached = await caches.match(request);
  const network = fetch(request)
    .then((res) => {
      if (res && res.ok) cache.put(request, res.clone());
      return res;
    })
    .catch(() => cached);
  return cached || network;
}

self.addEventListener('fetch', (event) => {
  const { request } = event;
  if (request.method !== 'GET') return;

  const url = new URL(request.url);

  // Live data, MCP streamable HTTP and cross-origin requests bypass the cache.
  if (isNetworkOnly(url)) return;

  if (request.mode === 'navigate') {
    event.respondWith(networkFirst(request, '/'));
    return;
  }

  if (url.pathname.startsWith('/static/') || url.pathname === '/manifest.webmanifest' || url.pathname === '/favicon.ico') {
    event.respondWith(staleWhileRevalidate(request));
  }
});

self.addEventListener('message', (event) => {
  const data = event.data || {};
  if (data.type === 'SKIP_WAITING') self.skipWaiting();
  if (data.type === 'PING' && event.source) {
    event.source.postMessage({ type: 'PONG', version: VERSION });
  }
});
