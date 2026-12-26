import pytest
from oauth2_provider.models import AccessToken
from django.conf import settings

from apps.files import notes, services, sharing
from apps.files.models import File, Folder
from apps.users.models import User

from .conftest import McpClient, McpError, get, oauth_token

TOOLS = {
    "list_files", "get_list", "create_list", "add_items", "add_sections", "update_section", "check_item", "uncheck_item", "update_item",
    "remove_item", "clear_checked", "delete_list", "restore_list", "share", "unshare", "list_shared",
    "create_shared_folder", "search", "read_note", "backlinks", "create_note", "append_to_note",
    "append_to_daily", "update_note", "move_note", "delete_note", "restore_note", "list_templates",
    "note_for_item", "export_notes", "tag_file", "remember", "recall", "forget",
    "list_collections", "get_collection", "create_collection", "update_collection",
    "delete_collection", "share_collection", "unshare_collection",
    "list_unfiled",
    "add_to_collection",
    "remove_from_collection",
    "drop_collection_prefix",
}


@pytest.fixture
def aaron(transactional_db):
    return User.objects.create_user("aaron")


@pytest.fixture
def avery(transactional_db):
    return User.objects.create_user("avery")


# --- discovery and auth --------------------------------------------------------


def test_metadata_points_clients_at_our_oauth_server(transactional_db):
    resource = get("/.well-known/oauth-protected-resource/mcp").json()
    assert resource["resource"] == "http://testserver/mcp"
    assert resource["authorization_servers"] == ["http://testserver/o"]
    issuer = get("/.well-known/oauth-authorization-server/o").json()
    assert issuer["issuer"] == "http://testserver/o"
    assert issuer["registration_endpoint"].endswith("/o/register/")
    assert "S256" in issuer["code_challenge_methods_supported"]


def test_no_token_gets_a_401_pointing_at_the_metadata(transactional_db):
    resp = McpClient(None).raw("tools/list")
    assert resp.status_code == 401
    assert 'resource_metadata="http://testserver/.well-known/oauth-protected-resource/mcp"' in resp.headers[
        "www-authenticate"
    ]


def test_garbage_and_revoked_tokens_are_refused(aaron, connect):
    assert McpClient("not-a-token").raw("tools/list").status_code == 401
    client = connect(aaron)
    assert client.raw("tools/list").status_code == 200
    AccessToken.objects.all().delete()
    assert client.raw("tools/list").status_code == 401


def test_tokens_for_another_resource_are_refused(aaron):
    token = oauth_token(aaron, resource="https://elsewhere.example/mcp")
    assert McpClient(token).raw("tools/list").status_code == 401


def test_a_deactivated_person_loses_access(aaron, connect):
    client = connect(aaron)
    aaron.is_active = False
    aaron.save()
    assert client.raw("tools/list").status_code == 401


def test_tokens_are_stored_hashed(aaron, connect):
    connect(aaron)
    # The MCP token, and the client-management token registration hands back.
    assert sorted(AccessToken.objects.values_list("scope", "token")) == [
        ("oauth2_provider:registration", ""),
        ("vjournal", ""),
    ]


def test_the_registration_token_cant_call_tools(transactional_db):
    import json

    from django.test import Client

    reg = Client().post(
        "/o/register/",
        data=json.dumps({"redirect_uris": ["https://claude.ai/cb"], "token_endpoint_auth_method": "none"}),
        content_type="application/json",
    )
    assert McpClient(reg.json()["registration_access_token"]).raw("tools/list").status_code == 401


def test_all_the_tools_are_there(aaron, connect):
    tools = connect(aaron).raw("tools/list").json()["result"]["tools"]
    assert {t["name"] for t in tools} == TOOLS
    by_name = {t["name"]: t for t in tools}
    assert by_name["get_list"]["annotations"]["readOnlyHint"] is True
    assert by_name["recall"]["annotations"]["readOnlyHint"] is True
    assert by_name["clear_checked"]["annotations"]["destructiveHint"] is True
    assert by_name["delete_list"]["annotations"]["destructiveHint"] is True
    assert by_name["forget"]["annotations"]["destructiveHint"] is True
    assert "user" not in by_name["add_items"]["inputSchema"]["properties"]


# --- lists ----------------------------------------------------------------------


