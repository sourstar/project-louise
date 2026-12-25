"""A PAUSE A TOOL HOLDS IS A LEASE (app/store/node_state.py `lease_pause`).

2026-12-23, 22:56Z: the node hard-reset (a data fabric sync flood). München's chain of gates, a transient
unit, died with the boot, and the four collections it had paused stayed paused, waiting for an agent to
notice ("Louise survives a crash without an agent"). A tool's pause is now held while its holder renews it
and lapses on its own; an operator's pause stays what invariant 10 makes it."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from app.store import node_state


@pytest.fixture
def store(isolated_config, data_dir):
    yield


def test_a_lease_pauses_until_it_lapses_and_nothing_has_to_run_for_it(store, monkeypatch):
    node_state.lease_pause("wikipedia", "munchen-tekken", 60, by="test")
    assert "wikipedia" in node_state.paused_collections()
    later = time.time() + 61
    monkeypatch.setattr(time, "time", lambda: later)
    assert "wikipedia" not in node_state.paused_collections(), "a holder that stopped renewing frees it"
    assert node_state.pause_leases() == {}


def test_renewing_extends_it_and_says_one_line_in_the_history(store, monkeypatch):
    t = [1_000_000.0]
    monkeypatch.setattr(time, "time", lambda: t[0])
    node_state.lease_pause("wikidata", "chain", 60)
    t[0] += 50
    node_state.lease_pause("wikidata", "chain", 60)
    t[0] += 50
    assert "wikidata" in node_state.paused_collections(), "renewed at 50 s: held to 110 s"
    import json
    from contextlib import closing
    from app.store import db
    with closing(node_state.connect()) as c:
        hist = json.loads(db.get_control(c, node_state.PAUSED_HISTORY_KEY))
    assert len([h for h in hist if h["collection"] == "wikidata"]) == 1


def test_an_operators_pause_outlives_every_lease_and_a_release(store, monkeypatch):
    node_state.set_paused("pubmed", True, by="the operator")
    node_state.lease_pause("pubmed", "chain", 60)
    node_state.release_pause_lease("pubmed", "chain")
    assert "pubmed" in node_state.paused_collections()
    later = time.time() + 3600
    monkeypatch.setattr(time, "time", lambda: later)
    assert node_state.paused_collections() == {"pubmed"}, "the operator's pause survives as before"


def test_two_holders_each_keep_it_until_both_let_go(store):
    node_state.lease_pause("gutenberg", "a", 60)
    node_state.lease_pause("gutenberg", "b", 60)
    assert "gutenberg" in node_state.release_pause_lease("gutenberg", "a")
    assert "gutenberg" not in node_state.release_pause_lease("gutenberg", "b")


def test_a_resume_resumes_whatever_held_it(store):
    node_state.lease_pause("met", "chain", 600)
    node_state.set_paused("met", True, by="the operator")
    assert "met" not in node_state.set_paused("met", False, by="the operator")
    assert node_state.pause_leases() == {}


def test_who_holds_it_is_shown(store):
    node_state.lease_pause("louvre", "munchen-tekken2", 600, by="louise node pause louvre --lease")
    got = node_state.pause_of("louvre")
    assert got["leased_by"] == ["munchen-tekken2"] and got["until"] > time.time()
    assert "lease of munchen-tekken2" in got["by"]


def test_a_lease_names_its_holder_and_a_length(store):
    with pytest.raises(ValueError):
        node_state.lease_pause("x", "", 60)
    with pytest.raises(ValueError):
        node_state.lease_pause("x", "h", 0)


def test_the_command_takes_a_lease_and_a_holder_s_resume_ends_only_its_own(store, capsys):
    from app.surfaces import louise
    assert louise.cmd_node_pause(SimpleNamespace(collection="wikipedia", lease=120.0, holder="chain", wait=0,
                                                 acquire_only=False, seed_only=False)) == 0
    node_state.set_paused("wikidata", True, by="the operator")
    assert louise.cmd_node_resume(SimpleNamespace(collection="wikipedia", holder="chain")) == 0
    assert node_state.paused_collections() == {"wikidata"}
    assert louise.cmd_node_resume(SimpleNamespace(collection="wikidata", holder="chain")) == 0
    assert node_state.paused_collections() == {"wikidata"}, "a holder's resume never lifts the operator's pause"


def test_node_show_lists_a_leased_collection_as_paused(store):
    from contextlib import closing
    from app.node import node_show
    node_state.lease_pause("wikipedia", "chain", 60)
    with closing(node_state.connect()) as c:
        assert node_show._paused(c) == ["wikipedia"]


def test_the_card_says_a_leased_pause_lifts_by_itself_and_an_operators_as_before(store):
    node_state.lease_pause("wikidata", "munchen-tekken2", 600)
    said = node_state._pause_says("wikidata", node_state.pause_of("wikidata"))
    assert "munchen-tekken2" in said and "runs again by itself" in said
    node_state.set_paused("wikidata", True, by="the operator")
    node_state.lease_pause("wikidata", "munchen-tekken2", 600)
    said = node_state._pause_says("wikidata", node_state.pause_of("wikidata"))
    assert "by itself" not in said and "paused on its own" in said
