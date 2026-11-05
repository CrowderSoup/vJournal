from django.contrib import admin
from django.http import HttpResponse
from django.urls import include, path
from django.views.generic import RedirectView

from apps.web import views as web


def healthz(request):
    return HttpResponse("ok", content_type="text/plain")


urlpatterns = [
    path("healthz", healthz),
    path("", web.home, name="home"),
    path("", include("apps.accounts.urls")),
    # allauth's provider routes, including the Pocket ID callback at
    # /accounts/oidc/pocketid/login/callback/.
    # allauth's own sign-in page would be a second way in; send it to ours.
    path("accounts/login/", RedirectView.as_view(url="/login/", query_string=True)),
    path("accounts/", include("allauth.urls")),
    path("admin/", admin.site.urls),
]
