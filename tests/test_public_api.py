"""07 §7.4 "Every route is public" (amended 2026-12-26): the addresses the new
web interface calls — the reader's here, the admin's in
tests/test_public_api_admin.py — the header a cookie's request carries, and
`GET /version`."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.ask import condense, kept, query_service, relay, results
from app.store import config
from app.surfaces import web
from app.surfaces.api import app
from tests.test_web_pages import _patch_hash, _patch_health_pings, _seed_one_book

NAMED = {"X-Louise-Client": "test"}


@pytest.fixture
def client(isolated_config, monkeypatch):
    _patch_hash(monkeypatch)
    _patch_health_pings(monkeypatch)
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    with TestClient(app) as c:
        yield c


def _hit(n: int, collection: str = "gutenberg", **more) -> dict:
    return {"chunk_id": f"gutenberg:{n}:0:1", "book_id": n, "source_collection": collection, "text": f"text {n}",
            "leg_ranks": {"text": n}, "verification": "local", "producer": "local", "title": f"T{n}", "lang": "en",
            **more}


def _searches(monkeypatch, hits: list[dict], **more) -> list[tuple]:
    from app.ask import language_plan, reading
    calls: list[tuple] = []

    def run(names, query, k, mode, translate, **kw):
        calls.append((query, k, mode, translate, {**kw, "quick": language_plan.quick_on(),
                                                  "quality": reading.quality_on()}))
        return {"hits": [dict(h) for h in hits], "timings": {"total": 1.0}, "translations": {}, "catalog": [], **more}
    monkeypatch.setattr(query_service, "run_search", run)
    return calls


# ---- the addresses --------------------------------------------------------------

def _spec_addresses() -> str:
    text = (Path(__file__).resolve().parents[1] / "docs/07-commands.md").read_text(encoding="utf-8")
    return text[text.index("**The addresses.**"):text.index("**Not carried over.**")]


def walk(routes=None):
    """Every route of the web, a mounted router's included (FastAPI keeps it whole)."""
    for r in app.routes if routes is None else routes:
        inner = getattr(r, "original_router", None)
        if inner is not None:
            yield from walk(inner.routes)
        elif getattr(r, "path", None):
            yield r


def _paths() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for r in walk():
        if getattr(r, "methods", None):
            out.setdefault(r.path, set()).update(r.methods)
    return out


def test_every_reader_route_of_the_old_pages_has_its_public_address():
    """07's first row, `/ask/<rest>` → `/api/ask/<rest>`, same method; `query`
    is not carried over (the relay does it)."""
    paths = _paths()
    old = {p: m for p, m in paths.items() if p.startswith("/ask/") and p != "/ask/query"}
    assert len(old) >= 19
    for p, methods in old.items():
        assert methods <= paths.get("/api" + p, set()), p
        rest = re.sub(r"\{\w+\}", "<id>", p.removeprefix("/ask/"))
        assert f"`{rest}`" in _spec_addresses() or f"/ask/{rest}`" in _spec_addresses(), f"{p} is not in 07 §7.4"


def test_a_new_address_that_writes_asks_the_client_its_name():
    """By the route's own dependency, so one added without it fails here."""
    from app.ask import auth
    old = {"/api/ask/search", "/api/ask/chat", "/api/ask/pdf", "/api/ask/lookup", "/api/ask/traverse", "/api/ask/mcp"}
    checked = 0
    for r in walk():
        path = r.path
        if not (path.startswith("/api/ask/") or path in ("/api/login", "/api/logout")) or path in old:
            continue
        named = auth.require_named_client in [d.call for d in r.dependant.dependencies]
        assert named == bool(r.methods - {"GET", "HEAD"}), path
        checked += 1
    assert checked >= 30, "the walk found too little"


def test_a_cookie_without_the_header_is_refused_and_a_token_is_not(client, monkeypatch):
    client.cookies.set("admin_token", "sekrit")
    r = client.post("/api/ask/active", json={})
    assert r.status_code == 403 and "X-Louise-Client" in r.json()["detail"]
    assert client.post("/api/ask/active", json={}, headers=NAMED).status_code == 200
    assert client.post("/ask/active", json={}).status_code == 200, "the old page sends none"
    assert client.get("/api/ask/options").status_code == 200, "a GET needs none"
    assert client.post("/api/ask/active", json={}, headers={"X-Admin-Token": "sekrit"}).status_code == 200
    client.cookies.clear()
    assert client.post("/api/ask/active", json={}).status_code == 200, "no cookie, nothing to forge"


