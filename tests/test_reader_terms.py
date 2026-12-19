"""THE TERMS, ASKED BY EVERY READER ROUTE THAT GIVES A COLLECTION'S DATA
(invariant 9: "before its data is USED — however the data arrived").

Found filling in the layout's fifth door (docs/notes/architecture-layout.md
§5.8, "reading": 2026-12-18). The search, the reader, the catalogue and a
plate asked; four siblings did not:

  - `GET /api/ask/facets/{collection}`: the fields, their values and counts;
  - `POST /api/ask/traverse` (and MCP's `louise_traverse`): the edges;
  - a plate of a copy the loader holds no collection of (a peer copy whose
    file it refuses): the route asked only of a LOADED collection;
  - `GET /v1/vector_stores/{id}`, `…/files`, `…/files/{file_id}`: the store,
    its records' ids and sizes — of a store its own listing left out and
    its own search refused (07 §7.4: a store is a collection "a search may
    use").

Each test fails without its fix; each has a control that proves the gate
is what refused."""
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.surfaces import api, web
from app.engines import collections as collections_mod, licensing, spaces
from app.store import config
from app.hold import copy_state
from app.ask import facets, figures, traverse
from app.hold import collection as col
from tests.test_collection_hide import node  # noqa: F401

ADMIN = "admin-" + "y" * 24
PLATE = "sha256:" + "0" * 64


@pytest.fixture
def client(node, monkeypatch):  # noqa: F811
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc123", False))
    monkeypatch.setattr(web, "_ping", lambda url: True)
    monkeypatch.setattr(config, "ADMIN_TOKEN", ADMIN)
    with TestClient(api.app) as c:
        yield c


def _unacknowledged(monkeypatch, only: str | None = None):
    """`only`'s terms (every collection's, without it) are not acknowledged."""
    real, real_class = licensing.state_for, licensing.license_class_for
    monkeypatch.setattr(licensing, "state_for",
                        lambda c, spec=None: licensing.MISSING if only in (None, c.name) else real(c))
    monkeypatch.setattr(licensing, "license_class_for",
                        lambda c, spec=None: "yellow" if only in (None, c.name) else real_class(c))


# ---- the judgement on disk -------------------------------------------------------

def _yellow(pinned="ab" * 32):
    return SimpleNamespace(plugin="wikipedia", collection_id="sha256:" + "1" * 64,
                           license=SimpleNamespace(cls="yellow", terms_sha256="sha256:" + pinned))


def test_on_disk_it_is_the_loaded_collections_own_state(node):
    root, _ = node
    for name, codex in col.list_named(root / "collections"):
        assert licensing.state_on_disk(root / "collections", name, codex) == \
            licensing.state_for(collections_mod.by_name(name))


def test_on_disk_a_yellow_copy_is_acknowledged_by_its_own_record_and_missing_without(tmp_path, isolated_config):
    licensing.reset_peer_acks()
    root, codex = tmp_path / "collections", _yellow()
    (root / "wp" / "state").mkdir(parents=True)
    assert licensing.state_on_disk(root, "wp", codex) == licensing.MISSING
    (root / "wp" / "state" / "ack.json").write_text(json.dumps(
        {"time": "2026-12-18T00:00:00Z", "terms_sha256": "sha256:" + "ab" * 32}), encoding="utf-8")
    assert licensing.state_on_disk(root, "wp", codex) == licensing.ACKNOWLEDGED
    # a record of OTHER terms acknowledges nothing (the Codex's pin is what is compared)
    (root / "wp" / "state" / "ack.json").write_text(json.dumps(
        {"time": "2026-12-18T00:00:00Z", "terms_sha256": "sha256:" + "cd" * 32}), encoding="utf-8")
    assert licensing.state_on_disk(root, "wp", codex) == licensing.MISSING


def test_on_disk_what_cannot_be_judged_is_missing(tmp_path, monkeypatch):
    def broken(c, spec=None):
        raise RuntimeError("the gate is down")
    monkeypatch.setattr(licensing, "state_for", broken)
    assert licensing.state_on_disk(tmp_path, "wp", _yellow()) == licensing.MISSING


# ---- facets ----------------------------------------------------------------------

def test_facets_are_not_given_of_a_collection_whose_terms_are_not_acknowledged(client, monkeypatch):
    assert client.get("/api/ask/facets/gutenberg").status_code == 200, "control: acknowledged, they are given"
    _unacknowledged(monkeypatch)
    r = client.get("/api/ask/facets/gutenberg")
    assert r.status_code == 409 and "terms are not acknowledged" in r.json()["error"]
    assert "fields" not in r.json()


