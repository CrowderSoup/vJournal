"""Installable on a phone: a web app manifest, a small service worker, and
the Digital Asset Links that let the Android app open the site
full screen.

The service worker caches only static files (they're content-hashed, so a
cached copy is never stale) and, when the network is gone, answers a page
load with a short offline page instead of the browser's error. Lists and
notes always come from the server: nothing personal is cached.
"""

from django.conf import settings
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
                {"name": "Today's note", "url": "/today"},
                {"name": "Search", "url": "/search/"},
                {"name": "New list", "url": "/new"},
            ],
            # Shows the installed web app in Android's share sheet, for
            # text, links, photos and PDFs. The service worker below takes
            # the POST and hands it to /add (views.receive).
            "share_target": {
                "action": "/add/share",
                "method": "POST",
                "enctype": "multipart/form-data",
                "params": {
                    "title": "title",
                    "text": "text",
                    "url": "url",
                    "files": [{"name": "files", "accept": SHARED_TYPES}],
                },
            },
        },
        content_type="application/manifest+json",
    )


# What the share sheet may hand over: what apps.files.attaching keeps.
SHARED_TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf"]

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
// Something shared from another app (the manifest's share_target). Its
// files wait in a cache for /add, which puts them in its form: the POST
// itself has no CSRF token, so it saves nothing.
const SHARED = "vjournal-shared";
async function receiveShare(request) {
  const form = await request.formData();
  const files = form.getAll("files").filter((f) => f && f.size);
  const query = new URLSearchParams();
  for (const key of ["title", "text", "url"]) if (form.get(key)) query.set(key, form.get(key));
  if (files.length) {
    await caches.delete(SHARED);
    const cache = await caches.open(SHARED);
    await Promise.all(files.map((file, i) => cache.put(`/add/shared/${i}`, new Response(file, {
      headers: { "Content-Type": file.type || "application/octet-stream", "X-Name": encodeURIComponent(file.name) },
    }))));
    query.set("shared", String(files.length));
  }
  return Response.redirect(`/add?${query}`, 303);
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method === "POST" && new URL(request.url).pathname === "/add/share") {
    event.respondWith(receiveShare(request));
    return;
  }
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


@cache_control(max_age=3600)
def assetlinks(request):
    """Says the Android app signed with ANDROID_CERT_SHA256 speaks for this
    site, so it opens as a Trusted Web Activity without a URL bar. Empty
    until the app is set up: Chrome then shows the bar, nothing breaks."""
    fingerprints = [f.strip().upper() for f in settings.ANDROID_CERT_SHA256 if f.strip()]
    if not fingerprints:
        return JsonResponse([], safe=False)
    return JsonResponse(
        [
            {
                "relation": ["delegate_permission/common.handle_all_urls"],
                "target": {
                    "namespace": "android_app",
                    "package_name": settings.ANDROID_PACKAGE,
                    "sha256_cert_fingerprints": fingerprints,
                },
            }
        ],
        safe=False,
    )