def test_version_names_the_image(client, monkeypatch):
    monkeypatch.setenv("LOUISE_PLATFORM_IMAGE", "sha256:" + "a" * 64)
    assert client.get("/version").json() == {"version": "sha256:" + "a" * 64}
    monkeypatch.delenv("LOUISE_PLATFORM_IMAGE")
    assert client.get("/version").json() == {"version": None}


def test_one_login_takes_the_admin_token_too(client):
    assert client.post("/api/login", json={"token": "wrong"}).status_code == 401
    r = client.post("/api/login", json={"token": "sekrit"})
    assert r.json() == {"ok": True, "role": "admin"} and client.cookies.get("admin_token") == "sekrit"
    assert client.post("/api/logout").status_code == 403, "the cookie's request names its client"
    assert client.post("/api/logout", headers=NAMED).json() == {"ok": True}
    assert not client.cookies.get("admin_token")


# ---- what the pages carried ---------------------------------------------------------

def test_the_options_are_what_the_ask_page_offers(client):
    got = client.get("/api/ask/options").json()
    assert {c["name"] for c in got["collections"]} == {c.name for c in web.collections_mod.load_public()}
    assert all(c["label"] for c in got["collections"])
    assert got["limits"] == {"results": {"default": 10, "max": 100}, "rerank_depth": {"default": 50, "max": 300}}
    assert {"code": "it", "name": "Italiano", "says": "risultati in italiano"} in got["result_languages"]
    assert got["image_search"] is False, "no figures side: no switch (RULE 2)"
    assert got["history"] == 2 * condense.TURNS and set(got["voice"]) == {"input", "output"}


def test_the_document_its_first_screen_and_the_library(client):
    _seed_one_book()
    r = client.get("/api/ask/document", params={"collection": "gutenberg", "id": "gutenberg:1",
                                                "hl": "gutenberg:1:0:1,gutenberg:1:9:1"})
    doc = r.json()
    assert r.status_code == 200 and doc["header"]["title"] == "The Lighthouse Keeper"
    assert "lit the lamp" in doc["chunks"][0]["text"] and doc["highlights"] == ["gutenberg:1:0:1"], \
        "a chunk it does not hold is no highlight"
    assert client.get("/api/ask/document", params={"collection": "gutenberg", "id": "1"}).json()["chunks"]
    assert client.get("/api/ask/document", params={"collection": "gutenberg", "id": "x"}).status_code == 400
    assert client.get("/api/ask/document", params={"collection": "gutenberg", "id": "2"}).status_code == 404
    screen = client.get("/api/ask/document/screen", params={"collection": "gutenberg", "id": "1"}).json()
    assert screen == client.get("/read/gutenberg/1/screen").json()
    shelves = client.get("/api/ask/library").json()["shelves"]
    assert {s["name"] for s in shelves} == {c.name for c in web.collections_mod.load_public()}


def test_connect_gives_the_caller_their_own_token_alone(client):
    from app.ask import auth, users
    _u, token = users.add("bea")
    got = client.get("/api/ask/connect", headers={"Cookie": f"{auth.USER_COOKIE}={token}"})
    assert got.json()["token"] == token and got.headers["cache-control"] == "no-store"
    assert "louise" in got.json()["models"] and got.json()["base"].startswith("http")
    master = client.get("/api/ask/connect", headers={"X-Admin-Token": "sekrit"}).json()
    assert master["token"] is None and master["master"] is True, "the admin token is never sent back"
    assert "louise" in client.get("/api/ask/skill.md", headers={"X-Admin-Token": "sekrit"}).text


# ---- the search ------------------------------------------------------------------

def test_the_search_takes_every_option_of_the_ask_page(client, monkeypatch):
    calls = _searches(monkeypatch, [_hit(1)])
    r = client.post("/api/ask/search", json={"query": "whales", "speed": True, "quick": True, "mode": "fts",
                                             "show_in": "it", "limit": 3, "translate": True})
    assert r.status_code == 200
    (query, k, mode, translate, kw), = calls
    assert (query, k, mode, translate, kw["show_in"]) == ("whales", 3, "fts", True, "it")
    assert kw["quick"] is True and kw["quality"] is False, "in force while it searches"
    assert client.post("/api/ask/search", json={"query": "q", "mode": "magic"}).status_code == 422


