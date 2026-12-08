import assert from "node:assert/strict";
import test from "node:test";

import { routeName } from "./route_names.js";

const id = "0f8fad5b-d9cb-469f-a165-70867728950e";

const cases = [
  // Static pages keep their route.
  ["/", "/"],
  ["/lists/", "/lists/"],
  ["/search/", "/search/"],
  ["/settings/connections/", "/settings/connections/"],
  // Notes, lists, collections and files.
  [`/n/${id}/`, "/n/{id}/"],
  [`/n/${id}/edit`, "/n/{id}/edit"],
  [`/n/${id}/preview`, "/n/{id}/preview"],
  [`/l/${id}/`, "/l/{id}/"],
  [`/l/${id}/items`, "/l/{id}/items"],
  [`/c/${id}/archive`, "/c/{id}/archive"],
  [`/a/${id}`, "/a/{id}"],
  [`/f/${id}/`, "/f/{id}/"],
  [`/pin/${id}`, "/pin/{id}"],
  // Deeper routes with more than one dynamic part.
  [`/share/note/${id}/`, "/share/{kind}/{id}/"],
  [`/settings/connections/devices/${id}/revoke/`, "/settings/connections/devices/{id}/revoke/"],
  ["/settings/connections/oauth/42/revoke/", "/settings/connections/oauth/{id}/revoke/"],
  ["/export/link/opaque-token", "/export/link/{token}"],
  // Sync and lists API.
  [`/api/files/${id}`, "/api/files/{id}"],
  [`/api/files/${id}/revisions/7`, "/api/files/{id}/revisions/{revision}"],
  [`/api/files/${id}/tags`, "/api/files/{id}/tags"],
  [`/api/devices/${id}/ack`, "/api/devices/{id}/ack"],
  [`/api/collections/${id}/shares/aaron`, "/api/collections/{id}/shares/{username}"],
  [`/api/v1/lists/${id}/ops`, "/api/v1/lists/{id}/ops"],
  // Auth paths that carry a key.
  ["/accounts/confirm-email/key-123/", "/accounts/confirm-email/{key}/"],
  ["/accounts/password/reset/key/abc-def/", "/accounts/password/reset/key/{key}/"],
  // OAuth device-flow and client-registration paths.
  ["/o/device-confirm/vj-cli/ABCD-EFGH", "/o/device-confirm/{client_id}/{user_code}"],
  ["/o/device-confirm/vj-cli/ABCD-EFGH/", "/o/device-confirm/{client_id}/{user_code}"],
  ["/o/device-grant-status/vj-cli/ABCD-EFGH", "/o/device-grant-status/{client_id}/{user_code}"],
  ["/o/register/client-abc123/", "/o/register/{client_id}/"],
  // Queries and fragments don't become part of the transaction name.
  [`/n/${id}/?from=search#top`, "/n/{id}/"],
];

for (const [url, expected] of cases) {
  test(`${url} is named ${expected}`, () => {
    assert.equal(routeName(url), expected);
  });
}

test("non-paths and missing names are left alone", () => {
  assert.equal(routeName(undefined), undefined);
  assert.equal(routeName("https://example.test/n/anything"), "https://example.test/n/anything");
});