def test_create_add_check_and_read_a_list(aaron, connect):
    mcp = connect(aaron)
    made = mcp.call("create_list", title="Groceries", items=["Bananas", "Milk"])
    assert made["path"] == "Groceries.list" and made["revision"] == 2
    milk = next(i for i in made["items"] if i["text"] == "Milk")

    checked = mcp.call("check_item", list="Groceries", item_id=milk["id"], base_revision=2)
    assert checked["revision"] == 3 and checked["changed"] is True

    again = mcp.call("check_item", list="Groceries", item_id=milk["id"])
    assert again["changed"] is False and again["revision"] == 3

    read = mcp.call("get_list", list="Groceries.list")
    assert [(i["text"], i["checked"]) for i in read["items"]] == [("Bananas", False), ("Milk", True)]
    assert read["revision"] == 3


def test_a_note_on_an_item(aaron, avery, connect):
    made = connect(aaron).call("create_list", title="Gifts", items=["Sweater for Sam"])
    sharing.share(aaron, File.objects.get(pk=made["id"]), "avery", "edit")
    mcp = connect(avery)
    sweater = made["items"][0]["id"]
    note = mcp.call("note_for_item", list="Shared/aaron/Gifts", item_id=sweater)
    assert note == {"id": note["id"], "path": "Shared/aaron/Sweater for Sam.md", "created": True}
    mcp.call("append_to_note", note=note["path"], text="Size M, not wool.")
    assert mcp.call("note_for_item", list="Shared/aaron/Gifts", item_id=sweater)["created"] is False
    item = mcp.call("get_list", list="Shared/aaron/Gifts")["items"][0]
    assert item["note"] == note["path"]
    assert "Size M" in mcp.call("read_note", note=item["note"])["text"]
    assert connect(aaron).call("get_list", list="Gifts")["items"][0]["note"] == "Sweater for Sam.md"


def test_sections_moves_renames_and_removal(aaron, connect):
    mcp = connect(aaron)
    mcp.call("create_list", title="Store")
    added = mcp.call("add_items", list="Store", items=["Spinach", "Cheese"], section="Produce")
    spinach, cheese = added["results"][0]["id"], added["results"][1]["id"]
    mcp.call("update_item", list="Store", item_id=cheese, move=True, section="Dairy")
    mcp.call("update_item", list="Store", item_id=spinach, text="Baby spinach")
    mcp.call("check_item", list="Store", item_id=spinach)
    cleared = mcp.call("clear_checked", list="Store")
    assert [(i["text"], i["section"]) for i in cleared["items"]] == [("Cheese", "Dairy")]
    removed = mcp.call("remove_item", list="Store", item_id=cheese)
    assert removed["items"] == []


def test_a_stale_base_revision_is_a_clear_conflict(aaron, connect):
    mcp = connect(aaron)
    made = mcp.call("create_list", title="Groceries", items=["Milk"])
    item = made["items"][0]["id"]
    mcp.call("check_item", list="Groceries", item_id=item)  # someone else's edit
    with pytest.raises(McpError, match="now at revision 3.*get_list"):
        mcp.call("remove_item", list="Groceries", item_id=item, base_revision=2)
    assert len(mcp.call("get_list", list="Groceries")["items"]) == 1


def test_errors_are_messages_an_agent_can_act_on(aaron, connect):
    mcp = connect(aaron)
    mcp.call("create_list", title="Groceries")
    with pytest.raises(McpError, match="list_files"):
        mcp.call("get_list", list="Nope")
    with pytest.raises(McpError, match="No item with id 'zzz'"):
        mcp.call("check_item", list="Groceries", item_id="zzz")
    with pytest.raises(McpError, match="line break"):
        mcp.call("add_items", list="Groceries", items=["two\nlines"])
    with pytest.raises(McpError, match="sign in once"):
        mcp.call("share", path="Groceries", username="nobody")


def test_a_failed_batch_changes_nothing(aaron, connect):
    mcp = connect(aaron)
    mcp.call("create_list", title="Groceries")
    with pytest.raises(McpError):
        mcp.call("add_items", list="Groceries", items=["Fine", ""])
    assert mcp.call("get_list", list="Groceries")["revision"] == 1


# --- sharing -------------------------------------------------------------------


