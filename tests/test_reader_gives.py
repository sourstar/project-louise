"""Stage 3, door 5 (docs/notes/architecture-layout.md §5.8): what a reader is
given of a collection, and what each way asks first — app/reader_gives.toml.

"May this reader be given this collection?" is five questions — is it
hidden from them, is it a deposit, are its terms acknowledged, is the copy
in use, is it red — and a reader reaches a collection over HTTP in eighteen
ways. Each asked its own subset, and the omission was made once per way
(the reader page and the catalogue, 2026-09-13; the routes on disk,
2026-11-28; facets, the walk and a store by its id, 2026-12-18). Here:

- THE NET. Every HTTP route of the web is behind the admin gate, a peer's
  (door 4), or belongs to exactly one row.
- THE CELLS. A way a reader is given something answers for every rule:
  kept where its row says, in the spelling it gives, or not kept with the
  kind of reason first.
- THE WAY THERE. Each route of a row calls what the row says, and the
  function that keeps a rule is one the row's routes are held to reach.
- THE ROUTES DO WHAT THE TABLE SAYS, both ways: asked as a guest, a way
  gives a collection exactly where its cell is not kept — so a cell that
  claims too much fails, and so does an `open` one somebody closed.
- THE COUNT. The cells nobody decided are pinned by name and only go down.
"""
from __future__ import annotations

import ast
import re
import tomllib
from functools import lru_cache
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
TABLE = tomllib.loads((REPO / "app/reader_gives.toml").read_text(encoding="utf-8"))
RULES = [r["name"] for r in TABLE["rule"]]
WAYS = TABLE["way"]
READS = [w for w in WAYS if w["kind"] == "reads"]
KINDS = ("reads", "prints", "deposits", "facts", "none")
UNHEEDED = ("not", "reading", "open")

#: where the web's routes are, and what mounts them
ROUTES_IN = ("app/surfaces/web.py", "app/surfaces/api.py", "app/ask/api.py", "app/surfaces/openai_stores.py", "app/surfaces/localagi.py")
ADMIN_ONLY = ("app/surfaces/api_commands.py", "app/surfaces/admin_api.py")   # every route behind `auth.require_admin`, by its router
PEERS = "app/share/api.py"                  # door 4's
MOUNTED = {"web.ask_router", "web.admin_router", "localagi.router", "share_api.router", "ask_api.router",
           "openai_stores.router", "api_commands.router", "admin_api.router"}
VERBS = {"get", "post", "put", "patch", "delete", "head", "options", "api_route", "websocket"}
ADMIN_ROUTER = 'admin_router = APIRouter(prefix="/admin", dependencies=[Depends(auth.require_admin)])'


# ---- reading the code ---------------------------------------------------------

@lru_cache(maxsize=None)
def _tree(path: str) -> tuple[str, ast.Module]:
    source = (REPO / path).read_text(encoding="utf-8")
    return source, ast.parse(source)


def _owners(path: str) -> dict[str, ast.AST]:
    _source, tree = _tree(path)
    out: dict[str, ast.AST] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out[node.name] = node
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out[f"{node.name}.{sub.name}"] = sub
    return out


def _function(path: str, function: str) -> str:
    owners = _owners(path)
    assert function in owners, f"{path} has no function `{function}`"
    return ast.get_source_segment(_tree(path)[0], owners[function]) or ""


def _cell(cell: str) -> tuple[str, str, str]:
    where, _, spelling = cell.partition(": ")
    path, _, function = where.partition(":")
    assert path and function, f"`{where}` is not <path>:<function>"
    return path, function.strip(), spelling


def _routes(path: str) -> dict[str, str]:
    """Every route of a module: `<path>:<function>` -> "admin", "peer" or "open"."""
    source = _tree(path)[0]
    out: dict[str, str] = {}
    for name, node in _owners(path).items():
        for d in getattr(node, "decorator_list", []):
            if not (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in VERBS):
                continue
            text = ast.get_source_segment(source, d) or ""
            if ast.unparse(d.func.value) == "admin_router" or "require_admin" in text:
                kind = "admin"
            elif "/.well-known/" in text:
                kind = "peer"
            else:
                kind = "open"
            assert out.setdefault(f"{path}:{name}", kind) == kind, f"{path}:{name} is routed twice, two ways"
    return out


