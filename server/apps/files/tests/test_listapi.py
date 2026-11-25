"""The lists API (apps/files/listapi.py) and agents' access through it."""

import pytest
from django.core.exceptions import PermissionDenied

from apps.files import services, sharing
from apps.users.agents import create_agent, reissue_token
from apps.users.models import ApiToken, User


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


@pytest.fixture
def avery(db):
    return User.objects.create_user("avery")


@pytest.fixture
def groceries(aaron):
    state = services.create_list(aaron, "Groceries")
    return services.edit_list(aaron, state.file.id, [{"op": "add", "text": "Milk"}, {"op": "add", "text": "Eggs"}])


@pytest.fixture
def costco(avery, aaron):
    state = services.create_list(avery, "Costco")
    services.edit_list(avery, state.file.id, [{"op": "add", "text": "Paper towels"}])
    sharing.share(avery, state.file, "aaron", "edit")
    return state.file


@pytest.fixture
def agent(aaron):
    return create_agent(parent=aaron, name="vHub")


def auth(raw):
    return {"HTTP_AUTHORIZATION": f"Bearer {raw}"}


def test_needs_a_token(client, db):
    resp = client.get("/api/v1/lists")
    assert resp.status_code == 401
    assert resp["WWW-Authenticate"] == "Bearer"
    assert client.get("/api/v1/lists", **auth("vjt_nope")).status_code == 401


def test_lists_are_the_parents(client, agent, groceries, costco, avery):
    services.create_list(avery, "Avery's own")
    _, raw = agent
    resp = client.get("/api/v1/lists", **auth(raw))
    assert resp.status_code == 200
    got = {entry["path"]: entry["role"] for entry in resp.json()["lists"]}
    # The agent's parent owns Groceries, but an agent is never an owner.
    assert got == {"Groceries.list": "edit", "Shared/avery/Costco.list": "edit"}
    assert resp["Cache-Control"] == "private, no-store"


def test_read_a_list(client, agent, costco):
    _, raw = agent
    resp = client.get(f"/api/v1/lists/{costco.id}", **auth(raw))
    data = resp.json()
    assert data["path"] == "Shared/avery/Costco.list"
    assert data["can_edit"] is True
    assert [i["text"] for i in data["items"]] == ["Paper towels"]


def test_add_and_uncheck_as_the_agent(client, agent, costco):
    agent_user, raw = agent
    state = services.get_list(agent_user, costco.id)
    item = state.doc.items[0].id
    services.edit_list(agent_user.parent, costco.id, [{"op": "check", "id": item}])

    resp = client.post(
        f"/api/v1/lists/{costco.id}/ops",
        {"ops": [{"op": "uncheck", "id": item}, {"op": "add", "text": "Coffee"}]},
        content_type="application/json",
        **auth(raw),
    )
    assert resp.status_code == 200, resp.content
    data = resp.json()
    assert data["changed"] is True
    assert [(i["text"], i["checked"]) for i in data["items"]] == [("Paper towels", False), ("Coffee", False)]
    assert data["results"][1]["id"]
    # The revision is the agent's, not Aaron's.
    assert costco.revisions.order_by("-number").first().author == agent_user


def test_conflict_and_bad_requests(client, agent, groceries):
    _, raw = agent
    url = f"/api/v1/lists/{groceries.file.id}/ops"
    resp = client.post(url, {"ops": [{"op": "add", "text": "x"}], "base_revision": 1}, content_type="application/json", **auth(raw))
    assert resp.status_code == 409
    assert resp.json()["error"]["revision"] == groceries.file.revision
    assert client.post(url, "nope", content_type="application/json", **auth(raw)).status_code == 400
    assert client.post(url, {"ops": "add"}, content_type="application/json", **auth(raw)).status_code == 400
    resp = client.post(url, {"ops": [{"op": "explode"}]}, content_type="application/json", **auth(raw))
    assert resp.status_code == 400
    resp = client.post(url, {"ops": [{"op": "check", "id": "zzzzzz"}]}, content_type="application/json", **auth(raw))
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "item_not_found"


def test_someone_elses_list_is_not_found(client, agent, avery):
    theirs = services.create_list(avery, "Private").file
    _, raw = agent
    assert client.get(f"/api/v1/lists/{theirs.id}", **auth(raw)).status_code == 404
    resp = client.post(
        f"/api/v1/lists/{theirs.id}/ops", {"ops": [{"op": "add", "text": "x"}]}, content_type="application/json", **auth(raw)
    )
    assert resp.status_code == 404


def test_read_only_share_is_403(client, agent, avery):
    shared = services.create_list(avery, "Look only").file
    sharing.share(avery, shared, "aaron", "read")
    _, raw = agent
    resp = client.post(
        f"/api/v1/lists/{shared.id}/ops", {"ops": [{"op": "add", "text": "x"}]}, content_type="application/json", **auth(raw)
    )
    assert resp.status_code == 403


def test_agent_is_never_an_owner(agent, groceries):
    agent_user, _ = agent
    with pytest.raises(PermissionDenied):
        services.delete_list(agent_user, groceries.file.id)
    with pytest.raises(PermissionDenied):
        sharing.share(agent_user, groceries.file, "avery", "edit")


def test_nothing_is_shared_with_an_agent(aaron, agent, groceries):
    agent_user, _ = agent
    with pytest.raises(sharing.UnknownUser):
        sharing.share(aaron, groceries.file, agent_user.username, "edit")


def test_new_token_revokes_the_old(client, agent, groceries):
    agent_user, raw = agent
    new = reissue_token(agent_user)
    assert client.get("/api/v1/lists", **auth(raw)).status_code == 401
    assert client.get("/api/v1/lists", **auth(new)).status_code == 200
    assert ApiToken.objects.get(user=agent_user).last_used_at is not None


def test_deactivated_parent_stops_the_agent(client, agent, aaron):
    _, raw = agent
    aaron.is_active = False
    aaron.save()
    assert client.get("/api/v1/lists", **auth(raw)).status_code == 401
