"""THE USERS TAB (operator, 2026-11-28): "on top a drop down menu to select
the user. On the tab the user's first name and name (both optional), then the
admin flag (off by default), the list of the models [collections] with the
hide flag (off by default), the list of the annotations with the hide flag
(off by default) and the list of the voices" — "every voice disabled by
default: if there is no voice, the read aloud feature is disabled (not
shown)". The voice side is tests/test_voice_roles.py's."""
import types

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.ask import auth, query_service, users, viewing
from app.engines import collections as collections_mod
from app.store import config
from tests.test_collection_hide import node  # noqa: F401  (the fixture: gutenberg and secret)

BEA = auth.Viewer("bea", "user")
CARLO = auth.Viewer("carlo", "user")
ADMIN = {"X-Admin-Token": "sekrit"}


def _names(cs):
    return sorted(c.name for c in cs)


def test_the_tab_values_are_kept_in_users_toml_and_read_back(isolated_config):
    users.add("bea")
    users.set_profile("bea", first_name="Bea", last_name="Rossi", hide_collections=["sha256:a"],
                      hide_annotations=["sha256:b"], voices=["v1", "v2"])
    users._cache = None
    (u,) = users.load()
    assert (u.first_name, u.last_name) == ("Bea", "Rossi")
    assert u.hide_collections == ("sha256:a",) and u.hide_annotations == ("sha256:b",) and u.voices == ("v1", "v2")
    users.set_profile("bea", first_name="", voices=[])
    (u,) = users.load()
    assert u.first_name is None and u.last_name == "Rossi" and u.voices == (), "a value left out is kept"
    users.set_guest(voices=["v1"])
    assert users.load_guest().voices == ("v1",) and users.load()[0].name == "bea", "the guest beside the accounts"


def test_by_default_nothing_is_hidden_and_no_voice_is_on(isolated_config):
    users.add("bea")
    assert users.hidden_ids(BEA) == frozenset() and users.voices_allowed(BEA) == frozenset()
    assert users.voices_allowed(auth.GUEST) == frozenset()
    assert users.voices_allowed(auth.Viewer("admin", "admin", master=True)) is None, "an admin: every voice"
    assert users.hidden_ids(viewing.OPERATOR) == frozenset()


def test_a_collection_hidden_for_one_reader_is_hidden_for_that_reader_alone(node):
    users.add("bea")
    users.add("carlo")
    secret = collections_mod.by_name("secret")
    collections_mod.load_all()      # secret is hidden for all in the fixture: show it to readers first
    collection_file = __import__("app.engines.collection_file", fromlist=["set_values"])
    collection_file.set_values("secret", {"hidden": "false"})
    gut = collections_mod.by_name("gutenberg")
    users.set_profile("bea", hide_collections=[gut.codex.collection_id])
    with viewing.as_viewer(BEA):
        assert _names(query_service.resolve_collections(None)) == ["secret"]
        with pytest.raises(HTTPException) as e:
            query_service.resolve_collections(["gutenberg"])
        assert "unknown collection" in e.value.detail, "the name nothing holds"
        assert "gutenberg" in collections_mod.hidden_names_here()
    with viewing.as_viewer(CARLO):
        assert _names(query_service.resolve_collections(None)) == ["gutenberg", "secret"]
    with viewing.as_viewer(auth.Viewer("admin", "admin", master=True)):
        assert _names(query_service.resolve_collections(None)) == ["gutenberg", "secret"]
    assert secret is not None


def test_the_guests_entry_hides_for_readers_with_no_account(node):
    gut = collections_mod.by_name("gutenberg")
    users.set_guest(hide_collections=[gut.codex.collection_id])
    with viewing.as_viewer(auth.GUEST):
        assert "gutenberg" not in _names(collections_mod.load_public())
    with viewing.as_viewer(None):
        assert "gutenberg" not in _names(collections_mod.load_public()), "nobody: the guests' entry"


def test_an_annotations_collection_hidden_for_a_reader_is_not_consulted_for_them(monkeypatch, isolated_config):
    from app.ask import annotations as ask_ann
    held = [types.SimpleNamespace(name="works", hidden=False, codex=types.SimpleNamespace(collection_id="c-works")),
            types.SimpleNamespace(name="notes", hidden=False, codex=types.SimpleNamespace(collection_id="c-notes"))]
    monkeypatch.setattr(collections_mod, "load_annotations", lambda: held)
    users.add("bea")
    users.set_profile("bea", hide_annotations=["c-notes"])
    with viewing.as_viewer(BEA):
        assert [a.name for a in ask_ann._held()] == ["works"]
    with viewing.as_viewer(CARLO):
        assert [a.name for a in ask_ann._held()] == ["works", "notes"]