def test_sharing_through_the_tools(aaron, avery, connect):
    mine, theirs = connect(aaron), connect(avery)
    made = mine.call("create_shared_folder", name="Household", usernames=["avery"])
    assert made == {"path": "Shared/aaron/Household", "shares": [{"username": "avery", "role": "edit"}]}
    mine.call("create_list", title="Groceries", folder="Shared/aaron/Household", items=["Milk"])

    seen = theirs.call("list_files")["files"]
    assert [(f["path"], f["role"], f["owner"]) for f in seen] == [
        ("Shared/aaron/Household/Groceries.list", "edit", "aaron")
    ]
    milk = theirs.call("get_list", list="Shared/aaron/Household/Groceries")["items"][0]["id"]
    done = theirs.call("check_item", list="Shared/aaron/Household/Groceries", item_id=milk)
    assert done["path"] == "Shared/aaron/Household/Groceries.list"
    assert mine.call("get_list", list="Groceries")["items"][0]["checked"] is True

    # avery can add a list to the shared folder; aaron owns it
    theirs.call("create_list", title="Costco", folder="Shared/aaron/Household")
    assert "Shared/aaron/Household/Costco.list" in [f["path"] for f in mine.call("list_files")["files"]]

    assert mine.call("list_shared", path="Shared/aaron/Household")["shares"] == [{"username": "avery", "role": "edit"}]
    assert [f["path"] for f in theirs.call("list_shared")["files"]] == [
        "Shared/aaron/Household/Costco.list",
        "Shared/aaron/Household/Groceries.list",
    ]

    mine.call("unshare", path="Shared/aaron/Household", username="avery")
    assert theirs.call("list_files")["files"] == []
    with pytest.raises(McpError):
        theirs.call("get_list", list="Shared/aaron/Household/Groceries")
    # Nobody shares the folder now, so it's gone and its lists are aaron's own.
    assert [f["path"] for f in mine.call("list_files")["files"]] == ["Costco.list", "Groceries.list"]


def test_read_only_shares_hold_through_the_tools(aaron, avery, connect):
    groceries = services.create_list(aaron, "Groceries")
    services.edit_list(aaron, groceries.file.id, [{"op": "add", "text": "Milk"}])
    sharing.share(aaron, groceries.file, "avery", "read")
    theirs = connect(avery)
    item = theirs.call("get_list", list="Shared/aaron/Groceries")["items"][0]["id"]
    with pytest.raises(McpError, match="read this list but not edit"):
        theirs.call("check_item", list="Shared/aaron/Groceries", item_id=item)
    with pytest.raises(McpError, match="only the owner"):
        theirs.call("share", path="Shared/aaron/Groceries", username="aaron", role="read")


def test_a_create_shared_folder_that_fails_creates_nothing(aaron, avery, connect):
    mine = connect(aaron)
    with pytest.raises(McpError, match="sign in once"):
        mine.call("create_shared_folder", name="Household", usernames=["nobody"])
    with pytest.raises(McpError, match="only for sharing"):
        mine.call("create_shared_folder", name="Household")
    assert not Folder.objects.exists()
    made = mine.call("create_shared_folder", name="Household", usernames=["avery"])
    assert made["path"] == "Shared/aaron/Household"
    sub = mine.call("create_shared_folder", name="Kitchen", parent="Shared/aaron/Household")
    assert sub == {"path": "Shared/aaron/Household/Kitchen", "shares": []}


def test_delete_list_hides_it_from_everyone_it_was_shared_with(aaron, avery, connect):
    mine, theirs = connect(aaron), connect(avery)
    made = mine.call("create_list", title="Groceries", items=["Milk"])
    mine.call("share", path="Groceries", username="avery", role="edit")
    assert theirs.call("get_list", list="Shared/aaron/Groceries")["id"] == made["id"]

    with pytest.raises(McpError, match="only the owner"):
        theirs.call("delete_list", list="Shared/aaron/Groceries")
    assert mine.call("get_list", list="Groceries")["revision"] == made["revision"]

    deleted = mine.call("delete_list", list="Groceries")
    assert deleted["id"] == made["id"] and deleted["path"] == "Groceries.list"
    assert mine.call("list_files")["files"] == []
    with pytest.raises(McpError, match="Nothing there"):
        mine.call("get_list", list="Groceries")
    with pytest.raises(McpError, match="Nothing there"):
        theirs.call("get_list", list="Shared/aaron/Groceries")