# ---- the table ----------------------------------------------------------------

def test_the_rules_and_the_rows_are_named_once_and_say_what_they_are():
    assert RULES == ["hidden", "private", "terms", "tested", "red"]
    for r in TABLE["rule"]:
        assert r["what"].strip() and r["says"].strip(), r["name"]
        if r["name"] == "red":
            assert "by" not in r and r["unresolved"].strip(), "no function holds it yet: said, not named"
            continue
        path, _, function = r["by"].partition(":")
        assert function in _owners(path), f"the rule `{r['name']}` is one function already: {r['by']}"
    names = [w["name"] for w in WAYS]
    assert len(names) == len(set(names)), "a row is named once"
    for w in WAYS:
        assert w["kind"] in KINDS and w["what"].strip() and w["at"], w["name"]


# ---- the net ------------------------------------------------------------------

def test_the_web_mounts_the_routers_this_table_knows():
    """A router mounted tomorrow is a set of routes nobody placed."""
    source = _tree("app/surfaces/api.py")[0]
    assert set(re.findall(r"^app\.include_router\(([\w.]+)\)", source, re.M)) == MOUNTED
    assert ADMIN_ROUTER in _tree("app/surfaces/web.py")[0], "the pages' admin routes are behind one gate"
    for path in ADMIN_ONLY:
        assert "router = APIRouter(dependencies=[Depends(auth.require_admin)" in _tree(path)[0], path
        assert set(_routes(path).values()) == {"open"}, f"{path}'s routes are gated by their router alone"
    assert _routes(PEERS), "the peer messages are door 4's (app/peer_gives.toml)"


def test_every_route_a_reader_reaches_belongs_to_one_row():
    found = {where for path in ROUTES_IN for where, kind in _routes(path).items() if kind == "open"}
    gated = [kind for path in ROUTES_IN for kind in _routes(path).values()]
    assert len(found) >= 90 and gated.count("admin") >= 60, \
        f"the walk found too little ({len(found)} open, {gated.count('admin')} admin) — the detector is wrong"
    stated = [where for w in WAYS if "within" not in w for where in w["at"]]
    for w in WAYS:
        if "within" in w:                    # a part of what another row's function makes
            assert w["within"] in stated, f"{w['name']}: `{w['within']}` is no row's"
            for where in w["at"]:
                _function(*where.split(":"))
    twice = sorted({w for w in stated if stated.count(w) > 1})
    assert twice == [], f"a route belongs to one row: {twice}"
    missing = sorted(found - set(stated))
    assert missing == [], (
        "these routes answer a caller who is not an admin, and no row of app/reader_gives.toml answers "
        "for them — a way a reader is given something of a collection answers the five rules (hidden, "
        "private, terms, tested, red); a route that gives nothing of one is listed as `none`:\n  "
        + "\n  ".join(missing))
    stale = sorted(set(stated) - found)
    assert stale == [], f"rows naming a function that is no open route any more: {stale}"


# ---- the cells ----------------------------------------------------------------

CELLS = [(w, rule) for w in READS for rule in RULES]


@pytest.mark.parametrize("cell", CELLS, ids=lambda x: f"{x[0]['name']}.{x[1]}")
def test_every_way_answers_for_every_rule_once(cell):
    w, rule = cell
    kept, not_kept = w.get("heeds") or {}, w.get("unheeded") or {}
    assert (rule in kept) != (rule in not_kept), (
        f"{w['name']}: `{rule}` is answered {'twice' if rule in kept else 'nowhere'} — kept in `heeds`, "
        f"or not kept in `unheeded` with its reason")
    if rule in not_kept:
        kind, _, why = not_kept[rule].partition(":")
        assert kind in UNHEEDED and len(why.strip()) >= 20, (
            f"{w['name']}.{rule}: `{not_kept[rule][:60]}` — one of {UNHEEDED}, then a colon and the reason")


