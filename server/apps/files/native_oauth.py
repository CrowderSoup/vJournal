"""Narrow DOT 3.4.1 / oauthlib 4.0.1 device response compatibility fix.

OAuthlib adds an optional scope field; DOT's DeviceCodeResponse dataclass rejects
it with TypeError before persisting the grant. DOT already reads the requested
scope directly from the form, so removing only this response extension preserves
scope authorization. OAuthlib4 also requires validate_device_code; the bridge below
enforces client binding, expiry, active users and atomic single-use consumption,
while preserving DOT refresh reuse protection and authorization-code PKCE. Refresh
behaviour itself is in apps/accounts/oauth.py.
"""

from contextvars import ContextVar
from datetime import timedelta

from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from oauth2_provider.models import get_device_grant_model
from oauth2_provider.oauth2_validators import OAuth2Validator
from oauth2_provider.views.base import TokenView
from oauth2_provider.views.device import DeviceAuthorizationView
from oauthlib.oauth2.rfc8628.grant_types.device_code import DeviceCodeGrant

# The device grant NativeTokenView has locked in this request's transaction,
# so validate_device_code needn't lock and read it (and its user) again.
_locked_grant = ContextVar("native_locked_device_grant", default=None)


def _lock_grant(device_code, client_id):
    """The device grant, row-locked until the transaction ends, with its user.
    Only the grant's row is locked, not the person's."""
    return (
        get_device_grant_model()
        .objects.select_for_update(of=("self",))
        .select_related("user")
        .filter(device_code=device_code, client_id=client_id)
        .first()
    )


class NativeDeviceAuthorizationView(DeviceAuthorizationView):
    def create_device_authorization_response(self, request):
        headers, response, status = super().create_device_authorization_response(
            request
        )
        if status == 200:
            response.pop("scope", None)
        return headers, response, status


class NativeOAuth2Validator(OAuth2Validator):
    """Bridge OAuthlib4's required validator while retaining all DOT auth policies."""

    def validate_device_code(self, client_id, code, request, *args, **kwargs):
        grant = _locked_grant.get()
        if grant is None or grant.device_code != code or grant.client_id != client_id:
            grant = _lock_grant(code, client_id)
        if grant is None:
            return None
        if grant.is_expired():
            return DeviceCodeGrant.DEVICE_CODE_EXPIRED
        if grant.status == grant.AUTHORIZATION_PENDING:
            return DeviceCodeGrant.DEVICE_CODE_PENDING
        if grant.status == grant.DENIED:
            return DeviceCodeGrant.DEVICE_CODE_DENIED
        if (
            grant.status != grant.AUTHORIZED
            or grant.user is None
            or not grant.user.is_active
        ):
            return None
        request.user = grant.user
        request.scopes = grant.scope.split()
        request._native_device_grant_id = grant.pk
        return DeviceCodeGrant.DEVICE_CODE_AUTHORIZED

    def _save_bearer_token(self, token, request, *args, **kwargs):
        result = super()._save_bearer_token(token, request, *args, **kwargs)
        # Same transaction as token creation, while the outer token view holds its
        # row lock: an approved device code can issue tokens only once.
        grant_id = getattr(request, "_native_device_grant_id", None)
        if grant_id is not None:
            get_device_grant_model().objects.filter(pk=grant_id).delete()
        return result


class NativeTokenView(TokenView):
    def post(self, request, *args, **kwargs):
        if request.POST.get(
            "grant_type"
        ) == "urn:ietf:params:oauth:grant-type:device_code" and not request.POST.get(
            "device_code"
        ):
            return JsonResponse({"error": "invalid_request"}, status=400)
        return super().post(request, *args, **kwargs)

    def device_flow_token_response(self, request, device_code, *args, **kwargs):
        with transaction.atomic():
            grant = _lock_grant(device_code, request.POST.get("client_id"))
            if grant is None:
                return JsonResponse({"error": "invalid_grant"}, status=400)
            if grant.is_expired():
                return JsonResponse({"error": "expired_token"}, status=400)
            if grant.status == grant.AUTHORIZATION_PENDING:
                now = timezone.now()
                if now - grant.last_checked < timedelta(seconds=grant.interval):
                    return JsonResponse({"error": "slow_down"}, status=400)
                grant.save(update_fields=["last_checked"])
            # Still locked: validate_device_code, later in this same
            # transaction, checks this row rather than reading it again.
            locked = _locked_grant.set(grant)
            try:
                return super().device_flow_token_response(
                    request, device_code, *args, **kwargs
                )
            finally:
                _locked_grant.reset(locked)