def test_restore_list_brings_back_shares_and_history(aaron, avery, connect):
    mine, theirs = connect(aaron), connect(avery)
    made = mine.call("create_list", title="Groceries", items=["Milk"])
    mine.call("share", path="Groceries", username="avery", role="edit")
    mine.call("delete_list", list="Groceries")

    assert mine.call("list_files")["files"] == []
    assert theirs.call("list_files")["files"] == []
    assert mine.call("list_shared")["files"] == []
    assert theirs.call("list_shared")["files"] == []
    with pytest.raises(McpError, match="Nothing there"):
        mine.call("list_shared", path="Groceries")
    for client, ref in (
        (mine, "Groceries"),
        (mine, made["id"]),
        (theirs, "Shared/aaron/Groceries"),
        (theirs, made["id"]),
    ):
        with pytest.raises(McpError, match="Nothing there"):
            client.call("get_list", list=ref)

    with pytest.raises(McpError, match="only the owner"):
        theirs.call("restore_list", list="Shared/aaron/Groceries")
    with pytest.raises(McpError, match="only the owner"):
        theirs.call("restore_list", list=made["id"])
    stranger = connect(User.objects.create_user("rosa"))
    with pytest.raises(McpError, match="Nothing there"):
        stranger.call("restore_list", list="Shared/aaron/Groceries")
    with pytest.raises(McpError, match="Nothing there"):
        stranger.call("restore_list", list=made["id"])

    restored = mine.call("restore_list", list="Groceries")
    assert restored["id"] == made["id"] and restored["revision"] == made["revision"]
    assert [i["text"] for i in restored["items"]] == ["Milk"]
    item = restored["items"][0]["id"]
    checked = theirs.call("check_item", list="Shared/aaron/Groceries", item_id=item)
    assert checked["revision"] == made["revision"] + 1
    assert checked["items"][0]["checked"] is True


def test_someone_elses_private_list_is_invisible(aaron, avery, connect):
    services.create_list(aaron, "Gifts for Avery")
    theirs = connect(avery)
    with pytest.raises(McpError, match="Nothing there"):
        theirs.call("get_list", list="Shared/aaron/Gifts for Avery")


# --- notes ----------------------------------------------------------------------


def test_search_finds_your_notes_and_not_anyone_elses(aaron, avery, connect):
    notes.create_file(aaron, None, "Plan.md", b"# Plan\n#project\n", author=aaron, ops=[{"op": "import"}])
    notes.create_file(aaron, None, "Diary.md", b"Dear diary.\n", author=aaron, ops=[{"op": "import"}])
    notes.create_file(avery, None, "Secret plan.md", b"#project\n", author=avery, ops=[{"op": "import"}])
    services.create_list(aaron, "Groceries")

    mine = connect(aaron)
    results = mine.call("search", tags=["project"])["results"]
    assert [(r["path"], r["title"], r["tags"], r["role"]) for r in results] == [
        ("Plan.md", "Plan", ["project"], "owner")
    ]
    assert {r["path"] for r in mine.call("search")["results"]} == {"Plan.md", "Diary.md"}
    assert [r["path"] for r in connect(avery).call("search", tags=["project"])["results"]] == ["Secret plan.md"]
    # Notes stay out of list_files, which is for lists.
    assert [f["path"] for f in mine.call("list_files")["files"]] == ["Groceries.list"]


def test_read_a_note_follow_its_links_and_see_backlinks(aaron, avery, connect):
    notes.create_file(aaron, None, "Home.md", b"# Home\nStart at [[Plan]].\n", author=aaron, ops=[{"op": "import"}])
    notes.create_file(aaron, None, "Plan.md", b"# Plan\nBack [[Home]].\n", author=aaron, ops=[{"op": "import"}])
    notes.resolve_links(aaron)

    mine = connect(aaron)
    home = mine.call("read_note", note="[[Home]]")
    assert home["text"] == "# Home\nStart at [[Plan]].\n"
    (link,) = home["links"]
    plan = mine.call("read_note", note=link["path"])
    assert plan["path"] == "Plan.md"
    back = mine.call("backlinks", note="Plan")["backlinks"]
    assert [(b["path"], b["links"][0]["context"]) for b in back] == [("Home.md", "Start at [[Plan]].")]

    with pytest.raises(McpError, match="search to find notes"):
        connect(avery).call("read_note", note="Shared/aaron/Home")


