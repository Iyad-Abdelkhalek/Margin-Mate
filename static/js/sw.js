/* Margin Mate service worker — installable + offline app shell.
 * Strategy:
 *   - navigations  → network-first, fall back to the cached app shell offline
 *   - static assets→ stale-while-revalidate (instant load, refresh in background)
 *   - /api/ calls  → network-only (never serve stale financial data)
 */
const VERSION = "margin-mate-v40";
const SHELL = [
  "/",
  "/static/css/style.css",
  "/static/js/app.js",
  "/static/logo.png",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
  "/static/manifest.webmanifest",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(VERSION).then((cache) =>
      // best-effort: don't fail the whole install if one asset 404s
      Promise.allSettled(SHELL.map((u) => cache.add(u)))
    ).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== VERSION).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;                    // never cache mutations
  const url = new URL(req.url);

  // Dynamic data: always hit the network, never cache.
  if (url.origin === self.location.origin && url.pathname.startsWith("/api/")) {
    return;                                            // let the browser handle it
  }

  // App navigations: network-first, fall back to cached shell when offline.
  if (req.mode === "navigate") {
    event.respondWith(
      fetch(req).catch(() => caches.match("/").then((r) => r || caches.match(req)))
    );
    return;
  }

  // Same-origin static assets: stale-while-revalidate.
  if (url.origin === self.location.origin) {
    event.respondWith(
      caches.open(VERSION).then((cache) =>
        cache.match(req).then((cached) => {
          const network = fetch(req)
            .then((res) => {
              if (res && res.status === 200) cache.put(req, res.clone());
              return res;
            })
            .catch(() => cached);
          return cached || network;
        })
      )
    );
    return;
  }

  // Cross-origin (e.g. the Chart.js CDN): cache opportunistically after success.
  event.respondWith(
    caches.open(VERSION).then((cache) =>
      cache.match(req).then((cached) =>
        cached ||
        fetch(req).then((res) => {
          if (res && (res.status === 200 || res.type === "opaque")) cache.put(req, res.clone());
          return res;
        }).catch(() => cached)
      )
    )
  );
});
