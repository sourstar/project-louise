"""Stage 3, door 3 (docs/notes/architecture-layout.md §5.8): who calls a
model server, and which rules its call keeps — app/model_calls.toml.

Six rules stand between Louise and a model server, each one function
already (the pooled client, the gate and its level, the warm, the room, the
use), and every caller put them together by hand: the omissions came one
caller at a time. Here:

- THE NET. Every function of app/ that names an HTTP client, in a module
  the bandwidth invariant exempts as a model-server caller, belongs to
  exactly one row of the table. A new call fails this file until someone
  has answered the six rules for it — "a plain chat called the model server
  directly, past the keeper" (2026-12-05) is what it is for.
- THE CELLS. A request that is the node's work answers for every rule: kept
  where its row says, in the spelling it gives, or not kept with the kind of
  reason first. The node's own requests (a warm, a ping) count no use.
- THE COUNT. The cells nobody decided are pinned by name and only go down.
"""
from __future__ import annotations

import ast
import tomllib
from functools import lru_cache
from pathlib import Path

import pytest

import tests.test_invariant_5_bandwidth as net

REPO = Path(__file__).resolve().parents[1]
TABLE = tomllib.loads((REPO / "app/model_calls.toml").read_text(encoding="utf-8"))
RULES = [r["name"] for r in TABLE["rule"]]
CALLS = TABLE["call"]
WORK = [c for c in CALLS if c["kind"] == "work"]
KINDS = ("work", "own", "admin")
UNHEEDED = ("not", "reading", "open")
#: the client itself: it IS the door's first rule, and calls no model
THE_CLIENT = "app/engines/httpc.py"


# ---- reading the code ---------------------------------------------------------

@lru_cache(maxsize=None)
def _tree(path: str) -> tuple[str, ast.Module]:
    source = (REPO / path).read_text(encoding="utf-8")
    return source, ast.parse(source)


def _owners(path: str) -> dict[str, ast.AST]:
    """`function` and `Class.method` -> its node, for the module's own
    top-level functions and its classes' methods. What is nested deeper (a
    closure that sends) belongs to the one that holds it."""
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


def _at(where: str) -> tuple[str, str]:
    path, _, function = where.partition(":")
    assert path and function, f"`{where}` is not <path>:<function>"
    return path, function.strip()


def _cell(cell: str) -> tuple[str, str, str]:
    where, _, spelling = cell.partition(": ")
    path, function = _at(where)
    return path, function, spelling


def _clients(path: str) -> dict[str, set[str]]:
    """function -> the HTTP client entry points it names (the bandwidth
    invariant's own detector, per function)."""
    _source, tree = _tree(path)
    names, _imported = net._aliases(tree, net._module_name(REPO / path), path.endswith("__init__.py"))
    out: dict[str, set[str]] = {}
    inside = {id(n): owner for owner, fn in _owners(path).items() for n in ast.walk(fn)}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Attribute, ast.Name)) and isinstance(node.ctx, ast.Load):
            target = net._dotted(node, names)
            if not target:
                continue
            mod, _, attr = target.rpartition(".")
            if attr in net._CLIENT_CALLS.get(mod, ()):
                out.setdefault(inside.get(id(node), "<module>"), set()).add(target)
    return out


def _model_modules() -> list[str]:
    return sorted(m for m, why in net.EXEMPT.items() if why.startswith(net.MODEL_CALLS) and m != THE_CLIENT)


# ---- the table ----------------------------------------------------------------

def test_the_rules_and_the_rows_are_named_once_and_say_what_they_are():
    assert RULES == ["pool", "gate", "level", "warm", "room", "use"]
    for r in TABLE["rule"]:
        assert r["what"].strip() and r["says"].strip(), r["name"]
    names = [c["name"] for c in CALLS]
    assert len(names) == len(set(names)), "a row is named once"
    for c in CALLS:
        assert c["kind"] in KINDS and c["what"].strip() and c["at"], c["name"]


