from __future__ import annotations

import hashlib
import secrets

from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    """Sign-in is Pocket ID; this row is the local identity everything hangs off."""


class ApiToken(models.Model):
    """A personal token for a headless client (the vault push on a home
    server), acting as its user. Only a SHA-256 of it is stored; the token
    itself is shown once, by manage.py create_api_token. Revoke by deleting
    the row (admin)."""

    PREFIX = "vj_"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="api_tokens")
    name = models.CharField(max_length=100)
    token_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.user.username}: {self.name}"

    @classmethod
    def issue(cls, user, name: str) -> tuple[ApiToken, str]:
        token = cls.PREFIX + secrets.token_urlsafe(32)
        return cls.objects.create(user=user, name=name, token_hash=cls.hash(token)), token

    @classmethod
    def hash(cls, token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()
