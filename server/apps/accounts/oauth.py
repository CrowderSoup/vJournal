"""How refresh tokens behave (config/settings.py:OAUTH2_PROVIDER).

Refresh tokens don't rotate. With rotation and reuse protection, a client that
sends the refresh token it just traded in (the response got lost, or two of its
workers refreshed at once) gets the whole grant revoked, and the person has to
connect again. claude.ai keeps the tokens on its servers, and that's how people
kept losing the vJournal connector mid-conversation. Without rotation, a refresh
keeps the refresh token and replaces the access token in place, so a retry just
works.

Replacing in place has its own race: two refreshes a moment apart, and the
first one's access token is gone before its client has used it. Tokens are
stored hashed, so we can't hand the second caller the first one's token.
Instead the access token being replaced stays valid for a short while beside
the new one.
"""

from datetime import timedelta

from django.contrib.auth.hashers import get_hasher, identify_hasher, make_password
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, get_refresh_token_model
from oauth2_provider.settings import oauth2_settings

from apps.files.native_oauth import NativeOAuth2Validator

AccessToken = get_access_token_model()
RefreshToken = get_refresh_token_model()

# How long an access token replaced by a refresh keeps working, and how recent
# that token must be for us to keep it. Long enough for a client's other
# request to arrive and use it; short enough that a token nobody holds dies
# soon. Its client gets a 401 afterwards, refreshes, and is fine.
OVERLAP = timedelta(seconds=120)


class FastClientSecrets:
    """Re-hashes a client secret stored with an older, slower hasher
    (apps/accounts/hashers.py) once its client has signed in with it: the only
    time we have the secret itself. A validator handles one request."""

    _proven_secret = None

    def _check_secret(self, provided_secret, stored_secret):
        ok = super()._check_secret(provided_secret, stored_secret)
        if ok:
            self._proven_secret = provided_secret
        return ok

    def authenticate_client(self, request, *args, **kwargs):
        self._proven_secret = None
        ok = super().authenticate_client(request, *args, **kwargs)
        if ok and self._proven_secret is not None:
            rehash_client_secret(request.client, self._proven_secret)
        return ok


def rehash_client_secret(client, secret):
    stored = client.client_secret
    try:
        current = identify_hasher(stored)
    except ValueError:
        return  # Kept in plain text (hash_client_secret=False).
    wanted = get_hasher(oauth2_settings.CLIENT_SECRET_HASHER)
    if current.algorithm == wanted.algorithm and not current.must_update(stored):
        return
    rehashed = make_password(secret, hasher=wanted)
    # Only if no one changed it meanwhile; update() skips the field's hashing.
    type(client).objects.filter(pk=client.pk, client_secret=stored).update(client_secret=rehashed)
    client.client_secret = rehashed


class OAuth2Validator(FastClientSecrets, NativeOAuth2Validator):
    def _save_bearer_token(self, token, request, *args, **kwargs):
        outgoing = self._outgoing_access_token(request)
        super()._save_bearer_token(token, request, *args, **kwargs)
        if outgoing is not None:
            # After super(): the row it replaced no longer has this checksum.
            outgoing.save()

    def _outgoing_access_token(self, request):
        """A copy of the access token this refresh is about to replace, to keep
        it working for OVERLAP, if it was issued within OVERLAP; else None."""
        if request.grant_type != "refresh_token" or self.rotate_refresh_token(request):
            return None
        refresh = getattr(request, "refresh_token_instance", None)
        if not isinstance(refresh, RefreshToken) or refresh.access_token_id is None:
            return None
        if request.client.authorization_grant_type == request.client.GRANT_DEVICE_CODE:
            # The native app refreshes one at a time (docs/API-CONTRACT.md), and
            # revoking a device finds its tokens through the refresh token, which
            # a copy isn't tied to.
            return None
        current = AccessToken.objects.select_for_update().filter(pk=refresh.access_token_id).first()
        now = timezone.now()
        if current is None or current.is_expired() or current.updated < now - OVERLAP:
            return None
        return AccessToken(
            user_id=current.user_id,
            application_id=current.application_id,
            scope=current.scope,
            resource=current.resource,
            expires=min(current.expires, now + OVERLAP),
            token=current.token,
            token_checksum=current.token_checksum,
        )