def test_the_consent_page_says_who_its_acting_as(aaron, transactional_db):
    from django.test import Client

    from .conftest import REDIRECT_URI

    import json

    browser = Client()
    reg = browser.post(
        "/o/register/",
        data=json.dumps({"client_name": "Claude", "redirect_uris": [REDIRECT_URI], "token_endpoint_auth_method": "none"}),
        content_type="application/json",
    ).json()
    browser.force_login(aaron)
    page = browser.get(
        "/o/authorize/",
        {
            "response_type": "code",
            "client_id": reg["client_id"],
            "redirect_uri": REDIRECT_URI,
            "scope": "vjournal",
            "code_challenge": "x" * 43,
            "code_challenge_method": "S256",
        },
    ).content.decode()
    assert "Connect Claude to vJournal?" in page
    assert "act as <strong>aaron</strong>" in page
    assert "Read and edit your vJournal lists, and share them" in page


def test_consent_needs_a_signed_in_person(transactional_db):
    from django.test import Client

    resp = Client().get("/o/authorize/", {"response_type": "code", "client_id": "x"})
    assert resp.status_code == 302 and resp["Location"].startswith("/login/?next=")


def test_healthz_answers_whatever_the_host(transactional_db):
    """kamal-proxy's probe may not send an allowed Host; it still gets a 200."""
    resp = get("/healthz")
    assert (resp.status_code, resp.text) == (200, "ok")


# --- writing notes --------------------------------------------------------------


def test_create_read_update_a_note(aaron, connect):
    mcp = connect(aaron)
    made = mcp.call("create_note", path="Garden", text="# Garden\n")
    assert (made["path"], made["revision"]) == ("Garden.md", 1)
    with pytest.raises(McpError, match="tag it #projects"):
        mcp.call("create_note", path="Projects/Garden 2", text="")

    read = mcp.call("read_note", note="Garden")
    assert read["revision"] == 1
    updated = mcp.call("update_note", note="Garden", text="# Garden\nTomatoes. #plants\n", base_revision=1)
    assert updated["revision"] == 2
    assert mcp.call("read_note", note="Garden.md")["tags"] == ["plants"]

    with pytest.raises(McpError, match="now at revision 2.*read_note"):
        mcp.call("update_note", note="Garden", text="stale", base_revision=1)


def test_append_to_a_note_under_a_heading(aaron, connect):
    mcp = connect(aaron)
    mcp.call("create_note", path="Inbox", text="# Inbox\n## Ideas\n- one\n\n## Done\n")
    mcp.call("append_to_note", note="Inbox", text="- two", heading="Ideas")
    assert mcp.call("read_note", note="Inbox")["text"] == "# Inbox\n## Ideas\n- one\n- two\n\n## Done\n"


def test_append_to_daily_makes_it_from_the_template(aaron, connect, settings):
    settings.TIME_ZONE = "America/Denver"
    mcp = connect(aaron)
    mcp.call("create_note", path="daily", text="---\ntype: daily\ntags: [template]\n---\n# {{date:dddd [the] Do}}\n")
    first = mcp.call("append_to_daily", text="- coffee", date="2026-11-07")
    assert first["created"] is True and first["path"] == "2026-11-07.md"
    second = mcp.call("append_to_daily", text="Ran 3 miles.", heading="Run", date="2026-11-07")
    assert second["created"] is False
    text = mcp.call("read_note", note="2026-11-07")["text"]
    assert text == "---\ntype: daily\n---\n# Saturday the 7th\n- coffee\n\n## Run\nRan 3 miles.\n"
    with pytest.raises(McpError, match="2026-11-07"):
        mcp.call("append_to_daily", text="x", date="tomorrow")


def test_create_from_a_template(aaron, connect):
    mcp = connect(aaron)
    mcp.call("create_note", path="project", text="---\ntype: project\n---\n# {{title}}\n#template\n")
    assert mcp.call("list_templates") == {"templates": ["project"]}
    made = mcp.call("create_note", path="Shed", template="project", text="Build it.")
    assert mcp.call("read_note", note=made["id"])["text"] == "---\ntype: project\n---\n# Shed\nBuild it.\n"
    with pytest.raises(McpError, match="No template named 'nope'"):
        mcp.call("create_note", path="X", template="nope")


def test_move_delete_restore_a_note(aaron, connect):
    mcp = connect(aaron)
    mcp.call("create_note", path="Draft", text="x\n")
    assert mcp.call("move_note", note="Draft", new_path="Plan")["path"] == "Plan.md"
    assert mcp.call("delete_note", note="Plan")["path"] == "Plan.md"
    with pytest.raises(McpError, match="Nothing there"):
        mcp.call("read_note", note="Plan")
    assert mcp.call("restore_note", note="Plan")["path"] == "Plan.md"
    assert mcp.call("read_note", note="Plan")["text"] == "x\n"


