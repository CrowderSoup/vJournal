"""Folders are only for sharing: making them, and emptying one nobody shares."""

import io

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command

from apps.files import daily, editing, notes, permissions, services, sharing, tags
from apps.files.models import File, Folder, Tag
from apps.files.paths import folder_tag, sync_path
from apps.files.storage import get_store
from apps.users.models import User


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


@pytest.fixture
def avery(db):
    return User.objects.create_user("avery")


@pytest.fixture
def rosa(db):
    return User.objects.create_user("rosa")


def text_of(file):
    file.refresh_from_db()
    return get_store().get(file.storage_key).decode()


# --- tags in a note's text ------------------------------------------------------------


@pytest.mark.parametrize(
    "before, after",
    [
        ("hello\n", "---\ntags:\n  - household\n---\nhello\n"),
        ("---\ntitle: x\n---\nbody\n", "---\ntitle: x\ntags:\n  - household\n---\nbody\n"),
        ("---\ntags: [a, b]\ntitle: x\n---\n", "---\ntags:\n  - a\n  - b\n  - household\ntitle: x\n---\n"),
        ("---\ntag: a b\n---\n", "---\ntags:\n  - a\n  - b\n  - household\n---\n"),
        ("---\ntags:\n  - a\nother: 1\n---\n", "---\ntags:\n  - a\n  - household\nother: 1\n---\n"),
        ("---\n---\nb", "---\ntags:\n  - household\n---\nb"),
        # Already there, in the frontmatter or the body, in any case.
        ("---\ntags: [Household]\n---\n", "---\ntags: [Household]\n---\n"),
        ("Chores #household\n", "Chores #household\n"),
    ],
)
def test_retag_adds_to_the_frontmatter(before, after):
    assert tags.retag(before, add=["household"]) == after


def test_retag_removes_from_the_frontmatter_and_the_body():
    text = "---\ntags: [template, project]\n---\n# {{title}}\n#template\nA #template here, not `#template`.\n"
    assert tags.retag(text, remove=["template"]) == (
        "---\ntags:\n  - project\n---\n# {{title}}\nA here, not `#template`.\n"
    )
    # A frontmatter left empty goes.
    assert tags.retag("---\ntags: [template]\n---\n# Daily\n", remove=["template"]) == "# Daily\n"


def test_retag_leaves_frontmatter_it_cant_read_and_tags_the_body():
    text = "---\n- not: [a map\n---\nbody\n"
    assert tags.retag(text, add=["household"]) == text.rstrip("\n") + "\n\n#household\n"


@pytest.mark.parametrize(
    "names, tag",
    [
        (["Blog Posts", "Posts"], "blog-posts/posts"),
        (["Personal", "Health"], "personal/health"),
        (["Daily", "2026", "11"], "daily"),
        (["Café & Co."], "café-co"),
        (["2026"], None),
        (["!!!"], None),
    ],
)
def test_folder_tags(names, tag):
    assert folder_tag(names) == tag


# --- making folders -----------------------------------------------------------------


def test_a_folder_is_shared_as_its_made(aaron, avery, rosa):
    with pytest.raises(ValidationError, match="say who to share it with"):
        sharing.create_folder(aaron, "Household")
    with pytest.raises(sharing.UnknownUser):
        sharing.create_folder(aaron, "Household", usernames=["avery", "nobody"])
    assert not Folder.objects.exists()

    home = sharing.create_folder(aaron, "Household", usernames=["avery", "Rosa"], role="read")
    assert [(s.user, s.role) for s in sharing.shares_of(aaron, home)] == [(avery, "read"), (rosa, "read")]
    # Inside a shared folder, a folder is shared the way its parent is.
    kitchen = sharing.create_folder(aaron, "Kitchen", parent=home)
    assert kitchen.parent == home and sharing.shares_of(aaron, kitchen) == []


def test_no_folders_inside_one_nobody_shares(aaron, avery):
    old = Folder.objects.create(owner=aaron, name="Projects")  # from before folders went away
    with pytest.raises(ValidationError, match="isn't shared"):
        sharing.create_folder(aaron, "Ideas", parent=old)
    theirs = sharing.create_folder(avery, "Trips", usernames=["aaron"], role="read")
    with pytest.raises(PermissionDenied):
        sharing.create_folder(aaron, "Japan", parent=theirs)


# --- emptying a folder nobody shares ------------------------------------------------


