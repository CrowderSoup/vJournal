"""The index over the files. Contents live in apps.files.storage.

Postgres holds paths, owners, and revision metadata. The file contents are
objects in the store, one per revision, so walking away from vJournal is a
matter of exporting the latest object for every file.
"""

import uuid

from django.conf import settings
from django.contrib.postgres.search import SearchVectorField
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from .syncjournal import SyncTrackedModel
from django.db.models import Q
from django.db.models.functions import Lower
from pgvector.django import VectorField

from .storage import revision_key


# Not in names, so every name is a valid file name on every device that
# syncs, Windows included.
BANNED_IN_NAMES = ':*?"<>|'


def validate_name(name: str) -> None:
    if not name or name.strip() != name:
        raise ValidationError("A name can't be empty or start or end with a space.")
    if "/" in name or "\\" in name or name in (".", ".."):
        raise ValidationError("A name can't contain / or \\.")
    if any(ord(c) < 32 for c in name):
        raise ValidationError("A name can't contain control characters.")
    if any(c in BANNED_IN_NAMES for c in name):
        raise ValidationError(f"A name can't contain any of {' '.join(BANNED_IN_NAMES)}.")


class Folder(SyncTrackedModel):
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


class File(SyncTrackedModel):
    class Kind(models.TextChoices):
        LIST = "list"
        # Markdown, stored byte-for-byte. Links, tags, and frontmatter are
        # indexed in NoteMeta, Link, and Tag; the text is never rewritten.
        NOTE = "note"
        # Anything in the vault that isn't Markdown: images, PDFs, ...
        ATTACHMENT = "attachment"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="files")
    folder = models.ForeignKey(Folder, null=True, blank=True, on_delete=models.CASCADE, related_name="files")
    name = models.CharField(max_length=255, validators=[validate_name])
    kind = models.CharField(max_length=16, choices=Kind.choices)
    # The current revision. Revision 1 is the file as created.
    revision = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    # The file's lifecycle: null while it's live, the time it was deleted
    # otherwise. Change it only through soft_delete() and restore().
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True)
    # For a note on a list item: the list its frontmatter `list: "[[...]]"`
    # names, when that list has the same owner. The note then goes where the
    # list goes: whoever the list is shared with gets the same access to it
    # (apps.files.permissions). Worked out from the text by
    # notes.resolve_links, never set by hand.
    item_list = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="item_notes"
    )

    class Meta:
        constraints = [
            # Deleted lists don't occupy the name, so a new list can reuse it.
            # A person's live files have unique names, ignoring case, across
            # all their folders (apps.files.names numbers a taken name).
            models.UniqueConstraint(
                Lower("name"),
                "owner",
                condition=Q(deleted_at__isnull=True),
                name="file_unique_owner_name",
            ),
        ]

    def __str__(self):
        return self.path

    @property
    def path(self) -> str:
        return f"{self.folder.path}/{self.name}" if self.folder_id else self.name

    # --- lifecycle --------------------------------------------------------------
    #
    #            soft_delete()
    #     LIVE ----------------> DELETED
    #          <----------------
    #              restore()
    #
    # The owner deletes a list or note. The row, its shares, and its revisions
    # stay so it can be restored; nothing purges deleted files. A deleted file
    # doesn't occupy its name, so restore() can collide with a live file on
    # save (IntegrityError). Both transitions change only this instance; the
    # caller saves "deleted_at" (and "updated_at").

    class Lifecycle(models.TextChoices):
        LIVE = "live"
        DELETED = "deleted"

    @property
    def lifecycle(self) -> Lifecycle:
        return self.Lifecycle.LIVE if self.deleted_at is None else self.Lifecycle.DELETED

    @property
    def is_deleted(self) -> bool:
        return self.lifecycle is self.Lifecycle.DELETED

    def soft_delete(self, when=None) -> bool:
        """LIVE -> DELETED. False, and nothing changes, if it already is."""
        if self.is_deleted:
            return False
        self.deleted_at = when or timezone.now()
        return True

    def restore(self) -> bool:
        """DELETED -> LIVE. False, and nothing changes, if it already is."""
        if not self.is_deleted:
            return False
        self.deleted_at = None
        return True

    @property
    def storage_key(self) -> str:
        return revision_key(self.id, self.revision)