def test_note_permissions_through_the_tools(aaron, avery, connect):
    mine = connect(aaron)
    mine.call("create_shared_folder", name="Trips", usernames=["avery"], role="read")
    mine.call("create_note", path="Shared/aaron/Trips/Japan", text="# Japan\n")
    theirs = connect(avery)
    with pytest.raises(McpError, match="read this note but not edit"):
        theirs.call("append_to_note", note="Shared/aaron/Trips/Japan", text="hi")
    with pytest.raises(McpError, match="add notes there"):
        theirs.call("create_note", path="Shared/aaron/Trips/Packing")
    mine.call("share", path="Shared/aaron/Trips", username="avery", role="edit")
    theirs.call("append_to_note", note="Shared/aaron/Trips/Japan", text="- passport")
    with pytest.raises(McpError, match="only the owner"):
        theirs.call("delete_note", note="Shared/aaron/Trips/Japan")
    assert mine.call("read_note", note="Japan")["text"] == "# Japan\n- passport\n"


def test_export_notes_gives_a_link_to_your_own_files(aaron, avery, connect):
    import io
    import zipfile

    from django.test import Client

    notes.create_file(aaron, None, "Plan.md", b"# Plan\n", author=aaron, ops=[{"op": "import"}])
    notes.create_file(avery, None, "Secret.md", b"# Secret\n", author=avery, ops=[{"op": "import"}])
    services.create_list(aaron, "Groceries")

    result = connect(aaron).call("export_notes")
    assert result["files"] == {"list": 1, "note": 1, "attachment": 0}
    assert result["expires_in_minutes"] == 60
    path = result["url"].removeprefix(settings.PUBLIC_URL)
    resp = Client().get(path)  # no session: the link is enough
    assert resp.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(b"".join(resp.streaming_content)))
    assert sorted(zf.namelist()) == ["Groceries.md", "Plan.md"]



def test_tag_file_tags_images_and_search_finds_them(aaron, connect):
    from apps.files import tags as file_tags

    pic = notes.create_file(aaron, None, "beach.jpg", b"\xff\xd8", author=aaron, ops=[{"op": "import"}])
    notes.create_file(aaron, None, "Trip.md", b"# Trip\n#travel\n![[beach.jpg]]\n", author=aaron, ops=[{"op": "import"}])
    notes.resolve_links(aaron)
    c = connect(aaron)
    result = c.call("tag_file", file="beach.jpg", add=["Summer", "#photos"])
    assert result == {"path": "beach.jpg", "tags": ["photos", "Summer"], "from_notes": ["travel"]}
    assert c.call("tag_file", file=str(pic.id), remove=["photos"])["tags"] == ["Summer"]
    assert file_tags.stored(pic) == ["Summer"]
    found = c.call("search", tags=["summer"])["results"]
    assert [(r["path"], r["kind"]) for r in found] == [("beach.jpg", "attachment")]
    with pytest.raises(McpError, match="A note's tags are in its text"):
        c.call("tag_file", file="Trip", add=["x"])
    lst = c.call("create_list", title="Packing", items=["Socks"])
    tagged_list = c.call("tag_file", file="Packing", add=["travel"])
    assert tagged_list == {"path": "Packing.list", "tags": ["travel"], "from_notes": []}


# --- agent memory ---------------------------------------------------------------


