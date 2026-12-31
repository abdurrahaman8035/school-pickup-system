/**
 * SafePik Progressive Web App Service Worker (sw.js)
 * Provides offline app-shell caching, runtime page & QR pass caching,
 * static/CDN asset caching, and offline fallback support.
 */

const CACHE_VERSION = "safepik-pwa-v1";
const STATIC_CACHE = `${CACHE_VERSION}-static`;
const PAGES_CACHE = `${CACHE_VERSION}-pages`;
const API_CACHE = `${CACHE_VERSION}-api`;

const PRECACHE_URLS = [
  "/offline",
  "/manifest.json",
  "/static/manifest.json",
  "/static/js/pwa-offline.js",
  "/static/icons/icon.svg",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
  "/static/icons/icon-maskable-512.png",
  "/static/icons/apple-touch-icon.png"
];

const CDN_HOSTS = new Set([
  "cdn.jsdelivr.net",
  "fonts.googleapis.com",
  "fonts.gstatic.com",
  "unpkg.com"
]);

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(STATIC_CACHE)
      .then((cache) => {
        return Promise.allSettled(
          PRECACHE_URLS.map((url) =>
            cache.add(new Request(url, { cache: "reload" })).catch(() => null)
          )
        );
      })
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  const allowedCaches = new Set([STATIC_CACHE, PAGES_CACHE, API_CACHE]);
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys.map((key) => {
            if (!allowedCaches.has(key)) {
              return caches.delete(key);
            }
            return null;
          })
        )
      )
      .then(() => self.clients.claim())
  );
});

/**
 * Helper: Stale-While-Revalidate for static assets and CDN libraries.
 */
async function staleWhileRevalidate(request, cacheName) {
  const cache = await caches.open(cacheName);
  const cachedResponse = await cache.match(request);
  const networkFetch = fetch(request)
    .then((response) => {
      if (response && (response.status === 200 || response.type === "opaque")) {
        cache.put(request, response.clone()).catch(() => null);
      }
      return response;
    })
    .catch(() => null);

  return cachedResponse || (await networkFetch) || new Response("", { status: 504 });
}

/**
 * Helper: Network-First for HTML navigation with runtime page cache and /offline fallback.
 */
async function networkFirstNavigation(request) {
  const pagesCache = await caches.open(PAGES_CACHE);
  try {
    const response = await fetch(request);
    if (response && response.status === 200) {
      const contentType = response.headers.get("content-type") || "";
      if (contentType.includes("text/html")) {
        pagesCache.put(request, response.clone()).catch(() => null);
      }
    }
    return response;
  } catch (err) {
    // 1. Try exact URL in runtime pages cache (e.g. /parent/dashboard or /parent/qr/generate?...)
    const cachedPage = await pagesCache.match(request);
    if (cachedPage) {
      return cachedPage;
    }

    // 2. Try ignoring query string for main dashboard routes
    const cachedIgnoreSearch = await pagesCache.match(request, { ignoreSearch: true });
    if (cachedIgnoreSearch) {
      return cachedIgnoreSearch;
    }

    // 3. Fall back to pre-cached /offline page
    const staticCache = await caches.open(STATIC_CACHE);
    const offlineFallback =
      (await staticCache.match("/offline")) || (await pagesCache.match("/offline"));
    if (offlineFallback) {
      return offlineFallback;
    }

    return new Response(
      "<!DOCTYPE html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>SafePik Offline</title></head><body style='font-family:sans-serif;text-align:center;padding:3rem;background:#0f172a;color:#fff;'><h2>You are currently offline</h2><p>Please check your network connection or return to a cached page.</p><button onclick='location.reload()' style='padding:0.6rem 1.2rem;border-radius:8px;background:#4f46e5;color:#fff;border:none;cursor:pointer;'>Retry Connection</button></body></html>",
      {
        status: 200,
        headers: { "Content-Type": "text/html; charset=utf-8" }
      }
    );
  }
}

/**
 * Helper: Network-First for JSON GET endpoints with cached fallback.
 */
async function networkFirstJson(request) {
  const apiCache = await caches.open(API_CACHE);
  try {
    const response = await fetch(request);
    if (response && response.status === 200) {
      apiCache.put(request, response.clone()).catch(() => null);
    }
    return response;
  } catch (err) {
    const cached = await apiCache.match(request);
    if (cached) {
      return cached;
    }
    return new Response(
      JSON.stringify({
        offline: true,
        status: "offline",
        detail: "Network unavailable. Showing offline state."
      }),
      {
        status: 503,
        headers: { "Content-Type": "application/json" }
      }
    );
  }
}

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET") {
    return;
  }

  const url = new URL(request.url);

  // 1. Static files (/static/..., /manifest.json, or trusted CDN styles/scripts/fonts/icons)
  if (
    url.pathname.startsWith("/static/") ||
    url.pathname === "/manifest.json" ||
    CDN_HOSTS.has(url.hostname)
  ) {
    event.respondWith(staleWhileRevalidate(request, STATIC_CACHE));
    return;
  }

  // 2. HTML Document Navigations
  const acceptHeader = request.headers.get("accept") || "";
  if (request.mode === "navigate" || acceptHeader.includes("text/html")) {
    event.respondWith(networkFirstNavigation(request));
    return;
  }

  // 3. JSON API GET requests
  if (acceptHeader.includes("application/json") || url.pathname.startsWith("/api/")) {
    event.respondWith(networkFirstJson(request));
  }
});

self.addEventListener("message", (event) => {
  if (!event.data) return;

  if (event.data.type === "SKIP_WAITING") {
    self.skipWaiting();
  } else if (event.data.type === "CLEAR_CACHES") {
    event.waitUntil(
      caches.keys().then((keys) =>
        Promise.all(
          keys.map((k) => (k !== STATIC_CACHE ? caches.delete(k) : null))
        )
      )
    );
  } else if (event.data.type === "CACHE_URLS" && Array.isArray(event.data.urls)) {
    event.waitUntil(
      caches.open(PAGES_CACHE).then((cache) =>
        Promise.allSettled(
          event.data.urls.map((u) => fetch(u).then((res) => (res.ok ? cache.put(u, res) : null)))
        )
      )
    );
  }
});

self.addEventListener("sync", (event) => {
  if (event.tag === "safepik-offline-queue") {
    event.waitUntil(
      self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clients) => {
        clients.forEach((client) => {
          client.postMessage({ type: "SYNC_OFFLINE_QUEUE" });
        });
      })
    );
  }
});