# ---- the net ------------------------------------------------------------------

def test_every_function_that_calls_a_model_server_belongs_to_one_row():
    found = {f"{m}:{fn}" for m in _model_modules() for fn in _clients(m)}
    assert len(found) >= 40, f"the walk found too little ({len(found)}) — the detector is wrong, not app/"
    stated = [where for c in CALLS for where in c["at"]]
    twice = sorted({w for w in stated if stated.count(w) > 1})
    assert twice == [], f"a function belongs to one row: {twice}"
    missing = sorted(found - set(stated))
    assert missing == [], (
        "these functions name an HTTP client in a module that calls a model server, and no row of "
        "app/model_calls.toml answers for them — a request that is the node's work answers the six "
        "rules (pool, gate, level, warm, room, use):\n  " + "\n  ".join(missing))
    stale = sorted(set(stated) - found)
    assert stale == [], f"rows naming a function that calls no model server any more: {stale}"


def test_the_bandwidth_invariant_s_list_and_this_table_name_the_same_modules():
    """A module exempted there as a model-server caller has its calls here,
    and nothing here is outside that list."""
    here = {_at(where)[0] for c in CALLS for where in c["at"]}
    assert here == set(_model_modules())


# ---- the cells ----------------------------------------------------------------

CELLS = [(c, rule) for c in WORK for rule in RULES]


@pytest.mark.parametrize("cell", CELLS, ids=lambda x: f"{x[0]['name']}.{x[1]}")
def test_every_request_that_is_work_answers_for_every_rule_once(cell):
    c, rule = cell
    kept, not_kept = c.get("heeds") or {}, c.get("unheeded") or {}
    assert (rule in kept) != (rule in not_kept), (
        f"{c['name']}: `{rule}` is answered {'twice' if rule in kept else 'nowhere'} — kept in `heeds`, "
        f"or not kept in `unheeded` with its reason")
    if rule in not_kept:
        kind, _, why = not_kept[rule].partition(":")
        assert kind in UNHEEDED and len(why.strip()) >= 20, (
            f"{c['name']}.{rule}: `{not_kept[rule][:60]}` — one of {UNHEEDED}, then a colon and the reason")


def test_no_cell_is_stated_for_a_rule_that_does_not_exist_or_a_row_that_answers_none():
    for c in CALLS:
        cells = set(c.get("heeds") or {}) | set(c.get("unheeded") or {})
        if c["kind"] == "work":
            assert cells <= set(RULES), f"{c['name']}: {sorted(cells - set(RULES))}"
        else:
            assert cells == set(), f"{c['name']} is `{c['kind']}`: it answers no rule, and states {sorted(cells)}"


KEPT = [(c, rule) for c in WORK for rule in (c.get("heeds") or {})]


@pytest.mark.parametrize("cell", KEPT, ids=lambda x: f"{x[0]['name']}.{x[1]}")
def test_a_rule_is_kept_where_its_row_says(cell):
    c, rule = cell
    path, function, spelling = _cell(c["heeds"][rule])
    assert spelling and spelling in _function(path, function), (
        f"{c['name']}: `{rule}` is said to be kept by `{spelling}` in {path} `{function}`, "
        f"and that function does not hold it")


@pytest.mark.parametrize("c", [c for c in WORK if "pool" in (c.get("heeds") or {})], ids=lambda c: c["name"])
def test_a_pooled_request_is_sent_by_no_client_of_its_own(c):
    """`pool` kept is kept by EVERY function of the row that sends: none of
    them names `httpx.post` or builds a `Client`."""
    for where in c["at"]:
        path, function = _at(where)
        named = _clients(path).get(function, set())
        other = sorted(n for n in named if not n.startswith("app.engines.httpc."))
        assert other == [], f"{c['name']}: {where} names {other}, a client that is not the process's"


