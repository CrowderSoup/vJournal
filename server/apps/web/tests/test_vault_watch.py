"""push_vault.py --watch, with the server stubbed out: when it syncs."""

import threading
import time

import pytest

from .test_vault_api import push_vault, write

REAL_CLOCK = time.monotonic


@pytest.fixture
def fake(monkeypatch):
    calls = {"sync": [], "wait": []}
    state = {"changed": threading.Event(), "fail": 0}

    def sync(root, url, token, **kwargs):
        if state["fail"]:
            state["fail"] -= 1
            raise push_vault.ServerError("vJournal said 502: bad gateway")
        calls["sync"].append(kwargs.get("quiet"))
        return {"cursor": str(len(calls["sync"]))}

    def get(url, token, *, timeout):
        calls["wait"].append(url)
        if state["changed"].wait(0.2):
            state["changed"].clear()
            return {"changed": True, "cursor": "x"}
        return {"changed": False, "cursor": "x"}

    monkeypatch.setattr(push_vault, "sync", sync)
    monkeypatch.setattr(push_vault, "get", get)
    return calls, state


def run(root, **kwargs):
    watcher = push_vault.Watcher(
        root, "https://vj.test", "vj_x", max_trash=25, verbose=False, poll=0.05, quiet_for=0.3, **kwargs
    )
    thread = threading.Thread(target=watcher.run, daemon=True)
    thread.start()
    return watcher


def until(condition, timeout=5):
    deadline = REAL_CLOCK() + timeout
    while REAL_CLOCK() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


def test_syncs_at_start_then_after_a_local_change_settles(tmp_path, fake):
    calls, _ = fake
    write(tmp_path, "Home.md", b"one")
    watcher = run(tmp_path)
    assert until(lambda: len(calls["sync"]) == 1)
    assert calls["sync"] == [False]  # the first run reports even when quiet
    write(tmp_path, "Home.md", b"one two")
    time.sleep(0.1)
    assert len(calls["sync"]) == 1  # still settling
    assert until(lambda: len(calls["sync"]) == 2)
    time.sleep(0.5)
    assert len(calls["sync"]) == 2  # nothing more without a change
    watcher.stop.set()


def test_ignores_dot_folders_and_lists(tmp_path, fake):
    calls, _ = fake
    watcher = run(tmp_path)
    assert until(lambda: len(calls["sync"]) == 1)
    write(tmp_path, ".obsidian/workspace.json", b"{}")
    write(tmp_path, "Groceries.list", b"x")
    time.sleep(0.6)
    assert len(calls["sync"]) == 1
    watcher.stop.set()


def test_a_change_in_vjournal_syncs_from_the_new_cursor(tmp_path, fake):
    calls, state = fake
    watcher = run(tmp_path)
    assert until(lambda: len(calls["sync"]) == 1 and calls["wait"])
    assert "cursor=1" in calls["wait"][-1]
    state["changed"].set()
    assert until(lambda: len(calls["sync"]) == 2)
    assert until(lambda: "cursor=2" in calls["wait"][-1])
    watcher.stop.set()


def test_failures_back_off_and_recover(tmp_path, fake, monkeypatch):
    calls, state = fake
    state["fail"] = 1
    monkeypatch.setattr(push_vault.time, "monotonic", _fast_clock())
    watcher = run(tmp_path)
    assert until(lambda: len(calls["sync"]) == 1)  # retried after the failure
    watcher.stop.set()


def test_the_timer_syncs_anyway(tmp_path, fake):
    calls, _ = fake
    watcher = run(tmp_path, every=0.3)
    assert until(lambda: len(calls["sync"]) >= 3)
    watcher.stop.set()


def _fast_clock():
    """time.monotonic at 100x, so a 20s backoff passes in 0.2s."""
    start = REAL_CLOCK()
    return lambda: start + (REAL_CLOCK() - start) * 100
