from __future__ import annotations

from django.contrib.auth.models import AbstractUser


class User(AbstractUser):
    """Sign-in is Pocket ID; this row is the local identity everything hangs off."""

