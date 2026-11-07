"""Installable on a phone: a web app manifest and a small service worker.

The service worker caches only static files (they're content-hashed, so a
cached copy is never stale) and, when the network is gone, answers a page
load with a short offline page instead of the browser's error. Lists and
notes always come from the server: nothing personal is cached.
"""

from django.http import HttpResponse, JsonResponse
from django.templatetags.static import static
from django.views.decorators.cache import cache_control

THEME = "#F2EDE6"


@cache_control(max_age=3600)
def manifest(request):
    return JsonResponse(
        {
            "name": "vJournal",
            "short_name": "vJournal",
            "description": "Lists and notes for the household.",
            "id": "/",
            "start_url": "/",
            "scope": "/",
            "display": "standalone",
            "background_color": THEME,
            "theme_color": THEME,
            "icons": [
                {"src": static("web/icons/icon-192.png"), "sizes": "192x192", "type": "image/png"},
                {"src": static("web/icons/icon-512.png"), "sizes": "512x512", "type": "image/png"},
                {"src": static("web/icons/maskable-512.png"), "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
                {"src": static("web/icons/icon.svg"), "sizes": "any", "type": "image/svg+xml"},
            ],
            "shortcuts": [
                {"name": "Search", "url": "/search/"},
                {"name": "New list", "url": "/new"},
            ],
        },
        content_type="application/manifest+json",
    )


SERVICE_WORKER = """\
const CACHE = "vjournal-static-v1";
const OFFLINE = `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Offline · vJournal</title><body style="margin:0;min-height:100vh;display:grid;place-items:center;
font:600 17px/1.5 system-ui,sans-serif;background:#F2EDE6;color:#1D2630;text-align:center;padding:24px">
<div><p style="font-size:28px;font-weight:800;margin:0 0 8px">You're offline</p>
<p style="margin:0;color:#51606F">vJournal needs a connection. Your lists will be right here when you're back.</p>
<p><button onclick="location.reload()" style="font:inherit;border:0;border-radius:14px;padding:12px 20px;
background:#0F766E;color:#fff">Try again</button></p></div>`;

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) if (key !== CACHE) await caches.delete(key);
    await self.clients.claim();
  })());
});
self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== location.origin) return;
  if (url.pathname.startsWith("/static/")) {
    event.respondWith(caches.open(CACHE).then(async (cache) => {
      const hit = await cache.match(request);
      if (hit) return hit;
      const response = await fetch(request);
      if (response.ok) cache.put(request, response.clone());
      return response;
    }));
  } else if (request.mode === "navigate") {
    event.respondWith(fetch(request).catch(() =>
      new Response(OFFLINE, { headers: { "Content-Type": "text/html; charset=utf-8" } })));
  }
});
"""


def service_worker(request):
    response = HttpResponse(SERVICE_WORKER, content_type="text/javascript; charset=utf-8")
    response["Cache-Control"] = "no-cache"
    response["Service-Worker-Allowed"] = "/"
    return response
