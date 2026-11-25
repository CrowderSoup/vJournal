from __future__ import annotations

import hashlib
import secrets

from django.contrib.auth.models import AbstractUser
from django.db import models

API_TOKEN_PREFIX = "vjt_"


def default_pins() -> list[str]:
    """What a new account's home screen shows: just today's note."""
    return ["today"]


class User(AbstractUser):
    """Sign-in is Pocket ID; this row is the local identity everything hangs off.

    An agent is a sub-account of one person (its parent), as in vTodo. It
    never signs in: it uses an API token (ApiToken) and reads and edits what
    its parent can, but is never an owner (apps/files/permissions.py), so it
    can't share, move, delete or restore anything. Its edits are its own
    revisions, so they show who made them.
    """

    KIND_HUMAN = "human"
    KIND_AGENT = "agent"
    KIND_CHOICES = [(KIND_HUMAN, "Person"), (KIND_AGENT, "Agent")]

    # The home screen's pins, in order: "today" (whatever today's daily
    # note is) or a file's id. apps/files/pins.py reads and changes them.
    pins = models.JSONField(default=default_pins, blank=True)
    kind = models.CharField(max_length=16, choices=KIND_CHOICES, default=KIND_HUMAN)
    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.CASCADE, related_name="agents"
    )

    class Meta(AbstractUser.Meta):
        constraints = [
            models.CheckConstraint(
                condition=models.Q(kind="human", parent__isnull=True) | models.Q(kind="agent", parent__isnull=False),
                name="user_agent_has_parent",
            )
        ]

    @property
    def is_agent(self) -> bool:
        return self.kind == self.KIND_AGENT

    @property
    def principal(self):
        """The person this user acts for: an agent's parent, else themselves."""
        return self.parent if self.is_agent else self

    @property
    def display_name(self) -> str:
        return self.first_name or self.get_full_name() or self.username


def hash_api_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


class ApiToken(models.Model):
    """A bearer token for the lists API (apps/files/listapi.py). Only a hash
    is stored; the raw token is shown once."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="api_tokens")
    name = models.CharField(max_length=100, blank=True)
    token_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.name or f"Token {self.pk}"

    @classmethod
    def issue(cls, user, name: str = "") -> tuple["ApiToken", str]:
        raw = API_TOKEN_PREFIX + secrets.token_urlsafe(32)
        token = cls.objects.create(user=user, name=name[:100], token_hash=hash_api_token(raw))
        return token, raw