def test_no_cell_is_stated_for_a_rule_that_does_not_exist_or_a_row_that_answers_none():
    for w in WAYS:
        cells = set(w.get("heeds") or {}) | set(w.get("unheeded") or {})
        if w["kind"] == "reads":
            assert cells <= set(RULES), f"{w['name']}: {sorted(cells - set(RULES))}"
        else:
            assert cells == set(), f"{w['name']} is `{w['kind']}`: it answers no rule, and states {sorted(cells)}"


KEPT = [(w, rule) for w in READS for rule in (w.get("heeds") or {})]


@pytest.mark.parametrize("cell", KEPT, ids=lambda x: f"{x[0]['name']}.{x[1]}")
def test_a_rule_is_kept_where_its_row_says(cell):
    w, rule = cell
    path, function, spelling = _cell(w["heeds"][rule])
    assert spelling and spelling in _function(path, function), (
        f"{w['name']}: `{rule}` is said to be kept by `{spelling}` in {path} `{function}`, "
        f"and that function does not hold it")


# ---- the way there ------------------------------------------------------------

def _gate(w) -> str:
    """A row's `gate`: `<path>: <a line of the module>` — its router's own."""
    path, _, line = w["gate"].partition(": ")
    assert line in _tree(path)[0], f"{w['name']}: {path} has no `{line}`"
    for where in w["at"]:
        assert where.startswith(path + ":"), f"{w['name']}: {where} is not routed by {path}'s router"
        node = _owners(path)[where.split(":")[1]]
        assert any(ast.unparse(d.func.value) == "router" for d in node.decorator_list if isinstance(d, ast.Call))
    return line


@pytest.mark.parametrize("w", [w for w in WAYS if "asks" in w], ids=lambda w: w["name"])
def test_every_route_of_a_row_calls_what_the_row_says(w):
    for where in w["at"]:
        text = _function(*where.split(":"))
        assert any(a in text for a in w["asks"]), f"{where} calls none of {w['asks']} ({w['name']})"
        for each in w.get("each", []):
            assert each in text, f"{where} does not call `{each}`, which every route of `{w['name']}` does"


@pytest.mark.parametrize("w", [w for w in WAYS if "through" in w or "holds" in w], ids=lambda w: w["name"])
def test_the_hops_a_row_names_are_in_the_code(w):
    for hop in w.get("through", []) + w.get("holds", []):
        path, function, spelling = _cell(hop)
        assert spelling and spelling in _function(path, function), f"{w['name']}: {path} `{function}` has no `{spelling}`"


@pytest.mark.parametrize("cell", KEPT, ids=lambda x: f"{x[0]['name']}.{x[1]}")
def test_the_function_that_keeps_a_rule_is_one_the_rows_routes_reach(cell):
    """The holder of a kept cell is a route of the row, or is named by what
    the row's routes are held to call: `asks`, `each`, `through`, its gate."""
    w, rule = cell
    path, function, _spelling = _cell(w["heeds"][rule])
    if f"{path}:{function}" in w["at"]:
        return
    said = w.get("asks", []) + w.get("each", []) + [_cell(h)[2] for h in w.get("through", [])]
    if "gate" in w:
        said.append(_gate(w))
    for alias in w.get("alias", []):         # a module's own name for a function: `<path>: <its line>`
        module, _, line = alias.partition(": ")
        assert re.search(rf"^{re.escape(line)}$", _tree(module)[0], re.M), f"{w['name']}: {module} has no `{line}`"
        said.append(line)
    assert any(re.search(rf"(?<![\w]){re.escape(function)}\b", s) for s in said), (
        f"{w['name']}.{rule} is kept by `{function}` ({path}), and nothing the row states reaches it")


