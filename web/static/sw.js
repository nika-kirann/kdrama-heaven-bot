/* Kdrama Heaven service worker: versioned static assets + offline fallback.
   Never caches /admin, /go/, /api/, or drama/page HTML (navigations are network-first). */
const CACHE = "kdh-static-v13";
const PRECACHE = [
  "/static/public.css?v=13",
  "/static/public.js?v=13",
  "/static/logo.webp?v=13",
  "/static/logo.png?v=13",
  "/static/favicon-32.png?v=13",
  "/static/icon-192.png?v=13",
  "/offline"
];

function bypass(url) {
  const p = url.pathname;
  return (
    p.startsWith("/admin") ||
    p.startsWith("/go/") ||
    p.startsWith("/api/") ||
    p === "/healthz"
  );
}

function isHTML(request) {
  if (request.mode === "navigate") return true;
  const accept = request.headers.get("accept") || "";
  return accept.includes("text/html");
}

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE).then((cache) => cache.addAll(PRECACHE)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    const keys = await caches.keys();
    await Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)));
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (bypass(url)) return;

  if (isHTML(req)) {
    event.respondWith((async () => {
      try {
        const fresh = await fetch(req);
        return fresh;
      } catch (err) {
        const cached = await caches.match("/offline");
        if (cached) return cached;
        return new Response("You are offline.", { status: 503, headers: { "Content-Type": "text/plain; charset=utf-8" } });
      }
    })());
    return;
  }

  // Versioned /static/*?v= files are immutable at the origin, so cache-first is safe.
  // Bumping ASSET_V (and this CACHE name) drops the old precache on activate.
  if (url.pathname.startsWith("/static/") || url.pathname === "/favicon.ico" ||
      url.pathname === "/manifest.webmanifest" || url.pathname.startsWith("/apple-touch-icon")) {
    event.respondWith((async () => {
      const cached = await caches.match(req);
      if (cached) return cached;
      const fresh = await fetch(req);
      if (fresh && fresh.ok) {
        const copy = fresh.clone();
        const cache = await caches.open(CACHE);
        cache.put(req, copy);
      }
      return fresh;
    })());
  }
});