class Revision(SyncTrackedModel):
    file = models.ForeignKey(File, on_delete=models.CASCADE, related_name="revisions")
    number = models.PositiveIntegerField()
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    # What changed, for history and live updates: the list edits applied, or
    # {"op": "create"}.
    ops = models.JSONField(default=list)
    size = models.PositiveIntegerField()
    # Hex SHA-256 of the object, so the importer can tell whether a file
    # changed without downloading it. Blank on revisions written before it
    # existed.
    sha256 = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["file", "number"], name="revision_unique_number")]
        ordering = ["file", "number"]

    @property
    def storage_key(self) -> str:
        return revision_key(self.file_id, self.number)


class NoteMeta(models.Model):
    """What apps.files.notefmt found in a note's current revision.

    Links and Tags are rebuilt from the same revision at the same time, so
    `revision` says how fresh all three are. A parser change bumps
    notefmt.PARSER_VERSION and the next import re-indexes without writing a
    revision.
    """

    file = models.OneToOneField(File, primary_key=True, on_delete=models.CASCADE, related_name="note_meta")
    revision = models.PositiveIntegerField()
    parser_version = models.PositiveIntegerField()
    # The frontmatter as data. Only what the parser understood; the text in
    # the store is the source of truth.
    frontmatter = models.JSONField(default=dict)
    # False when the frontmatter had lines the parser couldn't read.
    frontmatter_valid = models.BooleanField(default=True)
    # Full-text index for apps.files.search (Postgres only; null elsewhere).
    # Lexemes and positions, not the text: Postgres still never holds file
    # contents. Weighted: title A, tags and headings B, folders C, body D.
    search = SearchVectorField(null=True, editable=False)


# The size of apps.files.embedding's vectors (bge-small-en-v1.5). A model
# with another size needs a migration for NoteChunk.embedding.
EMBEDDING_DIMENSIONS = 384


class NoteChunk(models.Model):
    """A section of a note's current revision, for semantic search
    (apps.files.semantic).

    Offsets into the revision's text, not the text: Postgres still never
    holds file contents. The embedding is null until it's been computed,
    and `model` names the model that computed it.
    """

    file = models.ForeignKey(File, on_delete=models.CASCADE, related_name="chunks")
    revision = models.PositiveIntegerField()
    ordinal = models.PositiveSmallIntegerField()
    start = models.PositiveIntegerField()
    end = models.PositiveIntegerField()
    # Of the text embedded (title, heading path, section), so a section that
    # didn't change keeps its embedding across revisions.
    sha256 = models.CharField(max_length=64)
    model = models.CharField(max_length=100, blank=True)
    embedding = VectorField(dimensions=EMBEDDING_DIMENSIONS, null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["file", "ordinal"], name="notechunk_file_ordinal")]


class Link(models.Model):
    """One [[wikilink]] or ![[embed]] in a note, in the order written.

    `target` is null while nothing matches. Unresolved links are kept and
    resolved again whenever the owner's files change, so a link written
    before its note exists starts working once it does.
    """

    source = models.ForeignKey(File, on_delete=models.CASCADE, related_name="links_out")
    target = models.ForeignKey(File, null=True, blank=True, on_delete=models.SET_NULL, related_name="links_in")
    # As written, without #subpath or |alias. Empty for [[#Heading]] in the same note.
    target_path = models.TextField()
    # After the first #: a heading ("Plan", "Plan#Week 1") or a block ("^a1b2c3").
    subpath = models.TextField(blank=True, default="")
    alias = models.TextField(blank=True, default="")
    embed = models.BooleanField(default=False)
    # Character offset of the link in the note's text.
    position = models.PositiveIntegerField()

    class Meta:
        ordering = ["source", "position"]


class Tag(models.Model):
    """A tag on a file, once per file however often it appears.

    The flags say where it comes from, and a tag can come from more than
    one place. A note's tags are in its text (frontmatter `tags:` or a #tag
    in the body) and are rebuilt from it on every write, so the database
    never holds a tag the note doesn't. An attachment has no text to hold
    them, so its tags are stored here (apps.files.tags). Rebuilding a
    note's tags never touches stored ones.
    """

    file = models.ForeignKey(File, on_delete=models.CASCADE, related_name="tags")
    # As first written, without the #.
    name = models.TextField()
    # Casefolded, for search. Obsidian treats #Idea and #idea as one tag.
    key = models.TextField(db_index=True)
    in_frontmatter = models.BooleanField(default=False)
    in_body = models.BooleanField(default=False)
    stored = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["file", "key"], name="tag_unique_key")]
        ordering = ["file", "key"]