@pytest.mark.parametrize("w", [w for w in WAYS if w["kind"] == "deposits"], ids=lambda w: w["name"])
def test_the_depositors_own_routes_are_behind_the_deposit_token_or_an_admin(w):
    """02 §2.9, 07 §7.4. LocalAGI's by its router; the stores' by
    `_need_depositor`, or `_store(write=True)`, which refuses whoever is not
    the depositor and whatever is not a deposit collection."""
    if "gate" in w:
        assert "Depends(require_caller)" in _gate(w)
        assert "auth.deposit_caller(authorization)" in _function("app/surfaces/localagi.py", "require_caller")
        return
    for where in w["at"]:
        text = _function(*where.split(":"))
        assert "_need_depositor(request)" in text or "write=True" in text, f"{where}: neither gate"
    store = _function("app/surfaces/openai_stores.py", "_store")
    assert "if write:" in store and "if not _depositor(request):" in store and "if not private:" in store
    assert "if not _depositor(request):" in _function("app/surfaces/openai_stores.py", "_need_depositor")


# ---- a rule resolved where it is asked ---------------------------------------

def _spelling(pattern: str) -> set[str]:
    out: set[str] = set()
    for p in sorted((REPO / "app").rglob("*.py")):
        path = p.relative_to(REPO).as_posix()
        source = _tree(path)[0]
        for name, node in _owners(path).items():
            if re.search(pattern, ast.get_source_segment(source, node) or ""):
                out.add(f"{path}:{name}")
    return out


def test_the_red_class_is_spelled_only_where_it_was():
    """`red` has no function: these seven spell the class themselves, and
    seven of the ways never ask (the `open` cells). None is added; they
    leave when one function answers (stage 5)."""
    assert _spelling(r'\.cls\s*[!=]=\s*"red"') == {
        "app/ask/figures.py:figure_place",              # plate.red
        "app/ask/pictures.py:_attach",                  # hit-picture.red
        "app/ask/results.py:context_for",               # ask.red: `ctx["red"]`
        "app/surfaces/openai_stores.py:file_content_in_store",   # store.red
        "app/surfaces/web.py:_reader_plates",                    # the reader page's plates (its text: reader.red, open)
        "app/surfaces/web.py:_attach_figures",                   # the Ask page's plates (its text: question.red, open)
        "app/hold/forgery.py:detail",                   # a check's wording, no reader's
    }


def test_a_deposit_is_told_in_two_places_only():
    """`is_private` of a loaded collection, and `closed_names_here` of the
    Codexes on disk (no collection is loaded there)."""
    assert _spelling(r'"plugin", None\) == "deposit"') == {
        "app/engines/collections.py:is_private", "app/engines/collections.py:closed_names_here"}


# ---- the routes do what the table says ----------------------------------------

from tests.test_collection_hide import node  # noqa: E402, F401
from tests.test_reader_terms import ADMIN, PLATE, _unacknowledged, client  # noqa: E402, F401


def _given(client, way: str, name: str, headers: dict | None = None) -> bool:  # noqa: F811
    """Whether `way` gives something of the collection `name` to the caller."""
    h = headers or {}
    get = lambda path, **kw: client.get(path, headers=h, **kw)                    # noqa: E731
    post = lambda path, body: client.post(path, json=body, headers=h)             # noqa: E731
    if way == "names":
        return bool(re.search(rf"\b{name}\b", get("/ask").text))
    if way == "models":
        return f"louise/{name}" in [m["id"] for m in get("/v1/models").json()["data"]]
    if way == "ask":
        return post("/api/ask/search", {"query": "whale", "collections": [name]}).status_code == 200
    if way == "question":
        return post("/api/search", {"query": "whale", "collections": [name]}).status_code == 200
    if way == "reader":
        r = get(f"/read/{name}/1")
        return r.status_code == 404 and "collection" not in r.text.lower()    # past the gate: no such document
    if way == "catalogue":
        return get("/api/books").status_code == 200                              # the default collection's
    if way == "counts":
        return get("/api/status").status_code == 200
    if way == "plate":
        r = get("/api/ask/figure", params={"collection": name, "uid": "gutenberg:1", "hash": PLATE})
        return r.status_code == 404 and "no record held" in r.text              # past the gate
    if way == "facets":
        return get(f"/api/ask/facets/{name}").status_code == 200
    if way == "walk":
        return post("/api/ask/traverse", {"id": "gutenberg:1", "collection": name}).status_code == 200
    if way == "stores":
        return name in [s["id"] for s in get("/v1/vector_stores").json()["data"]]
    if way == "store":
        return get(f"/v1/vector_stores/{name}").status_code == 200
    if way == "store-search":
        return post(f"/v1/vector_stores/{name}/search", {"query": "whale"}).status_code == 200
    raise AssertionError(way)


