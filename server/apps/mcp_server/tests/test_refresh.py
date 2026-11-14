"""Refreshing MCP tokens the way claude.ai does, retries and races included
(apps/accounts/oauth.py)."""

from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import AccessToken, RefreshToken

from apps.users.models import User

from .conftest import McpClient, oauth_tokens


@pytest.fixture
def aaron(transactional_db):
    return User.objects.create_user("aaron")


def refresh(tokens, refresh_token=None):
    return Client().post(
        "/o/token/",
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token or tokens["refresh_token"],
            "client_id": tokens["client_id"],
        },
    )


def works(access_token) -> bool:
    return McpClient(access_token).raw("tools/list").status_code == 200


def backdate(minutes):
    """Pretend the current access token was issued `minutes` ago."""
    AccessToken.objects.filter(scope="vjournal").update(updated=timezone.now() - timedelta(minutes=minutes))


def test_a_refresh_keeps_the_refresh_token(aaron):
    tokens = oauth_tokens(aaron)
    resp = refresh(tokens)
    assert resp.status_code == 200, resp.content
    assert resp.json()["refresh_token"] == tokens["refresh_token"]
    assert works(resp.json()["access_token"])


def test_two_refreshes_at_once_both_get_a_token_that_works(aaron):
    tokens = oauth_tokens(aaron)
    backdate(59)
    first = refresh(tokens).json()["access_token"]
    second = refresh(tokens).json()["access_token"]
    assert first != second
    assert works(first)
    assert works(second)


def test_the_replaced_token_only_overlaps_briefly(aaron):
    tokens = oauth_tokens(aaron)
    first = refresh(tokens).json()["access_token"]
    refresh(tokens)
    kept = AccessToken.objects.filter(scope="vjournal", source_refresh_token=None).exclude(
        pk=RefreshToken.objects.get().access_token_id
    )
    assert kept.count() == 2  # the original token, and `first`
    assert all(t.expires <= timezone.now() + timedelta(seconds=121) for t in kept)
    kept.update(expires=timezone.now() - timedelta(seconds=1))
    assert not works(first)


def test_a_late_retry_still_works_and_revokes_nothing(aaron):
    tokens = oauth_tokens(aaron)
    backdate(59)
    first = refresh(tokens)
    assert first.status_code == 200
    backdate(30)
    retry = refresh(tokens)
    assert retry.status_code == 200, retry.content
    assert works(retry.json()["access_token"])
    # Outside the overlap the old one is simply replaced.
    assert not works(first.json()["access_token"])
    assert RefreshToken.objects.filter(revoked__isnull=True).count() == 1


def test_a_refresh_after_the_access_token_expired(aaron):
    tokens = oauth_tokens(aaron)
    AccessToken.objects.filter(scope="vjournal").update(
        expires=timezone.now() - timedelta(minutes=5), updated=timezone.now() - timedelta(minutes=65)
    )
    assert not works(tokens["access_token"])
    resp = refresh(tokens)
    assert resp.status_code == 200, resp.content
    assert works(resp.json()["access_token"])


def test_replaying_a_refresh_token_rotated_before_the_switch_still_revokes_its_family(aaron, settings):
    tokens = oauth_tokens(aaron)
    settings.OAUTH2_PROVIDER = {**settings.OAUTH2_PROVIDER, "ROTATE_REFRESH_TOKEN": True}
    rotated = refresh(tokens).json()
    assert rotated["refresh_token"] != tokens["refresh_token"]
    settings.OAUTH2_PROVIDER = {**settings.OAUTH2_PROVIDER, "ROTATE_REFRESH_TOKEN": False}

    assert refresh(tokens).status_code == 400
    assert refresh(tokens, rotated["refresh_token"]).status_code == 400
    assert not works(rotated["access_token"])
