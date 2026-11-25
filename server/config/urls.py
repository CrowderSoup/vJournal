from django.contrib import admin
from django.http import HttpResponse
from django.urls import include, path
from django.views.generic import RedirectView
from oauth2_provider.urls import metadata_urlpatterns as oauth2_metadata_urlpatterns

from apps.files import listapi
from apps.files.native_oauth import NativeDeviceAuthorizationView, NativeTokenView


def healthz(request):
    return HttpResponse("ok", content_type="text/plain")



urlpatterns = [
    path("", include("apps.files.syncurls")),
    path("o/token/", NativeTokenView.as_view()),
    path("o/device-authorization/", NativeDeviceAuthorizationView.as_view()),
    path("healthz", healthz),
    # The lists API for agents' tokens (apps/files/listapi.py).
    path("api/v1/lists", listapi.lists, name="api-lists"),
    path("api/v1/lists/<uuid:file_id>", listapi.list_detail, name="api-list"),
    path("api/v1/lists/<uuid:file_id>/ops", listapi.list_ops, name="api-list-ops"),
    path("", include("apps.web.urls")),
    path("", include("apps.accounts.urls")),
    # allauth's provider routes, including the Pocket ID callback at
    # /accounts/oidc/pocketid/login/callback/.
    # allauth's own sign-in page would be a second way in; send it to ours.
    path("accounts/login/", RedirectView.as_view(url="/login/", query_string=True)),
    path("accounts/", include("allauth.urls")),
    # OAuth for MCP clients (config/settings.py:OAUTH2_PROVIDER). RFC 8414
    # metadata at the root, as django-oauth-toolkit recommends; the issuer is
    # /o. /mcp and its protected-resource metadata are served by the MCP app
    # in config/asgi.py, ahead of these routes.
    path("", include((oauth2_metadata_urlpatterns, "oauth2_provider"), namespace="oauth2_metadata")),
    path("o/", include("oauth2_provider.urls", namespace="oauth2_provider")),
    path("admin/", admin.site.urls),
]