@pytest.fixture
def household(aaron, avery, rosa):
    home = sharing.create_folder(aaron, "Household", usernames=["avery"])
    kitchen = sharing.create_folder(aaron, "Kitchen", parent=home)
    kids = sharing.create_folder(aaron, "Kids", parent=home)
    sharing.share(aaron, kids, "rosa", "edit")  # shared on its own too
    return home, kitchen, kids


def test_the_last_share_going_empties_the_folder(aaron, avery, rosa, household):
    home, kitchen, kids = household
    chores = editing.create_note(aaron, "Shared/aaron/Household/Chores", "---\ntags: [weekly]\n---\n- dishes\n").file
    recipes = editing.create_note(aaron, "Shared/aaron/Household/Kitchen/Recipes", "Soup\n").file
    photo = notes.create_file(aaron, kitchen, "fridge.png", b"\x89PNG", author=aaron, ops=[])
    groceries = services.create_list(aaron, "Groceries", folder=home).file
    bedtime = editing.create_note(aaron, "Shared/aaron/Household/Kids/Bedtime", "8pm\n").file
    gone = editing.create_note(aaron, "Shared/aaron/Household/Old", "x\n").file
    editing.delete_note(aaron, gone.id)

    assert sharing.unshare(aaron, home, "avery") is True

    for file in (chores, recipes, photo, groceries, gone):
        file.refresh_from_db()
        assert file.folder is None
    assert text_of(chores) == "---\ntags:\n  - weekly\n  - household\n---\n- dishes\n"
    assert chores.revision == 2 and chores.revisions.get(number=2).ops == [{"op": "flatten", "tags": ["household"]}]
    assert text_of(recipes) == "---\ntags:\n  - household/kitchen\n---\nSoup\n"
    assert tags.stored(photo) == ["household/kitchen"]
    assert groceries.revision == 1  # lists don't hold tags yet
    assert gone.revision == 1 and gone.deleted_at is not None  # moved, not touched
    assert Tag.objects.filter(file=chores, key="household").exists()  # searchable straight away

    # Kids is still shared with rosa, so it stays a folder, with Household
    # above it (unshared, so it never shows).
    assert set(Folder.objects.values_list("name", flat=True)) == {"Household", "Kids"}
    bedtime.refresh_from_db()
    assert bedtime.folder == kids and text_of(bedtime) == "8pm\n"
    assert sync_path(rosa, bedtime) == "Shared/aaron/Kids/Bedtime.md"
    assert sync_path(aaron, chores) == "Notes/Chores.md"
    assert sync_path(aaron, groceries) == "Lists/Groceries.list"
    with pytest.raises(File.DoesNotExist):
        services.get_list(avery, groceries.id)

    # The last share on Kids takes it, and now Household, away too.
    sharing.unshare(aaron, kids, "rosa")
    assert not Folder.objects.exists()
    assert text_of(bedtime) == "---\ntags:\n  - household/kids\n---\n8pm\n"


def test_a_folder_someone_still_shares_stays(aaron, avery, rosa, household):
    home, _, _ = household
    sharing.share(aaron, home, "rosa", "read")
    chores = editing.create_note(aaron, "Shared/aaron/Household/Chores", "x\n").file
    sharing.unshare(aaron, home, "avery")
    chores.refresh_from_db()
    assert chores.folder == home and chores.revision == 1
    # Unsharing a subfolder whose parent is still shared changes nothing either.
    _, _, kids = household
    sharing.unshare(aaron, kids, "rosa")
    assert Folder.objects.filter(pk=kids.pk).exists()


def test_a_lists_old_item_notes_folder_turns_into_list_lines(aaron, avery, rosa):
    home = sharing.create_folder(aaron, "Trips", usernames=["avery"])
    trip = services.create_list(aaron, "Camping", folder=home).file
    sharing.share(aaron, trip, "rosa", "read")
    old = Folder.objects.create(owner=aaron, parent=home, name="Camping", notes_for=trip)
    note = notes.create_file(aaron, old, "Tent.md", b"Green one.\n", author=aaron, ops=[])

    sharing.unshare(aaron, home, "avery")
    note.refresh_from_db()
    assert note.folder is None and note.item_list_id == trip.id
    assert text_of(note) == '---\nlist: "[[Camping]]"\n---\nGreen one.\n'  # no #trips/camping
    assert permissions.can_read(rosa, note) and not permissions.can_read(avery, note)
    assert not Folder.objects.exists()


