from __future__ import annotations

from django.contrib.auth.models import AbstractUser
from django.db import models


def default_pins() -> list[str]:
    """What a new account's home screen shows: just today's note."""
    return ["today"]


class User(AbstractUser):
    """Sign-in is Pocket ID; this row is the local identity everything hangs off."""

    # The home screen's pins, in order: "today" (whatever today's daily
    # note is) or a file's id. apps/files/pins.py reads and changes them.
    pins = models.JSONField(default=default_pins, blank=True)
