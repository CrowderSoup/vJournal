"""Agent sub-accounts: users that act for a person through an API token.

The same idea as vTodo's agents. vHub's kitchen screen is one; a Claude
session or a script can be another. Each has its own token, so one can be
revoked without the others, and its edits show as its own.
"""

from __future__ import annotations

import re

from django.core.exceptions import ValidationError
from django.db import transaction

from .models import ApiToken, User

AGENT_TOKEN_NAME = "Agent token"


def _username(parent: User, name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:30] or "agent"
    base = f"{parent.username}+{slug}"[:140]
    candidate, n = base, 2
    while User.objects.filter(username__iexact=candidate).exists():
        candidate = f"{base}-{n}"
        n += 1
    return candidate


def _clean_name(name: str) -> str:
    name = (name or "").strip()
    if not name:
        raise ValidationError("Give the agent a name.")
    if len(name) > 100:
        raise ValidationError("That name is too long.")
    return name


def create_agent(*, parent: User, name: str) -> tuple[User, str]:
    """A new agent for `parent`, and its token. The raw token is only
    returned here, so show it once."""
    if parent.is_agent:
        raise ValidationError("An agent can't have agents of its own.")
    name = _clean_name(name)
    with transaction.atomic():
        agent = User(kind=User.KIND_AGENT, parent=parent, username=_username(parent, name), first_name=name)
        agent.set_unusable_password()
        agent.save()
        _token, raw = ApiToken.issue(agent, AGENT_TOKEN_NAME)
    return agent, raw


def rename_agent(agent: User, name: str) -> User:
    """Give the agent a new name. Its username, token and edits stay."""
    agent.first_name = _clean_name(name)
    agent.save(update_fields=["first_name"])
    return agent


def reissue_token(agent: User) -> str:
    """Revoke the agent's tokens and return a new one."""
    with transaction.atomic():
        agent.api_tokens.all().delete()
        _token, raw = ApiToken.issue(agent, AGENT_TOKEN_NAME)
    return raw


def agents_of(user: User):
    return User.objects.filter(parent=user, kind=User.KIND_AGENT).order_by("first_name", "pk")