def test_history_true_is_refused_and_names_versions(client, monkeypatch):
    from app.ask import mcp
    _searches(monkeypatch, [])
    r = client.post("/api/ask/search", json={"query": "q", "history": True})
    assert r.status_code == 422 and "`versions: true`" in json.dumps(r.json())
    said = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "louise_search", "arguments": {"query": "q", "history": True}}})
    assert "`versions: true`" in json.dumps(said, ensure_ascii=False)
    with pytest.raises(results.AskError, match="versions"):
        results.search("q", history=True)


def test_a_follow_up_is_searched_standing_alone_and_its_words_name_the_search(client, monkeypatch):
    calls = _searches(monkeypatch, [_hit(1)])
    monkeypatch.setattr(condense, "standalone", lambda turns, q: condense.Standalone(
        q, "Garibaldi's brother", "the conversation", 5.0) if turns else condense.Standalone(q, q, "no conversation"))
    out = client.post("/api/ask/search", json={"query": "and his brother?", "history": [
        {"role": "user", "content": "who was Garibaldi?"}]}).json()
    assert calls[0][0] == out["searched_as"] == "Garibaldi's brother"
    assert out["condense"] == {"by": "the conversation", "ms": 5.0}
    assert kept.kept_search(out["search_id"], "and his brother?")["hits"][0]["title"] == "T1"
    plain = client.post("/api/ask/search", json={"query": "whales"}).json()
    assert "searched_as" not in plain and "condense" not in plain


def test_the_api_s_places_are_the_page_s_order_and_the_answer_s_numbers(isolated_config, monkeypatch):
    """05 §5.1: two spaces, two lists; `place` counts along the one order the
    Ask page shows, and the kept hits an answer numbers are in it."""
    _patch_hash(monkeypatch)
    cols = [SimpleNamespace(name=n, plugin="gutenberg", codex=None) for n in ("a", "b")]
    monkeypatch.setattr(query_service, "resolve_collections", lambda names, **kw: cols)
    monkeypatch.setattr(results, "context_for", lambda c, **kw: {
        "collection_id": None, "lineage_id": None, "snapshot_id": None, "space_id": "space-" + c.name,
        "trust_level": "unverified", "certification": None, "red": False, "figures": None, "codex": None})
    monkeypatch.setattr(results, "_layer", lambda c, h: "verbatim")
    hits = [_hit(1, "a", chapter="I", genre="literature"), _hit(2, "b"), _hit(3, "a", text="[Illustration: a ship]")]
    _searches(monkeypatch, hits, language={"only": ["en"], "status": "ok"}, reranked={"a": True, "b": False},
              merged_by="rank")
    held: list[dict] = []
    out = results.search("ships", keep=lambda q, r: held.append(r) or "sid")
    assert [(lst["space_id"], [(h["uid"], h["rank"], h["place"]) for h in lst["hits"]]) for lst in out["lists"]] == [
        ("space-a", [("gutenberg:1", 1, 1), ("gutenberg:3", 2, 3)]), ("space-b", [("gutenberg:2", 1, 2)])]
    first, third = out["lists"][0]["hits"]
    assert first["collection"] == "a" and first["chapter"] == "I" and first["genre"] == "literature"
    assert "gutenberg.org" in first["origin_url"] and "chapter" not in third, "absent where nothing to say"
    assert third["plates"] and third["plates"][0]["kind"] in ("link", "none")
    assert out["search_id"] == "sid" and out["language"]["only"] == ["en"] and out["reranked"] == {"a": True, "b": False}
    page = web._ask_searched(web.AskQueryBody(query="ships"))["hits"]
    assert [h["chunk_id"] for h in held[0]["hits"]] == [h["chunk_id"] for h in page]
    for mine, theirs in zip(held[0]["hits"], page):
        for k in ("title", "text", "source_collection", "origin_url", "plates", "chapter", "leg_ranks"):
            assert mine.get(k) == theirs.get(k), k


