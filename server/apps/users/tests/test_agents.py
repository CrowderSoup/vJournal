import pytest
from django.core.exceptions import ValidationError

from apps.users.agents import agents_of, create_agent
from apps.users.models import User


@pytest.fixture
def aaron(db):
    return User.objects.create_user("aaron")


def test_create_agent(aaron):
    agent, raw = create_agent(parent=aaron, name="vHub")
    assert agent.is_agent and agent.parent == aaron and agent.principal == aaron
    assert agent.username == "aaron+vhub" and agent.first_name == "vHub"
    assert not agent.has_usable_password()
    assert raw.startswith("vjt_")
    second, _ = create_agent(parent=aaron, name="vHub")
    assert second.username == "aaron+vhub-2"
    assert list(agents_of(aaron)) == [agent, second]


def test_no_agents_of_agents_and_names_required(aaron):
    agent, _ = create_agent(parent=aaron, name="vHub")
    with pytest.raises(ValidationError):
        create_agent(parent=agent, name="Sub")
    with pytest.raises(ValidationError):
        create_agent(parent=aaron, name="  ")


def test_agents_page(client, aaron):
    client.force_login(aaron)
    resp = client.post("/agents/", {"op": "create", "name": "vHub"})
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "It isn&#x27;t shown again" in html or "isn't shown again" in html
    assert 'value="vjt_' in html
    agent = agents_of(aaron).get()
    resp = client.post("/agents/", {"op": "reissue", "agent": agent.pk})
    assert 'value="vjt_' in resp.content.decode()
    client.post("/agents/", {"op": "delete", "agent": agent.pk})
    assert not agents_of(aaron).exists()


def test_cant_touch_someone_elses_agent(client, aaron):
    other = User.objects.create_user("avery")
    agent, _ = create_agent(parent=other, name="Theirs")
    client.force_login(aaron)
    assert client.post("/agents/", {"op": "delete", "agent": agent.pk}).status_code == 404
    assert User.objects.filter(pk=agent.pk).exists()


def test_rename_agent(client, aaron):
    agent, raw = create_agent(parent=aaron, name="Brush:")
    client.force_login(aaron)
    resp = client.post("/agents/", {"op": "rename", "agent": agent.pk, "name": "  Brush "})
    assert resp.status_code == 200
    agent.refresh_from_db()
    assert agent.first_name == "Brush" and agent.username == "aaron+brush"
    assert agent.api_tokens.count() == 1

    resp = client.post("/agents/", {"op": "rename", "agent": agent.pk, "name": " "})
    assert "Give the agent a name." in resp.content.decode()
    agent.refresh_from_db()
    assert agent.first_name == "Brush"


def test_cant_rename_someone_elses_agent(client, aaron):
    other = User.objects.create_user("avery")
    agent, _ = create_agent(parent=other, name="Theirs")
    client.force_login(aaron)
    assert client.post("/agents/", {"op": "rename", "agent": agent.pk, "name": "Mine"}).status_code == 404
    agent.refresh_from_db()
    assert agent.first_name == "Theirs"
