"""07 §7.4 "The addresses", the admin's tables (amended 2026-12-26;
app/surfaces/admin_api.py): what the Library, the Archive, the Network, the
System and the users' pages do, under the commands' names."""
from __future__ import annotations

import dataclasses
import re
import tomllib
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.acquire.spec import Filter
from app.acquire.specs import ACQUIRE_REGISTRY
from app.ask import auth
from app.engines import collections as collections_mod, gpu, model_pins
from app.node import jobs
from app.store import config, db, node_state, platform_config
from app.surfaces import admin_api, web
from app.surfaces.api import app
from tests.test_collection_lock import node  # noqa: F401 — a collection held with its Codex
from tests.test_library_ack import held  # noqa: F401
from tests.test_public_api import _paths, _spec_addresses, walk
from tests.test_web_pages import _patch_hash, _patch_health_pings, _seed_one_book

TOKEN = {"X-Admin-Token": "sekrit"}


def _client(monkeypatch):
    _patch_hash(monkeypatch)
    _patch_health_pings(monkeypatch)
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    c = TestClient(app)
    c.headers.update(TOKEN)
    return c


@pytest.fixture
def client(isolated_config, monkeypatch):
    with _client(monkeypatch) as c:
        yield c


def _file(config_dir, name: str = "gutenberg") -> dict:
    return tomllib.loads((config_dir / "collections" / f"{name}.toml").read_text(encoding="utf-8"))


# ---- the addresses --------------------------------------------------------------

def _admin_routes() -> dict[str, set[str]]:
    return {r.path: set(r.methods) for r in walk(admin_api.router.routes)}


def test_every_address_of_the_admin_tables_is_built_and_every_built_one_is_in_them():
    spec = _spec_addresses()
    spec = spec[spec.index("**Library and Archive**"):]
    named: set[str] = set()
    for line in spec.splitlines():
        if not line.startswith("| ") or line.startswith("| new"):
            continue
        cell = line.split("|")[1]
        base = ""
        for word in re.findall(r"`([^`]+)`", cell):
            word = re.sub(r"^(GET|POST) ", "", word).split(" ")[0].split("[")[0].split("?")[0]
            if word.startswith("{"):
                continue
            if word.startswith("…"):
                named.add(re.sub(r"<job>", "{job_id}", base + word[1:].removeprefix("/export")))
                continue
            if word.endswith("…"):
                continue                       # `/api/users…`: checked below
            if not word.startswith("/"):       # `unlock`, `grow/run`: beside the one before
                head = base.rsplit("/", 1)[0].removesuffix("/grow")
                word = f"{head}/{word}"
            base = word
            named.add(word)
    paths = _paths()
    assert len(named) >= 28, named
    assert not {n for n in named if n not in paths}, "named in 07, not built"
    built = {p for p in _admin_routes() if not p.startswith(("/api/users", "/api/guest"))}
    assert not built - named, "built, not named in 07"


def test_the_users_routes_are_the_old_ones_under_their_new_address():
    paths = _paths()
    old = {p: m for p, m in paths.items() if p.startswith(("/admin/api/users", "/admin/api/guest"))}
    assert len(old) == 5
    for p, methods in old.items():
        assert paths[p.removeprefix("/admin")] >= methods, p


def test_every_one_takes_an_admin_and_names_the_client():
    routes = [r for r in walk(admin_api.router.routes)]
    assert len(routes) == 36
    for r in routes:
        asked = [d.call for d in r.dependant.dependencies]
        assert auth.require_admin in asked and auth.require_named_client in asked, r.path


def test_a_reader_is_refused_and_so_is_a_cookie_without_the_header(client):
    client.headers.pop("X-Admin-Token")
    for path in ("/api/hold/collection/cards", "/api/node/log", "/api/users", "/api/node/cards"):
        assert client.get(path).status_code == 401, path
    assert client.post("/api/node/pins/clear").status_code == 401
    client.cookies.set("admin_token", "sekrit")
    assert client.get("/api/node/log").status_code == 200
    assert client.post("/api/node/pins/clear").status_code == 403
    assert client.post("/api/node/pins/clear", headers={"X-Louise-Client": "web"}).status_code == 200