def test_remember_recall_and_forget_through_mcp(aaron, avery, connect):
    mine = connect(aaron)
    # Create a new memory note.
    made = mine.call("remember", topic="Coffee preferences", text="Light roast pour-over.", tags=["preferences"])
    assert made["created"] is True
    assert made["path"] == "Coffee preferences.md"
    assert made["tags"] == ["agent-memory", "preferences"]

    # Upsert by topic appends and keeps #agent-memory.
    updated = mine.call("remember", topic="Coffee preferences", text="Oat milk only.", heading="Milk")
    assert updated["created"] is False and updated["revision"] == 2

    # Any existing note can become a memory by tagging it via remember or manually.
    mine.call("create_note", path="Homelab", text="# Homelab\nRuns on a NUC.\n")
    promoted = mine.call("remember", topic="Homelab")
    assert promoted["created"] is False and promoted["tags"] == ["agent-memory"]
    mine.call("create_note", path="Manual", text="Tagged by hand #agent-memory/work\n")
    mine.call("create_note", path="Plain", text="Not a memory.\n")

    # Recall returns only #agent-memory notes with full text.
    recalled = mine.call("recall")["memories"]
    assert {m["path"] for m in recalled} == {"Coffee preferences.md", "Homelab.md", "Manual.md"}
    coffee = next(m for m in recalled if m["path"] == "Coffee preferences.md")
    assert "Light roast pour-over." in coffee["text"] and "Oat milk only." in coffee["text"]

    # Extra tags and query narrow recall.
    assert [m["path"] for m in mine.call("recall", tags=["preferences"])["memories"]] == ["Coffee preferences.md"]
    assert [m["path"] for m in mine.call("recall", query="Homelab")["memories"]] == ["Homelab.md"]

    # Replace with stale base_revision reports a conflict.
    with pytest.raises(McpError, match="now at revision 2"):
        mine.call("remember", topic="Coffee preferences", text="Stale", replace=True, base_revision=1)
    replaced = mine.call(
        "remember", topic="Coffee preferences", text="Espresso now.", replace=True, base_revision=2
    )
    assert replaced["revision"] == 3
    assert "Espresso now." in mine.call("recall", query="Coffee")["memories"][0]["text"]

    # Forget untags without deleting by default; delete=true soft-deletes.
    untagged = mine.call("forget", note="Homelab")
    assert untagged["deleted"] is False and untagged["changed"] is True
    assert "Runs on a NUC." in mine.call("read_note", note="Homelab")["text"]
    assert "Homelab.md" not in {m["path"] for m in mine.call("recall")["memories"]}

    deleted = mine.call("forget", note="Manual", delete=True)
    assert deleted["deleted"] is True
    with pytest.raises(McpError, match="Nothing there"):
        mine.call("read_note", note="Manual")

    # Private memories are invisible to others.
    assert connect(avery).call("recall")["memories"] == []
    with pytest.raises(McpError, match="Nothing there"):
        connect(avery).call("forget", note="Shared/aaron/Coffee preferences")


# --- collections ----------------------------------------------------------------


def test_collections_through_mcp(aaron, avery, connect):
    mine = connect(aaron)
    theirs = connect(avery)

    made = mine.call(
        "create_collection",
        tag="vfitness",
        name="vFitness",
        colour="teal",
        description="Specs and run records.",
        hide_prefix="vFitness - ",
    )
    assert made["name"] == "vFitness"
    assert made["tag_key"] == "vfitness"

    # Create notes and a list directly in the collection.
    n1 = mine.call("create_note", path="vFitness - spec-ops", text="Nightly import.", collection="vFitness", section="spec")
    assert "vfitness/spec" in mine.call("read_note", note=n1["path"])["tags"]
    n2 = mine.call("create_note", path="vFitness overview", text="Pulls from Strava.", collection="vfitness")
    lst = mine.call("create_list", title="Launch checklist", items=["Ship"], collection="vFitness")
    assert lst["title"] == "Launch checklist"

    # Pin overview note and fetch collection.
    mine.call("update_collection", collection="vFitness", overview_note="vFitness overview")
    got = mine.call("get_collection", collection="vFitness")
    assert got["overview"]["title"] == "vFitness overview"
    assert [s["key"] for s in got["sections"]] == ["spec"]
    assert [n["display_title"] for n in got["sections"][0]["notes"]] == ["spec-ops"]
    assert [l["title"] for l in got["lists"]] == ["Launch checklist"]

    # Search scoped to collection.
    hits = mine.call("search", collection="vFitness")["results"]
    assert {h["title"] for h in hits} == {"vFitness - spec-ops", "vFitness overview"}

    # Share collection with avery -> avery lists and reads it.
    shared = mine.call("share_collection", collection="vFitness", username="avery", role="read")
    assert len(shared["shares"]) == 1
    z_colls = theirs.call("list_collections")["collections"]
    assert [(c["name"], c["role"]) for c in z_colls] == [("vFitness", "read")]
    z_got = theirs.call("get_collection", collection="vFitness")
    assert len(z_got["sections"][0]["notes"]) == 1

    # Unshare & delete collection (leaves notes alive).
    mine.call("unshare_collection", collection="vFitness", username="avery")
    assert theirs.call("list_collections")["collections"] == []
    deleted = mine.call("delete_collection", collection="vFitness")
    assert deleted["deleted"] is True
    assert mine.call("list_collections")["collections"] == []
    assert "Nightly import." in mine.call("read_note", note="vFitness - spec-ops")["text"]


