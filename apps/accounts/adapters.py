"""Pocket ID is the only way in.

AccountAdapter closes every local route (password sign-up and the like).
SocialAccountAdapter lets a first Pocket ID sign-in create the account and
keeps the name and email in step with Pocket ID on every later sign-in.
People are matched on Pocket ID's `sub` (the SocialAccount uid), never on
email: Pocket ID marks emails unverified by default, and an email someone
can change in Pocket ID shouldn't decide whose lists they get.
"""

from allauth.account.adapter import DefaultAccountAdapter
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter


class AccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request):
        return False


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    def is_open_for_signup(self, request, sociallogin):
        return True

    def populate_user(self, request, sociallogin, data):
        user = super().populate_user(request, sociallogin, data)
        _apply_profile(user, sociallogin.account.extra_data)
        return user

    def pre_social_login(self, request, sociallogin):
        if sociallogin.is_existing:
            user = sociallogin.user
            if _apply_profile(user, sociallogin.account.extra_data):
                user.save(update_fields=["email", "first_name", "last_name"])


def _claims(extra_data: dict) -> dict:
    # allauth keeps the userinfo response, sometimes nested under "userinfo".
    extra = extra_data or {}
    return extra.get("userinfo") or extra


def _apply_profile(user, extra_data) -> bool:
    """Copy email and name from the Pocket ID claims. Returns True on a change."""
    claims = _claims(extra_data)
    fields = {
        "email": (claims.get("email") or "").strip(),
        "first_name": (claims.get("given_name") or "").strip()[:150],
        "last_name": (claims.get("family_name") or "").strip()[:150],
    }
    changed = False
    for field, value in fields.items():
        if value and getattr(user, field) != value:
            setattr(user, field, value)
            changed = True
    return changed