def test_the_command_is_refused_as_the_route_is(node, monkeypatch):
    root, _ = node
    _unacknowledged(monkeypatch)
    with pytest.raises(facets.FacetError, match="terms are not acknowledged"):
        facets.listing("gutenberg", root=root / "collections")


# ---- the graph walk --------------------------------------------------------------

def _walked(client, **body):
    return client.post("/api/ask/traverse", json={"id": "gutenberg:1", **body})


def test_the_walk_refuses_it_named_and_does_not_walk_it_unnamed(client, node, monkeypatch):
    root, _ = node
    ids = {n: c.collection_id for n, c in col.list_named(root / "collections")}
    hdr = {"X-Admin-Token": ADMIN}            # an admin: `secret` is hidden from a reader
    r = client.post("/api/ask/traverse", json={"id": "gutenberg:1"}, headers=hdr)
    assert r.status_code == 200 and set(r.json()["collections"]) == set(ids.values()), "control"
    _unacknowledged(monkeypatch, only="secret")
    r = client.post("/api/ask/traverse", json={"id": "gutenberg:1", "collection": "secret"}, headers=hdr)
    assert r.status_code == 409 and "terms are not acknowledged" in r.json()["error"]
    r = client.post("/api/ask/traverse", json={"id": "gutenberg:1"}, headers=hdr)
    assert r.status_code == 200 and r.json()["collections"] == [ids["gutenberg"]], \
        "what was searched names what was walked: the acknowledged one alone"
    r = client.post("/api/ask/traverse", json={"id": "gutenberg:1", "resolve_in": ["secret"]}, headers=hdr)
    assert r.status_code == 200 and r.json()["resolve_in"] == ["secret"], \
        "asked to resolve in it: not held, as a name nothing holds — never opened"


def test_the_tool_is_refused_as_the_route_is(node, monkeypatch):
    root, _ = node
    _unacknowledged(monkeypatch)
    with pytest.raises(traverse.TraverseError, match="terms are not acknowledged"):
        traverse.traverse("gutenberg:1", collection="gutenberg", root=root / "collections")
    assert traverse.traverse("gutenberg:1", root=root / "collections")["collections"] == []


# ---- a plate of a copy the loader holds no collection of -------------------------

def test_a_plate_of_a_copy_the_loader_refuses_is_judged_on_disk(node, monkeypatch):
    """`by_name` answers None for a collection the loader refuses (no encoder,
    vectors not reachable): its plates were served unasked."""
    root, _ = node
    monkeypatch.setattr(collections_mod, "by_name", lambda name: None)
    with pytest.raises(figures.FigureNotServed) as e:
        figures.figure_place("gutenberg", "gutenberg:1", PLATE, root=root / "collections")
    assert e.value.status == 404, "control: acknowledged, the gate is passed and no record is held"
    _unacknowledged(monkeypatch)
    with pytest.raises(figures.FigureNotServed) as e:
        figures.figure_place("gutenberg", "gutenberg:1", PLATE, root=root / "collections")
    assert e.value.status == 403 and "terms are not acknowledged" in str(e.value)


# ---- a vector store, by its id ---------------------------------------------------

BY_ID = ["/v1/vector_stores/gutenberg", "/v1/vector_stores/gutenberg/files",
         "/v1/vector_stores/gutenberg/files/gutenberg:1", "/v1/vector_stores/gutenberg/files/gutenberg:1/content"]


def _listed(client):
    return [s["id"] for s in client.get("/v1/vector_stores").json()["data"]]


@pytest.mark.parametrize("why", ["terms", "quarantine"])
def test_a_store_the_listing_leaves_out_is_not_answered_by_its_id(client, monkeypatch, why):
    assert _listed(client) == ["gutenberg"]
    assert [client.get(p).status_code for p in BY_ID] == [200, 200, 404, 404], \
        "control: a store a search may use answers, and a record it does not hold is 404"
    if why == "terms":
        _unacknowledged(monkeypatch)
    else:
        monkeypatch.setattr(copy_state, "withholds", lambda c: "quarantine: roots not yet run on this peer")
    assert _listed(client) == []
    for path in BY_ID:
        r = client.get(path)
        assert r.status_code == 403, path
        assert ("not acknowledged" if why == "terms" else "quarantine") in r.json()["error"]["message"]
    r = client.post("/v1/vector_stores/gutenberg/search", json={"query": "whale"})
    assert r.status_code == 403, "its search refused already: the same answer, by the same resolution"