# ---- the Library -----------------------------------------------------------------

def test_the_cards_are_the_library_page_s(client, isolated_config):
    _seed_one_book()
    got = client.get("/api/hold/collection/cards")
    assert got.status_code == 200, got.text
    names = [s["name"] for s in got.json()["shelves"]]
    assert names and "archive" in got.json()
    one = client.get("/api/hold/collection/cards", params={"collection": names[0]}).json()
    assert [s["name"] for s in one["shelves"]] == [names[0]]
    r = client.get("/api/hold/collection/cards", params={"collection": "nowhere"})
    assert r.status_code == 404 and "nowhere" in r.json()["detail"]


def _apply(client, **sets):
    return client.post("/api/hold/config/apply", json={"collection": "gutenberg", "set": sets})


def test_config_apply_writes_the_keys_together_at_once(client, config_dir):
    r = _apply(client, embed="on-demand", title="My books", hidden=True)
    assert r.status_code == 200, r.text
    f = _file(config_dir)
    assert f["title"] == "My books" and f["hidden"] is True and r.json()["label"] == "My books"
    # what the worker resolves from the file, never the word as typed
    c = collections_mod.by_name("gutenberg")
    want = collections_mod.desired_embed_mode(c)[0]
    con = db.connect(c)
    assert db.get_scope(con)["embed_mode"] == want == "lazy"
    assert r.json()["applied_now"] is True and isinstance(r.json()["blocked"], list)
    # null takes one out
    assert _apply(client, title=None).status_code == 200
    assert "title" not in _file(config_dir)
    # the command's own form is still taken
    r = client.post("/api/hold/config/apply", json={"collection": "gutenberg", "set": ["title=T2"]})
    assert r.status_code == 200 and _file(config_dir)["title"] == "T2"