def test_the_last_admin_keeps_the_flag_when_no_admin_token_is_set(isolated_config, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_TOKEN", None)
    users.add("ada", role="admin")
    with pytest.raises(users.UserError, match="last admin"):
        users.set_role("ada", "user")
    users.add("bob", role="admin")
    assert users.set_role("ada", "user").role == "user", "another admin exists"
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    assert users.set_role("bob", "user").role == "user", "the admin token remains"


def test_a_chosen_voice_no_longer_enabled_is_dropped(isolated_config):
    users.add("bea")
    users.set_profile("bea", voices=["v1"])
    users.set_voice("bea", "v1")
    users.set_profile("bea", voices=["v2"])
    assert users.voice_of("bea") is None


@pytest.fixture
def client(isolated_config, monkeypatch):
    from tests.test_web_pages import _patch_hash, _patch_health_pings
    _patch_hash(monkeypatch)
    _patch_health_pings(monkeypatch)
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    with TestClient(__import__("app.surfaces.api", fromlist=["app"]).app) as c:
        yield c


def test_the_tab_shows_the_dropdown_and_saves_each_value(client):
    users.add("bea")
    page = client.get("/admin/users?u=bea", headers=ADMIN)
    assert page.status_code == 200
    assert 'id="user-pick"' in page.text and "Readers with no account" in page.text
    assert 'data-admin' in page.text and "Collections" in page.text and "Voices" in page.text
    assert 'href="/admin/users"' in page.text, "the tab in the menu"
    r = client.patch("/admin/api/users/bea", headers=ADMIN,
                     json={"first_name": "Bea", "hide_collections": ["sha256:x"], "voices": ["v1"]})
    assert r.status_code == 200 and r.json()["first_name"] == "Bea" and r.json()["voices"] == ["v1"]
    assert client.patch("/admin/api/users/bea", headers=ADMIN, json={"role": "admin"}).json()["role"] == "admin"
    g = client.patch("/admin/api/guest", headers=ADMIN, json={"voices": ["v2"]})
    assert g.status_code == 200 and g.json()["voices"] == ["v2"]
    assert client.get("/admin/users?u=guests", headers=ADMIN).status_code == 200
    assert client.get("/admin/users", headers={"Authorization": "Bearer nope"}).status_code in (401, 403)


# ---- the hides follow a collection through a change of its id (2026-12-19) ---------------

def test_a_reader_s_hides_follow_a_collection_to_its_new_id(isolated_config):
    """The tab hides by collection id (07 §7.4), and a layers refit, a weights
    refit and a pinned run change the id of a collection that is the same to
    its readers. Until 2026-12-19 nothing re-pointed the lists: they named an
    id nothing held, and the collection was shown again."""
    users.add("bea")
    users.add("carlo")
    users.set_profile("bea", hide_collections=["sha256:a", "sha256:x"], hide_annotations=["sha256:b"])
    users.set_guest(hide_collections=["sha256:a"], voices=["v1"])
    users.set_profile("carlo", hide_collections=["sha256:x"])
    tokens = {u.name: u.token_sha256 for u in users.load()}
    assert users.hides_naming({"sha256:a": "sha256:A"}) == ["[guest]", "bea"]
    assert users.hides_naming({"sha256:nobody": "sha256:N"}) == []
    assert users.follow({"sha256:a": "sha256:A", "sha256:b": "sha256:B"}) == ["[guest]", "bea"]
    users._cache = None
    assert users.hidden_ids(BEA) == {"sha256:A", "sha256:x", "sha256:B"}
    bea = next(u for u in users.load() if u.name == "bea")
    assert bea.hide_collections == ("sha256:A", "sha256:x") and bea.hide_annotations == ("sha256:B",), (
        "each at its place, in its own list")
    assert users.load_guest().hide_collections == ("sha256:A",) and users.load_guest().voices == ("v1",)
    assert users.hidden_ids(CARLO) == {"sha256:x"}, "a list naming none of them is as it was"
    assert {u.name: u.token_sha256 for u in users.load()} == tokens, "nothing else of an entry moves"


def test_following_is_repeatable_and_writes_nothing_where_no_list_changes(isolated_config):
    users.add("bea")
    users.set_profile("bea", hide_collections=["sha256:a"])
    assert users.follow({"sha256:a": "sha256:A"}) == ["bea"]
    stat = users.path().stat()
    raw = users.path().read_bytes()
    assert users.follow({"sha256:a": "sha256:A"}) == [] and users.follow({}) == []
    assert users.follow({"sha256:A": "sha256:A"}) == [], "an id that does not change"
    after = users.path().stat()
    assert (after.st_ino, after.st_mtime_ns) == (stat.st_ino, stat.st_mtime_ns) and users.path().read_bytes() == raw


def test_a_successor_is_hidden_beside_its_predecessor_and_alone_after_the_swap(isolated_config):
    """A re-creation's successor exists while its predecessor is held: both
    are hidden, the predecessor's id first; the swap leaves the successor's."""
    users.add("bea")
    users.set_profile("bea", hide_collections=["sha256:other", "sha256:pred"])
    assert users.follow({"sha256:pred": "sha256:next"}, beside=True) == ["bea"]
    assert users.load()[0].hide_collections == ("sha256:other", "sha256:pred", "sha256:next")
    assert users.follow({"sha256:pred": "sha256:next"}, beside=True) == [], "repeatable"
    assert users.follow({"sha256:pred": "sha256:next"}) == ["bea"]
    assert users.load()[0].hide_collections == ("sha256:other", "sha256:next")


def test_no_users_file_is_made_by_following_and_one_that_does_not_read_refuses(isolated_config):
    assert users.follow({"sha256:a": "sha256:A"}) == [] and not users.path().exists()
    assert users.hides_naming({"sha256:a": "sha256:A"}) == []
    users.path().parent.mkdir(parents=True, exist_ok=True)
    users.path().write_text("[guest\nhide_collections = [", encoding="utf-8")
    users._cache = None
    with pytest.raises(users.UserError, match="does not read"):
        users.hides_naming({"sha256:a": "sha256:A"})
    with pytest.raises(users.UserError, match="does not read"):
        users.follow({"sha256:a": "sha256:A"})
    assert users.path().read_text(encoding="utf-8") == "[guest\nhide_collections = [", "left as it is"