def _run(client, body: dict, base: str) -> list[tuple[str, dict]]:
    r = client.post(f"{base}/relay", json=body, headers=NAMED)
    assert r.status_code == 200, r.text
    jid = r.json()["id"]
    until = time.monotonic() + 10
    while client.get(f"{base}/relay/{jid}").json()["state"] == relay.RUNNING:
        assert time.monotonic() < until
        time.sleep(0.02)
    text = client.get(f"{base}/relay/{jid}/events").text
    return [(re.search("event: (.*)", b)[1], json.loads(re.search("data: (.*)", b)[1]))
            for b in text.split("\n\n") if "event: " in b]


def test_the_relay_s_result_is_the_search_route_s_answer_and_is_logged_as_a_question(client, monkeypatch):
    from app.store import db
    _searches(monkeypatch, [_hit(1), _hit(2)])
    body = {"query": "whales", "translate": True}
    events = dict(_run(client, {"kind": "search", "search": body}, "/api/ask"))
    got = events["result"]
    assert "html" not in got and got["hits"] == 2 and kept.kept_search(got["search_id"], "whales")
    direct = client.post("/api/ask/search", json=body).json()
    assert set(got["result"]) == set(direct)
    assert [h["uid"] for lst in got["result"]["lists"] for h in lst["hits"]] == \
           [h["uid"] for lst in direct["lists"] for h in lst["hits"]] == ["gutenberg:1", "gutenberg:2"]
    rows = [tuple(r) for r in db.control().execute("SELECT endpoint, query FROM query_log")]
    assert rows == [("ask", "whales")], "the reader's question, once; a script's search is no reader's"
    assert "html" in dict(_run(client, {"kind": "search", "search": {"query": "whales"}}, "/ask"))["result"]


def test_the_pdf_takes_the_page_s_settings(client, monkeypatch):
    from app.ask import ask_pdf
    made = []
    monkeypatch.setattr(ask_pdf, "make", lambda doc, base_url="": made.append(doc) or ("a.pdf", b"%PDF"))
    r = client.post("/api/ask/pdf", json={
        "question": "q", "answer": "a [1]", "mode": "hybrid", "results": 10, "reranked_from": 50,
        "references": [{"title": "Titolo", "title_original": "Title", "translated_to": "it", "chunk_id": "gutenberg:1:0:1",
                        "text": "x", "moved_by": [{"weight": "catalog_first", "from": 4, "to": 1}]}]})
    assert r.status_code == 200
    doc = made[0]
    assert (doc.mode, doc.results, doc.reranked_from) == ("hybrid", 10, 50)
    ref = doc.references[0]
    assert (ref.title_original, ref.translated_to, ref.moved_by) == ("Title", "it", ["catalogue match: moved from #4 to #1"])


def test_the_command_line_asks_with_every_option(monkeypatch, capsys):
    from app.surfaces import louise
    seen = {}
    monkeypatch.setattr(results, "search", lambda q, **kw: seen.update(kw, query=q) or {"lists": []})
    a = louise.build_parser().parse_args(["ask", "search", "whales", "--versions", "--speed", "--quick", "--mode", "dense",
                                          "--show-in", "it", "--annotations", "--all-languages", "extended",
                                          "--search-in", "images"])
    assert a.fn(a) == 0
    assert (seen["versions"], seen["speed"], seen["quick"], seen["mode"], seen["show_in"], seen["annotations"],
            seen["all_languages"], seen["search_in"]) == (True, True, True, "dense", "it", [], "extended", "images")
    a = louise.build_parser().parse_args(["ask", "search", "--all-languages", "--", "whales"])
    assert a.all_languages == "all" and a.annotations is None
    with pytest.raises(SystemExit):
        louise.build_parser().parse_args(["ask", "search", "whales", "--history"])


def test_the_four_interfaces_take_one_list_of_options():
    """05 §5.4: the HTTP body, the MCP tool, the command and the function."""
    import inspect
    from app.ask import api as ask_api, mcp
    from app.surfaces import louise
    body = set(ask_api.SearchBody.model_fields)
    tool = set(next(t for t in mcp.TOOLS if t["name"] == "louise_search")["inputSchema"]["properties"])
    command = {k for k in vars(louise.build_parser().parse_args(["ask", "search", "q"]))} | {"filters", "history"}
    function = set(inspect.signature(results.search).parameters) - {"root", "now", "run", "keep"}
    assert body == tool == function
    assert body <= command, sorted(body - command)