class Collection(SyncTrackedModel):
    """A tag promoted into a first-class home page for notes, lists and files.

    Membership comes from tags: any live file of `owner` tagged `#<tag>` or
    `#<tag>/...` belongs to the collection, so one file can sit in several
    collections at once. Sharing a collection shares every file in it with
    those people; deleting the collection only removes the page and its
    collection shares, never the files or their tags.
    """

    class Colour(models.TextChoices):
        TEAL = "teal"
        COPPER = "copper"
        PLUM = "plum"
        MOSS = "moss"
        SLATE = "slate"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="collections")
    # Tag spelling without '#', and its casefolded key (matches notefmt.tag_key).
    tag = models.CharField(max_length=120)
    tag_key = models.CharField(max_length=120, db_index=True)
    name = models.CharField(max_length=120)
    colour = models.CharField(max_length=16, choices=Colour.choices, default=Colour.TEAL)
    description = models.TextField(blank=True, default="")
    overview_note = models.ForeignKey(
        File, null=True, blank=True, on_delete=models.SET_NULL, related_name="overview_for_collections"
    )
    # Prefix hidden from display titles inside this collection without renaming
    # the underlying files, e.g. "vFitness - ".
    hide_prefix = models.CharField(max_length=120, blank=True, default="")
    is_archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["owner", "tag_key"], name="collection_unique_owner_tag"),
        ]
        ordering = ["name", "tag_key"]

    def __str__(self):
        return f"{self.name} (#{self.tag})"


class Share(SyncTrackedModel):
    """Access for one person to one file, a folder, or a collection.

    Only the owner shares. A share grants access, never ownership: removing
    it removes the access and nothing else.
    """

    class Role(models.TextChoices):
        READ = "read"
        EDIT = "edit"

    file = models.ForeignKey(File, null=True, blank=True, on_delete=models.CASCADE, related_name="shares")
    folder = models.ForeignKey(Folder, null=True, blank=True, on_delete=models.CASCADE, related_name="shares")
    collection = models.ForeignKey(
        Collection, null=True, blank=True, on_delete=models.CASCADE, related_name="shares"
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="shares")
    role = models.CharField(max_length=8, choices=Role.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(Q(file__isnull=False) & Q(folder__isnull=True) & Q(collection__isnull=True))
                | (Q(file__isnull=True) & Q(folder__isnull=False) & Q(collection__isnull=True))
                | (Q(file__isnull=True) & Q(folder__isnull=True) & Q(collection__isnull=False)),
                name="share_exactly_one_target",
            ),
            models.UniqueConstraint(fields=["file", "user"], name="share_unique_file_user"),
            models.UniqueConstraint(fields=["folder", "user"], name="share_unique_folder_user"),
            models.UniqueConstraint(fields=["collection", "user"], name="share_unique_collection_user"),
        ]

    @property
    def target(self):
        if self.file_id:
            return self.file
        if self.folder_id:
            return self.folder
        return self.collection


class SyncClock(models.Model):
    """Singleton transactional counter; never an independently allocated sequence."""
    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    watermark = models.PositiveBigIntegerField(default=0)
    retention_floor = models.PositiveBigIntegerField(default=0)


class ChangeLog(models.Model):
    seq = models.PositiveBigIntegerField(primary_key=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    file_id = models.UUIDField()
    op = models.CharField(max_length=20)
    metadata = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["user", "seq"], name="sync_change_user_seq")]
        ordering = ["seq"]


class SyncFileState(models.Model):
    """Last recipient image survives feed GC and file/share deletion."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    file_id = models.UUIDField()
    metadata = models.JSONField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "file_id"], name="sync_state_user_file")]


class SyncDevice(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    name = models.CharField(max_length=100)
    ack_seq = models.PositiveBigIntegerField(default=0)
    pinned_bases = models.JSONField(default=list)
    folders = models.JSONField(default=None, null=True)
    last_seen = models.DateTimeField(default=timezone.now)
    # ACTIVE -> REVOKED, once: a revoked device never acknowledges again, and
    # its token family stops authenticating (apps.files.syncapi.oauth_token).
    # Null while active. Change it only through revoke().
    revoked_at = models.DateTimeField(null=True, blank=True)
    # The DOT refresh-token family the device registered with. Rotation keeps the
    # family, so revoking the device can end its tokens, not only its registry row.
    token_family = models.UUIDField(null=True, blank=True, db_index=True)

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    def revoke(self) -> bool:
        """ACTIVE -> REVOKED. Revoking again keeps the first time and returns False."""
        if self.is_revoked:
            return False
        self.revoked_at = timezone.now()
        return True


class SyncFileIdentity(models.Model):
    """UUID graveyard: a deleted user's/file's immutable storage key is never reused."""
    id = models.UUIDField(primary_key=True)