def test_a_level_the_client_puts_on_is_a_pooled_request_s():
    """A row whose level is the client's (`app/engines/httpc.py:_level`) sends every
    request through that client: the hook is on no other path."""
    for c in WORK:
        if (c.get("heeds") or {}).get("level", "").startswith("app/engines/httpc.py:_level"):
            assert "pool" in c["heeds"], f"{c['name']}: its level is the pooled client's, and it is not pooled"


def test_the_node_s_own_requests_count_no_use():
    """REAL USE ONLY (app/engines/model_use.py): a warm or a ping that counted would
    keep an idle model "recent" to the eviction — LocalAI's own `lastUsed`
    did, and MADLAD was evicted 9 times out of 10 (2026-11-16)."""
    counted = ("model_use.touch(", "_touch(", "_used(")
    for c in CALLS:
        if c["kind"] != "own":
            continue
        for where in c["at"]:
            source = _function(*_at(where))
            said = [s for s in counted if s in source]
            assert said == [], f"{where} is the node's own request and counts a use: {said}"


def test_the_cells_nobody_decided_are_counted_and_only_go_down():
    """`open`: nobody decided, or the call stands against the rule as
    written. `reading`: architecture's reading of a rule nobody wrote, the
    operator's to overrule. A cell leaves these lists when a document says
    its rule (then the row says `not:` with the sentence) or the call keeps
    the rule; none is added."""
    kinds: dict[str, list[str]] = {"open": [], "reading": []}
    for c in WORK:
        for rule, why in (c.get("unheeded") or {}).items():
            word = why.partition(":")[0]
            if word in kinds:
                kinds[word].append(f"{c['name']}.{rule}")
    assert sorted(kinds["open"]) == sorted([
        "chat.pool", "chat-stream.pool",
        "translate-tokens.warm",
        "speak.warm",
        "voice-draw.warm", "voice-draw.use",
        "voice-activity.warm", "voice-activity.room",
        "transcribe.warm", "transcribe.room",
        "speaker.warm"])
    assert sorted(kinds["reading"]) == sorted([
        "rerank-tokens.gate", "rerank-tokens.use",
        "translate-tokens.gate", "translate-tokens.use", "voice-draw.gate"])


# ---- the level, put on by the client (the door's one function) ----------------

@pytest.fixture
def sent(monkeypatch):
    """The process's client as `httpc.client()` builds it, over a transport
    that answers and keeps what it was sent."""
    import httpx

    from app.engines import httpc
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})
    real = httpx.Client
    httpc.reset()
    monkeypatch.setattr(httpc.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    yield seen
    monkeypatch.undo()
    httpc.reset()


def test_a_request_that_names_no_level_carries_its_caller_s(sent):
    """09 §9.12: EVERY request to a model endpoint carries `Louise-Level`.
    Four callers read it themselves; the ones written after them sent none
    (the describer, the voice path, the reranker's tokenizer). The pooled
    client now puts on the level of the thread that sends."""
    from app.engines import httpc
    from app.rage import dispatch
    url = "http://gpu:8080/v1/audio/speech"
    with dispatch.working_as(dispatch.Level.CHAT):
        httpc.post(url, json={})
    with dispatch.working_as(dispatch.Level.CORPUS):
        httpc.get(url)
        with httpc.client().stream("POST", url, json={}) as r:
            r.read()
    httpc.post(url, json={})                                 # no level declared: the process's default
    assert [r.headers["louise-level"] for r in sent] == ["chat", "corpus", "corpus",
                                                         dispatch.current()[0].name.lower()]


def test_a_caller_that_names_its_level_is_left_as_it_said(sent):
    """A segment's request runs on a pool thread, which carries no level,
    and names its own (app/engines/translate.py `_t5_translate`): the client does
    not put the thread's over it."""
    from app.engines import httpc
    from app.rage import dispatch
    with dispatch.working_as(dispatch.Level.CORPUS):
        httpc.post("http://gpu:8080/v1/completions", json={},
                   headers=dispatch.header_for(dispatch.Level.TRANSLATE))
    assert [r.headers.get_list("louise-level") for r in sent] == [["translate"]]