#: the ways asked over HTTP here; the rest are held by their cells (LocalAGI's
#: need a deposit; `verify` chunks; the claims and a hit's picture, hits)
PROBED = ["names", "models", "ask", "question", "reader", "catalogue", "counts", "plate", "facets", "walk",
          "stores", "store", "store-search"]
#: asked of the DEFAULT collection, which a hidden one is never to a reader
OF_THE_DEFAULT = {"catalogue", "counts"}


def _row(way: str) -> dict:
    return next(w for w in READS if w["name"] == way)


def test_the_probes_are_rows_and_every_way_gives_a_collection_in_use(client):  # noqa: F811
    assert set(PROBED) <= {w["name"] for w in READS}
    given = {way: _given(client, way, "gutenberg") for way in PROBED}
    assert set(given.values()) == {True}, f"control: held, acknowledged, in use, not hidden — {given}"


@pytest.mark.parametrize("rule", ["hidden", "terms", "tested"])
def test_a_way_gives_a_collection_exactly_where_its_cell_is_not_kept(client, monkeypatch, rule):  # noqa: F811
    """BOTH WAYS. A kept cell whose route gives the collection all the same
    is the defect this door is for. An `open`, `reading` or `not` cell whose
    route now refuses is a cell to move to `heeds` — the table says what
    the code does, never less."""
    from app.hold import copy_state
    name = "gutenberg"
    if rule == "hidden":
        name = "secret"                                    # the fixture's hidden one, asked as a guest
    elif rule == "terms":
        _unacknowledged(monkeypatch)
    else:
        monkeypatch.setattr(copy_state, "withholds", lambda c: "quarantine: roots not yet run on this peer")
    for way in PROBED:
        if rule == "hidden" and way in OF_THE_DEFAULT:
            continue
        kept = rule in (_row(way).get("heeds") or {})
        given = _given(client, way, name)
        assert given == (not kept), (
            f"`{way}` {'gives' if given else 'refuses'} a collection that is "
            f"{ {'hidden': 'hidden from the caller', 'terms': 'not acknowledged', 'tested': 'in quarantine'}[rule] }"
            f", and app/reader_gives.toml says `{rule}` is {'kept' if kept else 'not kept'} there")


def test_an_admin_is_given_what_is_hidden_from_a_reader(client):  # noqa: F811
    """`hidden` is about who looks, never about the collection."""
    for way in PROBED:
        if way in OF_THE_DEFAULT:
            continue
        assert _given(client, way, "secret", {"X-Admin-Token": ADMIN}), way


# ---- the count ----------------------------------------------------------------

def test_the_cells_nobody_decided_are_counted_and_only_go_down():
    """`open`: nobody decided — a question for the operator. `reading`:
    architecture's reading of a rule nobody wrote. A cell leaves these lists
    when a document says its rule or the way keeps it; none is added."""
    kinds: dict[str, list[str]] = {"open": [], "reading": []}
    for w in READS:
        for rule, why in (w.get("unheeded") or {}).items():
            word = why.partition(":")[0]
            if word in kinds:
                kinds[word].append(f"{w['name']}.{rule}")
    assert sorted(kinds["open"]) == sorted([
        # a copy no search enters, still given by its address (03 §3.6; invariant 1)
        "reader.tested", "catalogue.tested", "plate.tested", "facets.tested", "walk.tested",
        # a red-class collection's text, given (04 §4.4; 05 §5.3) — no collection is red today
        "question.red", "reader.red", "catalogue.red", "store-search.red", "agent-search.red"])
    assert kinds["reading"] == []