def test_inbox_and_filing_through_mcp(aaron, avery, connect):
    mine = connect(aaron)
    mine.call("create_collection", tag="vfitness", name="vFitness")
    mine.call("create_note", path="Plan A", text="A")
    mine.call("create_note", path="Plan B", text="B")
    mine.call("create_note", path="2026-12-01", text="Daily")
    mine.call("create_list", title="Checklist", items=["Ship"])

    unfiled = mine.call("list_unfiled")["items"]
    assert sorted(i["title"] for i in unfiled) == ["Checklist", "Plan A", "Plan B"]

    filed = mine.call("add_to_collection", files=["Plan A", "Checklist.list"], collection="vFitness", section="spec")
    assert [f["changed"] for f in filed["files"]] == [True, True]
    assert "vfitness/spec" in mine.call("read_note", note="Plan A")["tags"]
    assert [i["title"] for i in mine.call("list_unfiled")["items"]] == ["Plan B"]

    out = mine.call("remove_from_collection", files=["Plan A"], collection="vfitness")
    assert out["files"][0]["changed"] is True
    assert "vfitness/spec" not in mine.call("read_note", note="Plan A")["tags"]

    # Filing into a shared collection asks first.
    mine.call("share_collection", collection="vFitness", username="avery", role="read")
    with pytest.raises(McpError, match="confirm_share=True"):
        mine.call("add_to_collection", files=["Plan B"], collection="vFitness")
    assert "vfitness" not in mine.call("read_note", note="Plan B")["tags"]
    mine.call("add_to_collection", files=["Plan B"], collection="vFitness", confirm_share=True)
    assert "vfitness" in mine.call("read_note", note="Plan B")["tags"]


def test_share_confirmation_names_the_collection_that_shares(aaron, avery, connect):
    mine = connect(aaron)
    mine.call("create_collection", tag="vfitness", name="vFitness")
    mine.call("create_collection", tag="vfitness/ops", name="Ops runbooks")
    mine.call("share_collection", collection="Ops runbooks", username="avery", role="read")
    mine.call("create_note", path="Plan", text="P")
    with pytest.raises(McpError, match=r"Ops runbooks is shared with") as exc:
        mine.call("add_to_collection", files=["Plan"], collection="vFitness", section="ops")
    assert "vFitness is" not in str(exc.value)


def test_drop_collection_prefix_through_mcp(aaron, connect):
    mine = connect(aaron)
    mine.call("create_collection", tag="vfitness", name="vFitness", hide_prefix="vFitness - ")
    mine.call("create_note", path="vFitness - spec-ops", text="Ops", collection="vFitness", section="spec")
    mine.call("create_note", path="vFitness - code", text="Code", collection="vFitness")
    mine.call("create_note", path="code", text="taken")
    mine.call("create_note", path="Index", text="[[vFitness - spec-ops]]")

    preview = mine.call("drop_collection_prefix", collection="vFitness")
    assert preview["applied"] is False
    assert {(r["from"], r["to"], r.get("skipped", "")) for r in preview["renames"]} == {
        ("vFitness - code", "code", "you already have a note called code"),
        ("vFitness - spec-ops", "spec-ops", ""),
    }
    assert "vFitness - spec-ops" in mine.call("read_note", note="Index")["text"]

    done = mine.call("drop_collection_prefix", collection="vFitness", apply=True)
    assert done["applied"] is True and done["hide_prefix"] == "vFitness - "  # code was skipped
    assert mine.call("read_note", note="Index")["text"] == "[[spec-ops]]"
    assert mine.call("read_note", note="spec-ops")["text"].startswith("---")


def test_an_agent_cant_drop_a_collection_prefix(aaron, connect):
    from apps.users.agents import create_agent

    mine = connect(aaron)
    mine.call("create_collection", tag="vfitness", name="vFitness", hide_prefix="vFitness - ")
    mine.call("create_note", path="vFitness - spec", text="Spec", collection="vFitness")
    agent, _ = create_agent(parent=aaron, name="vHub")
    theirs = connect(agent)
    preview = theirs.call("drop_collection_prefix", collection="vFitness")
    assert [r["to"] for r in preview["renames"]] == ["spec"]
    with pytest.raises(McpError, match="owner"):
        theirs.call("drop_collection_prefix", collection="vFitness", apply=True)
    assert mine.call("read_note", note="vFitness - spec")["text"].endswith("Spec")
    assert mine.call("list_collections")["collections"][0]["hide_prefix"] == "vFitness - "