def test_a_busy_manifest_does_not_lose_the_setting(client, config_dir, monkeypatch):
    import sqlite3

    def busy(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(db, "set_scope", busy)
    r = _apply(client, embed="off")
    assert r.status_code == 200 and r.json()["applied_now"] is False
    assert _file(config_dir)["embed"] == "off"


@pytest.mark.parametrize("sets,status,says", [
    ({"nonsense": 1}, 400, "nonsense"),
    ({"title": "a\nb"}, 400, "one line"),
    ({"embed_slices": []}, 400, "embed_slices"),
    ({"title": {"a": 1}}, 400, "title"),
    ({"embed": "sometimes"}, 409, "sometimes"),
    ({"method": "x"}, 409, "method"),
])
def test_config_apply_refuses_whole(client, config_dir, sets, status, says):
    path = config_dir / "collections" / "gutenberg.toml"
    before = path.read_bytes()
    r = _apply(client, share=False, **sets)
    assert r.status_code == status and says in r.json()["detail"], r.text
    assert path.read_bytes() == before, "nothing written"


def test_embedding_a_slice_not_held_is_refused(client, config_dir, monkeypatch):
    spec = ACQUIRE_REGISTRY["gutenberg"]
    monkeypatch.setitem(ACQUIRE_REGISTRY, "gutenberg", dataclasses.replace(
        spec, profile_mode="additive",
        profiles={**spec.profiles, **{x: Filter(include=(f"{x}/*",)) for x in ("en", "it")}},
        slice_profiles={"lang=en": "en", "lang=it": "it"}, profile_labels={"en": "English", "it": "Italian"}))
    path = config_dir / "collections" / "gutenberg.toml"
    path.write_text(path.read_text(encoding="utf-8") + 'slices = ["lang=en", "lang=it"]\n', encoding="utf-8")
    assert _apply(client, embed_slices=["lang=fr"]).status_code == 409
    assert "embed_slices" not in _file(config_dir)
    assert _apply(client, embed_slices=["lang=en"]).status_code == 200
    assert _file(config_dir)["embed_slices"] == ["lang=en"]
    assert _apply(client, embed_slices=None).status_code == 200
    assert "embed_slices" not in _file(config_dir)


@pytest.mark.parametrize("path,body,argv", [
    ("/api/hold/config/apply", {}, ["hold", "config", "apply"]),
    ("/api/hold/config/apply", {"collection": "gutenberg"}, ["hold", "config", "apply", "gutenberg"]),
    ("/api/node/resume", {}, ["node", "resume"]),
    ("/api/hold/collection/lock", {"collection": "gutenberg", "root": "/r"},
     ["hold", "collection", "lock", "--root", "/r", "gutenberg"]),
    ("/api/hold/collection/ack", {"collection": "gutenberg", "yes": True},
     ["hold", "collection", "ack", "--yes", "gutenberg"]),
])
def test_what_only_the_command_knows_is_queued_as_the_command(client, path, body, argv):
    r = client.post(path, json=body)
    assert r.status_code == 202, r.text
    got = jobs.get(r.json()["id"]).args["argv"]
    assert [a for a in got if a != "--json"] == argv


def test_a_key_nobody_knows_is_refused(client):
    assert client.post("/api/hold/collection/lock", json={"collection": "gutenberg", "x": 1}).status_code == 400
    assert client.post("/api/hold/collection/remove", json={"collection": "gutenberg", "x": 1}).status_code == 422
    r = client.post("/api/hold/collection/ack", json={"terms_sha256": "sha256:0"})
    assert r.status_code == 400


def test_lock_state_and_remove(node, monkeypatch):  # noqa: F811
    _, path, write = node
    write()
    node_state.set_worker_state("running")
    with _client(monkeypatch) as c:
        named = {"collection": "gutenberg"}
        r = c.post("/api/hold/collection/lock", json=named)
        assert r.status_code == 200 and collections_mod.is_locked("gutenberg")
        r = c.post("/api/hold/config/apply", json={**named, "set": {"share": False}})
        assert r.status_code == 409 and "locked" in r.json()["detail"]
        assert c.post("/api/hold/collection/unlock", json=named).status_code == 200
        assert not collections_mod.is_locked("gutenberg")
        before = path.read_bytes()
        r = c.post("/api/hold/collection/state", json={**named, "state": "shelved"})
        assert r.status_code == 200, r.text
        assert path.read_bytes() == before, "without `apply`, the plan"
        assert c.post("/api/hold/collection/state", json={**named, "state": "nowhere"}).status_code == 409
        r = c.post("/api/hold/collection/state", json={**named, "state": "shelved", "apply": True})
        assert r.status_code == 200 and tomllib.loads(path.read_text())["state"] == "shelved"
        cards = c.get("/api/hold/collection/cards", params=named).json()
        assert [a["name"] for a in cards["archive"]] == ["gutenberg"]
        assert c.post("/api/hold/collection/remove", json={**named, "mode": "retire"}).status_code == 200
        assert not path.is_file()
        r = c.post("/api/hold/collection/lock", json=named)
        assert r.status_code == 404, "not held is 404, never 409"


def test_the_terms_are_acknowledged_by_the_text_read(held, monkeypatch):  # noqa: F811
    with _client(monkeypatch) as c:
        shown = c.get("/api/hold/collection/terms", params={"collection": "pubmed"}).json()
        assert "THE LAST CLAUSE" in shown["texts"][0]["text"]
        body = {"collection": "pubmed", "terms_sha256": "sha256:" + "0" * 64}
        assert c.post("/api/hold/collection/ack", json=body).status_code == 409
        r = c.post("/api/hold/collection/ack", json={**body, "terms_sha256": shown["terms_sha256"]})
        assert r.status_code == 200, r.text
        from app.engines import licensing
        assert licensing.state_for(collections_mod.by_name("pubmed")) != licensing.MISSING


def test_resume_unfreeze_discover_reset_and_export(client):
    _seed_one_book()
    named = {"collection": "gutenberg"}
    node_state.set_paused("gutenberg", True, by="test")
    node_state.set_frozen("gutenberg", True, by="test")
    assert client.post("/api/node/resume", json=named).json()["paused"] == []
    assert client.post("/api/node/unfreeze", json=named).json()["frozen"] == []
    assert client.post("/api/hold/collection/discover", json=named).status_code == 200
    assert client.post("/api/hold/collection/reset", json={**named, "stage": "embed"}).status_code == 200
    assert client.post("/api/hold/collection/reset", json={**named, "stage": "nope"}).status_code == 400
    r = client.post("/api/hold/bundle/export", json={**named, "limit": 1})
    assert r.status_code == 400 and "no embedded" in r.json()["detail"]
    job = jobs.submit(jobs.EXPORT, {"collection": "gutenberg", "uids": []})
    assert client.get(f"/api/hold/bundle/export/{job}").status_code == 409, "not built yet"
    assert client.get("/api/hold/bundle/export/999999").status_code == 404


def test_grow_and_import_reach_the_collection_named(client, monkeypatch):
    calls = []
    monkeypatch.setattr(web, "grow_plan", lambda n, b: calls.append(("plan", n, b.profile)) or {})
    monkeypatch.setattr(web, "grow_run", lambda n, b: calls.append(("run", n, b.profile)) or {})

    async def took(name, request, filename):
        calls.append(("import", name, filename, await request.body()))
        return {}
    monkeypatch.setattr(web, "collection_bundle_import", took)
    for act in ("plan", "run"):
        r = client.post(f"/api/hold/collection/grow/{act}", json={"collection": "gutenberg", "profile": "demo"})
        assert r.status_code == 200, r.text
    client.post("/api/hold/bundle/import", params={"collection": "gutenberg", "filename": "b.tar.gz"},
                content=b"bytes")
    assert calls == [("plan", "gutenberg", "demo"), ("run", "gutenberg", "demo"),
                     ("import", "gutenberg", "b.tar.gz", b"bytes")]


# ---- the Network and the System -----------------------------------------------------

def test_the_network_s_acts(client):
    r = client.post("/api/node/bandwidth/override", json={"rate": "10Mbit", "hours": 1})
    assert r.status_code == 200 and r.json()["rate_bps"]
    assert client.post("/api/node/bandwidth/override", json={"rate": None}).json()["rate_bps"] is None
    assert client.get("/api/share/seeding/show", params={"collection": "gutenberg"}).json()["rows"] == []
    before = client.get("/api/node/identity/show").json()
    r = client.post("/api/node/identity/set", json={"text": "a test reader"})
    assert r.status_code == 200 and r.json()["changed"] is True
    assert client.get("/api/node/identity/show").json() != before
    client.post("/api/node/identity/set", json={"text": None})
    assert client.get("/api/node/identity/show").json() == before


def test_node_show_says_what_the_system_page_says(client):
    got = client.get("/api/node/show").json()
    alone = client.get("/api/node/show?part=system").json()
    assert set(alone) == {"system"} and set(alone["system"]) == set(got["system"])
    assert "collections" in got and "mode" in got, "node show's own keys stay"
    assert {"models", "modes", "settings", "health", "refusals", "boot_report", "model_pins"} <= set(got["system"])
    assert isinstance(client.get("/api/node/log", params={"limit": 5}).json()["events"], list)


def test_models_and_modes_are_json_in_and_out(client):
    def model(field):
        return next(m["value"] for m in client.get("/api/node/show").json()["system"]["models"]
                    if m["field"] == field)
    was = model("chat_small")
    r = client.post("/api/node/models/set", json={"chat_small": "tiny"})
    assert r.status_code == 200 and r.json()["changed"], r.text
    assert model("chat_small") == "tiny"
    assert client.post("/api/node/models/set", json={"chat_small": "tiny"}).json()["changed"] == []
    assert client.post("/api/node/models/set", json={"chat_small": None}).status_code == 200
    assert model("chat_small") == was
    assert client.post("/api/node/models/set", json={"nope": "x"}).status_code == 400
    key = platform_config.MODES_KEYS[0]
    assert client.post("/api/node/modes/set", json={"nope": "x"}).status_code == 400
    r = client.post("/api/node/modes/set", json={key: "not a value of it"})
    assert r.status_code == 409, r.text
    assert client.post("/api/node/modes/set", json={}).json()["changed"] == {}


def test_the_cards_carry_what_their_rows_work_out(client, monkeypatch):
    """A model's name as shown and whose it is, a rate with its counts: a client works out none."""
    from app.engines import gpu_models
    from app.rage import bench
    row = gpu_models.ModelRow("vega-x", "llama-cpp", 100, ("gutenberg: embedding",), name="X 1B")
    free = gpu_models.ModelRow("other", "llama-cpp", 50, ())
    d = gpu.GpuDevice("card0", "0000:03:00.0", "xe", "8086", "e223", "Intel", "B70", 1000, 400, ())
    monkeypatch.setattr(gpu, "panel", lambda url: {"state": "ok", "devices": [d]})
    monkeypatch.setattr(gpu_models, "panel", lambda *a, **k: {"asked": True, "rows": [row, free]})
    monkeypatch.setattr(gpu_models, "by_card", lambda m, ds: {d.pdev: {"rows": [row], "louise": 100, "other": 0}, "cpu": [free], "unplaced": []})
    now = bench.Whole(since=0, until=60, seconds=60, card_seconds=60, busy=0.5, tokens=6000, texts=60, token_s=1.0, untold=0, query_s=0, waiting_s=0)
    monkeypatch.setattr(bench, "shown", lambda: {"now": now, "embedding": 1, "levels": [bench.Level(1, minutes=2, seconds=120, tokens=1200, texts=3)], "left": [(1, "x")]})
    got = client.get("/api/node/cards").json()
    assert [(r["shown"], r["louise"]) for r in got["models"]["rows"]] == [("X 1B", True), ("other", False)]
    card = got["devices"][0]
    assert card["models"]["rows"][0]["shown"] == "X 1B" and got["cpu"][0]["shown"] == "other" and got["unplaced"] == []
    assert (card["used_pct"], card["attributed"], card["unattributed"]) == (d.used_pct, d.attributed, d.unattributed)
    t = got["throughput"]
    assert (t["now"]["tokens_known"], t["now"]["tokens_per_s"], t["now"]["tokens_per_text"]) == (True, 100.0, 100.0)
    assert (t["levels"][0]["tokens_per_s"], t["levels"][0]["tokens_per_text"], t["left"]) == (10.0, 400.0, [[1, "x"]])


def test_the_cards_of_the_gpu_are_json(client, monkeypatch):
    from app.engines import gpu_models
    p = gpu.GpuProcess(pid=7, label="llama", vram=100, command="llama", container="localai", host=0)
    d = gpu.GpuDevice("card0", "0000:03:00.0", "xe", "8086", "e223", "Intel", "B70", 1000, 400, (p,))
    monkeypatch.setattr(gpu, "panel", lambda url: {"state": "ok", "devices": [d]})
    monkeypatch.setattr(gpu_models, "panel", lambda *a, **k: {"asked": True, "rows": []})
    monkeypatch.setattr(gpu_models, "by_card", lambda m, ds: {d.pdev: {"asked": True, "louise": 100, "other": 0},
                                                              "cpu": [], "unplaced": []})
    r = client.get("/api/node/cards")
    assert r.status_code == 200, r.text
    card = r.json()["devices"][0]
    assert (card["used"], card["free"], card["bar"]["louise"]) == (400, 600, 10.0)
    assert card["processes"][0]["name"].startswith("llama")
    monkeypatch.setattr(gpu, "panel", lambda url: {"state": "unset"})
    assert client.get("/api/node/cards").json()["devices"] == []


# ---- the users --------------------------------------------------------------------------

def test_the_users(client):
    r = client.post("/api/users", json={"name": "anna"})
    assert r.status_code == 200 and r.json()["token"], r.text
    assert r.headers["cache-control"] == "no-store", "a token shown once is kept nowhere"
    got = client.get("/api/users").json()
    assert [u["name"] for u in got["users"]] == ["anna"] and "token" not in got["users"][0]
    assert {"collections", "annotations", "voices", "guest"} <= set(got)
    assert client.patch("/api/users/anna", json={"role": "admin"}).status_code == 200
    again = client.post("/api/users/anna/reissue")
    assert again.json()["token"] != r.json()["token"] and again.headers["cache-control"] == "no-store"
    assert client.post("/api/users/anna/revoke").status_code == 200
    assert client.delete("/api/users/anna").status_code == 200
    assert client.delete("/api/users/anna").status_code == 404
    assert client.patch("/api/guest", json={"hide_collections": []}).status_code == 200
