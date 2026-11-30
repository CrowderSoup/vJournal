"""The whole Pocket ID round trip, with Pocket ID's HTTP endpoints faked."""

from unittest import mock
from urllib.parse import parse_qs, urlparse

import pytest
import requests
from allauth.socialaccount.models import SocialAccount

from apps.files import services
from apps.users.models import User

ISSUER = "https://id.example.test"
DISCOVERY = {
    "issuer": ISSUER,
    "authorization_endpoint": f"{ISSUER}/authorize",
    "token_endpoint": f"{ISSUER}/api/oidc/token",
    "userinfo_endpoint": f"{ISSUER}/api/oidc/userinfo",
    "jwks_uri": f"{ISSUER}/.well-known/jwks.json",
    "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"],
}


def _response(url, payload, status=200):
    resp = requests.Response()
    resp.status_code = status
    resp.url = url
    resp._content = __import__("json").dumps(payload).encode()
    resp.headers["Content-Type"] = "application/json"
    return resp


class FakePocketId:
    """Answers discovery, token, and userinfo requests like Pocket ID."""

    def __init__(self, claims):
        self.claims = claims
        self.calls = []

    def __call__(self, session, method, url, *args, **kwargs):
        self.calls.append((method, url))
        if url == f"{ISSUER}/.well-known/openid-configuration":
            return _response(url, DISCOVERY)
        if url == DISCOVERY["token_endpoint"]:
            return _response(url, {"access_token": "at-123", "token_type": "Bearer", "expires_in": 3600})
        if url == DISCOVERY["userinfo_endpoint"]:
            return _response(url, self.claims)
        raise AssertionError(f"unexpected request {method} {url}")


def sign_in(client, claims):
    """POST the button, follow Pocket ID's redirect back to the callback."""
    fake = FakePocketId(claims)
    with mock.patch.object(requests.Session, "request", lambda session, *a, **kw: fake(session, *a, **kw)):
        start = client.post("/accounts/oidc/pocketid/login/")
        assert start.status_code == 302, start.content
        authorize = urlparse(start["Location"])
        assert f"{authorize.scheme}://{authorize.netloc}{authorize.path}" == DISCOVERY["authorization_endpoint"]
        query = parse_qs(authorize.query)
        assert query["code_challenge_method"] == ["S256"]  # PKCE
        assert "groups" in query["scope"][0].split()
        done = client.get("/accounts/oidc/pocketid/login/callback/", {"code": "c-1", "state": query["state"][0]})
    return done


CLAIMS = {
    "sub": "b0a4d6a2-0001",
    "preferred_username": "aaron",
    "email": "aaron@example.test",
    "email_verified": False,
    "given_name": "Aaron",
    "family_name": "Crowder",
    "groups": ["forge_admins", "household"],
}


@pytest.mark.django_db
def test_first_sign_in_creates_the_account_and_lands_home(client):
    done = sign_in(client, CLAIMS)
    assert done.status_code == 302 and done["Location"] == "/"
    user = User.objects.get()
    assert (user.username, user.email, user.get_full_name()) == ("aaron", "aaron@example.test", "Aaron Crowder")
    assert not user.has_usable_password()
    assert SocialAccount.objects.get().uid == "b0a4d6a2-0001"

    home = client.get("/")
    assert home.status_code == 200
    assert b"Aaron Crowder" in home.content
    assert b"@aaron" in home.content


@pytest.mark.django_db
def test_signing_in_again_updates_the_profile_and_keeps_the_lists(client):
    sign_in(client, CLAIMS)
    user = User.objects.get()
    services.create_list(user, "Groceries")
    client.post("/logout/")

    sign_in(client, {**CLAIMS, "email": "new@example.test", "family_name": "C."})
    assert User.objects.count() == 1
    user.refresh_from_db()
    assert (user.email, user.last_name) == ("new@example.test", "C.")
    assert b">Groceries<" in client.get("/").content


@pytest.mark.django_db
def test_people_are_matched_on_sub_not_email(client):
    """Someone who sets their Pocket ID email to yours doesn't get your lists."""
    sign_in(client, CLAIMS)
    client.post("/logout/")
    done = sign_in(client, {**CLAIMS, "sub": "someone-else", "preferred_username": "mallory"})
    assert done["Location"] == "/"
    assert User.objects.count() == 2
    mallory = SocialAccount.objects.get(uid="someone-else").user
    assert mallory.username == "mallory"
    assert client.session["_auth_user_id"] == str(mallory.pk)


@pytest.mark.django_db
def test_username_clashes_get_a_unique_name(client):
    User.objects.create_user("aaron")
    sign_in(client, CLAIMS)
    assert SocialAccount.objects.get().user.username != "aaron"


@pytest.mark.django_db
def test_home_needs_sign_in(client):
    resp = client.get("/")
    assert resp.status_code == 302 and resp["Location"] == "/login/?next=/"


@pytest.mark.django_db
def test_login_page_offers_only_pocket_id(client):
    resp = client.get("/login/?next=/")
    assert b"Sign in with Pocket ID" in resp.content
    assert b'action="/accounts/oidc/pocketid/login/"' in resp.content
    assert b'name="password"' not in resp.content


@pytest.mark.django_db
def test_login_page_drops_offsite_next(client):
    resp = client.get("/login/?next=https://evil.example/")
    assert b"evil.example" not in resp.content


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["/accounts/signup/", "/accounts/password/reset/"])
def test_local_account_routes_are_gone(client, path):
    assert client.get(path).status_code == 404


@pytest.mark.django_db
def test_allauths_login_page_sends_you_to_ours(client):
    resp = client.get("/accounts/login/?next=/")
    assert resp.status_code == 302 and resp["Location"] == "/login/?next=/"


@pytest.mark.django_db
def test_logout_is_post_only(client):
    sign_in(client, CLAIMS)
    assert client.get("/logout/").status_code == 405
    assert client.post("/logout/").status_code == 302
    assert client.get("/").status_code == 302
