/** AirTrace service worker: cache public static assets, never live or private data. */
const CACHE_NAME = 'airtrace-static-v3.6.2';
const PRECACHE_ASSETS = [
    '/static/style.css',
    '/static/js/airtrace_v3.js?v=3.6.2',
    '/static/favicon.svg',
    '/static/manifest.json'
];

self.addEventListener('install', (event) => {
    event.waitUntil(
        caches.open(CACHE_NAME).then((cache) => cache.addAll(PRECACHE_ASSETS))
            .then(() => self.skipWaiting())
    );
});

self.addEventListener('activate', (event) => {
    event.waitUntil(
        caches.keys().then((keys) => Promise.all(keys
            .filter((key) => key !== CACHE_NAME && (
                key.startsWith('airtrace-static-') || key.startsWith('airtrace-v3.3-cache-')
            ))
            .map((key) => caches.delete(key))))
            .then(() => self.clients.claim())
    );
});

function offlinePage() {
    // Never replay cached health advice or return another city's cached HTML.
    return new Response(
        `<!DOCTYPE html><html lang="ru"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Оффлайн — AirTrace</title><style>body{background:#0b1220;color:#fff;font-family:sans-serif;text-align:center;padding:40px;}a{color:#2dd4bf}</style></head><body><h1>Свежие данные недоступны</h1><p>Нет связи с AirTrace. AQI, прогнозы и рекомендации сейчас не подтверждены. Проверьте подключение и повторите попытку.</p><a href="/">Открыть главную страницу</a></body></html>`,
        { status: 503, headers: { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' } }
    );
}

self.addEventListener('fetch', (event) => {
    const request = event.request;
    if (request.method !== 'GET') return;

    const url = new URL(request.url);
    if (url.origin !== self.location.origin) return;

    // API calls, alerts data, exports, and private requests remain network-only.
    if (/^\/(?:api|v[123])(?:\/|$)/.test(url.pathname)) return;

    if (request.mode === 'navigate') {
        event.respondWith(fetch(request, { cache: 'no-store' }).catch(offlinePage));
        return;
    }

    // Restrict CacheStorage to known public assets. Never store arbitrary GETs,
    // authenticated content, request query parameters, or third-party resources.
    if (!PRECACHE_ASSETS.includes(url.pathname + url.search)) return;
    event.respondWith(caches.open(CACHE_NAME).then(async (cache) => {
        const cached = await cache.match(request);
        if (cached) return cached;
        return fetch(request);
    }));
});
