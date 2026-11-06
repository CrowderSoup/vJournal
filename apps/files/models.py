"""The index over the files. Contents live in apps.files.storage.

Postgres holds paths, owners, and revision metadata. The file contents are
objects in the store, one per revision, so walking away from vJournal is a
matter of exporting the latest object for every file.
"""

import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q

from .storage import revision_key


def validate_name(name: str) -> None:
    if not name or name.strip() != name:
        raise ValidationError("A name can't be empty or start or end with a space.")
    if "/" in name or "\\" in name or name in (".", ".."):
        raise ValidationError("A name can't contain / or \\.")
    if any(ord(c) < 32 for c in name):
        raise ValidationError("A name can't contain control characters.")


class Folder(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="folders")
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.CASCADE, related_name="children")
    name = models.CharField(max_length=255, validators=[validate_name])
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["owner", "parent", "name"], name="folder_unique_name"),
            models.UniqueConstraint(
                fields=["owner", "name"], condition=Q(parent__isnull=True), name="folder_unique_root_name"
            ),
        ]

    def __str__(self):
        return self.path

    @property
    def path(self) -> str:
        parts, folder = [], self
        while folder is not None:
            parts.append(folder.name)
            folder = folder.parent
        return "/".join(reversed(parts))


class File(models.Model):
    class Kind(models.TextChoices):
        LIST = "list"
        # Notes arrive in phase 2.

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="files")
    folder = models.ForeignKey(Folder, null=True, blank=True, on_delete=models.CASCADE, related_name="files")
    name = models.CharField(max_length=255, validators=[validate_name])
    kind = models.CharField(max_length=16, choices=Kind.choices)
    # The current revision. Revision 1 is the file as created.
    revision = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    # Set when the owner deletes the list. The row, its shares, and its
    # revisions stay so it can be restored. Null means the list is live.
    # Nothing here purges deleted lists.
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        constraints = [
            # Deleted lists don't occupy the name, so a new list can reuse it.
            models.UniqueConstraint(
                fields=["owner", "folder", "name"],
                condition=Q(deleted_at__isnull=True),
                name="file_unique_name",
            ),
            models.UniqueConstraint(
                fields=["owner", "name"],
                condition=Q(folder__isnull=True, deleted_at__isnull=True),
                name="file_unique_root_name",
            ),
        ]

    def __str__(self):
        return self.path

    @property
    def path(self) -> str:
        return f"{self.folder.path}/{self.name}" if self.folder_id else self.name

    @property
    def storage_key(self) -> str:
        return revision_key(self.id, self.revision)


class Revision(models.Model):
    file = models.ForeignKey(File, on_delete=models.CASCADE, related_name="revisions")
    number = models.PositiveIntegerField()
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    # What changed, for history and live updates: the list edits applied, or
    # {"op": "create"}.
    ops = models.JSONField(default=list)
    size = models.PositiveIntegerField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["file", "number"], name="revision_unique_number")]
        ordering = ["file", "number"]

    @property
    def storage_key(self) -> str:
        return revision_key(self.file_id, self.number)


class Share(models.Model):
    """Access for one person to one file, or to a folder and everything in it.

    Only the owner shares. A share grants access, never ownership: removing
    it removes the access and nothing else.
    """

    class Role(models.TextChoices):
        READ = "read"
        EDIT = "edit"

    file = models.ForeignKey(File, null=True, blank=True, on_delete=models.CASCADE, related_name="shares")
    folder = models.ForeignKey(Folder, null=True, blank=True, on_delete=models.CASCADE, related_name="shares")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="shares")
    role = models.CharField(max_length=8, choices=Role.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(Q(file__isnull=False) & Q(folder__isnull=True))
                | (Q(file__isnull=True) & Q(folder__isnull=False)),
                name="share_file_xor_folder",
            ),
            models.UniqueConstraint(fields=["file", "user"], name="share_unique_file_user"),
            models.UniqueConstraint(fields=["folder", "user"], name="share_unique_folder_user"),
        ]

    @property
    def target(self):
        return self.file if self.file_id else self.folder