# --- flatten_folders ----------------------------------------------------------------


def old(owner, path, data=b"x\n"):
    """A file in folders nobody shares, from before folders went away."""
    *parents, name = path.split("/")
    folder = None
    for part in parents:
        folder, _ = Folder.objects.get_or_create(owner=owner, parent=folder, name=part)
    return notes.create_file(owner, folder, name, data, author=owner, ops=[])


@pytest.fixture
def vault(aaron, avery):
    plan = old(aaron, "Blog Posts/Drafts/Plan.md", b"---\ntitle: Plan\n---\nSee [[Blog Posts/Drafts/Notes]].\n")
    old(aaron, "Blog Posts/Drafts/Notes.md")
    old(aaron, "Blog Posts/Drafts/cover.png", b"\x89PNG")
    old(aaron, "_Templates/daily.md", b"# {{date}}\n")
    old(aaron, "Daily/2026-11-10.md", b"Tuesday\n")
    old(aaron, "Dreams/Dreams 2026-11-10.md", b"A boat.\n")
    camping = services.create_list(aaron, "Camping")
    camping = services.edit_list(aaron, camping.file.id, [{"op": "add", "text": "Tent", "note": "Camping/Tent"}])
    old(aaron, "Camping/Tent.md")
    Folder.objects.filter(name="Camping").update(notes_for=camping.file)
    home = sharing.create_folder(aaron, "Household", usernames=["avery"])
    chores = editing.create_note(aaron, "Shared/aaron/Household/Chores", "x\n").file
    # An item-notes folder inside a shared one is converted too.
    groceries = services.create_list(aaron, "Groceries", folder=home)
    old_notes = Folder.objects.create(owner=aaron, parent=home, name="Groceries", notes_for=groceries.file)
    milk = notes.create_file(aaron, old_notes, "Milk.md", b"Oat.\n", author=aaron, ops=[])
    return {"plan": plan, "camping": camping.file, "chores": chores, "milk": milk, "groceries": groceries.file}


def test_the_preview_writes_nothing(aaron, vault):
    out = io.StringIO()
    call_command("flatten_folders", stdout=out)
    text = out.getvalue()
    assert "keep shared folder Household" in text
    assert "#blog-posts/drafts: 3 files" in text and "#template: 1 file" in text and "#dreams: 1 file" in text
    assert "#daily" not in text and "2 item notes get a list: line" in text
    assert "Preview, nothing written." in text
    assert Folder.objects.filter(name="Blog Posts").exists() and vault["plan"].revision == 1


def test_apply_empties_every_unshared_folder(aaron, avery, vault):
    out = io.StringIO()
    call_command("flatten_folders", "--owner", "aaron", "--apply", "--files", stdout=out)
    assert "moved Blog Posts/Drafts/Plan.md -> Plan.md (#blog-posts/drafts)" in out.getvalue()

    # Only the shared folder is left, without its old item-notes folder.
    assert list(Folder.objects.values_list("name", flat=True)) == ["Household"]
    assert text_of(vault["plan"]) == (
        "---\ntitle: Plan\ntags:\n  - blog-posts/drafts\n---\nSee [[Blog Posts/Drafts/Notes]].\n"
    )
    # The link still finds Notes.md by name.
    assert vault["plan"].links_out.get().target.name == "Notes.md"
    assert tags.stored(File.objects.get(name="cover.png")) == ["blog-posts/drafts"]
    template = File.objects.get(name="daily.md")
    assert text_of(template) == "---\ntags:\n  - template\n---\n# {{date}}\n"
    assert template.folder is None and daily.templates(aaron) == ["daily"]
    assert text_of(File.objects.get(name="2026-11-10.md")) == "Tuesday\n"

    tent = File.objects.get(name="Tent.md")
    assert text_of(tent) == '---\nlist: "[[Camping]]"\n---\nx\n' and tent.item_list_id == vault["camping"].id
    milk = vault["milk"]
    assert text_of(milk) == '---\nlist: "[[Groceries]]"\n---\nOat.\n' and milk.folder is None
    assert permissions.can_read(avery, milk)  # through the list, in the shared folder

    vault["chores"].refresh_from_db()
    assert vault["chores"].folder.name == "Household" and vault["chores"].revision == 1

    # Running it again changes nothing.
    again = io.StringIO()
    call_command("flatten_folders", "--apply", stdout=again)
    assert again.getvalue() == ""
