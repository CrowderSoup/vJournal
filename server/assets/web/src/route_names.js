// Browser transaction names use Django's route shapes, not the raw URL.
// GlitchTip groups transactions by name, so naming a page /n/<uuid>/ makes a
// new group for every note; /n/{id}/ keeps them together and doesn't store a
// note id in a dashboard. The shapes come from apps/web/urls.py,
// apps/files/syncurls.py and config/urls.py (plus the allauth paths the site
// redirects through).

const UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";

const ROUTES = [
  // The share page's first segment is the kind (note/list/attachment).
  [new RegExp(`^/share/[^/]+/${UUID}/$`, "i"), "/share/{kind}/{id}/"],
  [
    new RegExp(`^/api/collections/${UUID}/shares/[^/]+$`, "i"),
    "/api/collections/{id}/shares/{username}",
  ],
  [new RegExp(`^/api/files/${UUID}/revisions/\\d+$`, "i"), "/api/files/{id}/revisions/{revision}"],
  // Opaque tokens: an export link and allauth's email/password keys.
  [/^\/export\/link\/[^/]+$/, "/export/link/{token}"],
  [/^\/accounts\/confirm-email\/[^/]+\/$/, "/accounts/confirm-email/{key}/"],
  [/^\/accounts\/password\/reset\/key\/[^/]+\/$/, "/accounts/password/reset/key/{key}/"],
  // OAuth device-code approval/status and dynamic client registration.
  [/^\/o\/device-confirm\/[^/]+\/[^/]+\/?$/, "/o/device-confirm/{client_id}/{user_code}"],
  [
    /^\/o\/device-grant-status\/[^/]+\/[^/]+\/?$/,
    "/o/device-grant-status/{client_id}/{user_code}",
  ],
  [/^\/o\/register\/[^/]+\/$/, "/o/register/{client_id}/"],
];

export function routeName(name) {
  if (typeof name !== "string" || !name.startsWith("/")) return name;
  const path = name.split(/[?#]/, 1)[0];
  for (const [pattern, replacement] of ROUTES) {
    if (pattern.test(path)) return replacement;
  }
  // Every <uuid:…> and <int:…> in the URL confs; no static path is all hex
  // and hyphens in UUID shape, or all digits.
  return path.replace(new RegExp(UUID, "gi"), "{id}").replace(/\/\d+(?=\/|$)/g, "/{id}");
}
