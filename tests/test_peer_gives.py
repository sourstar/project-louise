"""Stage 3, door 4 (docs/notes/architecture-layout.md §5.8): what this peer
gives another, and what each way asks first — app/peer_gives.toml.

"Does this peer give the collection?" is one resolution, `seeder.refusal`,
and a collection leaves the node in twelve ways. Each asked its own part of
it, and the omission was made once per way (the pull answer, 2026-12-06; the
part patch and the digest, 2026-12-11; the corpus torrent, 2026-12-17; the
other pull answers and the seeder's announce, 2026-12-18). Here:

- THE NET. Every function of app/ that makes a digest or an event, announces
  or puts through the DHT, adds a torrent to the session, sends to a
  neighbour or answers a route of the peer API belongs to exactly one row.
- THE CELLS. A way this peer's collection reaches another answers for every
  rule: kept where its row says, in the spelling it gives, or not kept with
  the kind of reason first.
- ONE RESOLUTION. A row that keeps `gives` keeps it through `seeder.refusal`;
  the parts of it are asked apart only where they were, a list that only
  goes down; and the ways agree — what the digest names, the seeder
  publishes, the DHT announces and a pull answers.
- THE COUNT. The cells nobody decided are pinned by name and only go down.
"""
from __future__ import annotations

import ast
import re
import tomllib
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
TABLE = tomllib.loads((REPO / "app/peer_gives.toml").read_text(encoding="utf-8"))
RULES = [r["name"] for r in TABLE["rule"]]
WAYS = TABLE["way"]
GIVES = [w for w in WAYS if w["kind"] == "gives"]
KINDS = ("gives", "relay", "receives")
UNHEEDED = ("not", "reading", "open")
#: the sender itself: where the budget is drawn, and no way of its own
THE_SENDER = "app/share/gossip.py:_post"

#: what makes a function one of the ways — its source calls one of these
MAKES = {
    "a digest": r"\bdigest_body\(",
    "an event": r"\bevent_body\(",
    "a pull": r"\bpull_body\(",
    "a DHT announce or put": r"\.dht_announce\(|\.dht_put_mutable_item\(",
    "a torrent in the session": r"\.add_torrent\(",
}
#: where a send to a neighbour is `_post(`
SENDS_IN = "app/share/gossip.py"
PEER_API = "app/share/api.py"
#: where the web serves the certifier's `/.well-known/` documents
WELL_KNOWN_IN = "app/surfaces/api.py"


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


def _found() -> set[str]:
    """Every function of app/share and app/acquire that is one of the ways."""
    out: set[str] = set()
    for folder in ("app/share", "app/acquire"):
        for p in sorted((REPO / folder).rglob("*.py")):
            path = p.relative_to(REPO).as_posix()
            source = _tree(path)[0]
            for name, node in _owners(path).items():
                text = ast.get_source_segment(source, node) or ""
                defines = re.match(r"(async )?def (digest|event|pull)_body\(", text)
                if not defines and any(re.search(r, text) for r in MAKES.values()):
                    out.add(f"{path}:{name}")
                if path == SENDS_IN and re.search(r"(?<![\w.])_post\(", text) and not text.startswith("def _post("):
                    out.add(f"{path}:{name}")
                if path == PEER_API and any("router.post" in (ast.get_source_segment(source, d) or "")
                                            for d in getattr(node, "decorator_list", [])):
                    out.add(f"{path}:{name}")
    # the certifier's documents, which a PEER reads from the web's own routes
    # (09 §9.11) — outside app/share, and missed by this walk until door 5's
    source = _tree(WELL_KNOWN_IN)[0]
    for name, node in _owners(WELL_KNOWN_IN).items():
        if any("/.well-known/" in (ast.get_source_segment(source, d) or "")
               for d in getattr(node, "decorator_list", [])):
            out.add(f"{WELL_KNOWN_IN}:{name}")
    return out


# ---- the table ----------------------------------------------------------------

def test_the_rules_and_the_rows_are_named_once_and_say_what_they_are():
    assert RULES == ["gives", "member", "frozen", "mode", "budget"]
    for r in TABLE["rule"]:
        assert r["what"].strip() and r["says"].strip(), r["name"]
        path, _, function = r["by"].partition(":")
        assert function in _owners(path), f"the rule `{r['name']}` is one function already: {r['by']}"
    names = [w["name"] for w in WAYS]
    assert len(names) == len(set(names)), "a row is named once"
    for w in WAYS:
        assert w["kind"] in KINDS and w["what"].strip() and w["at"], w["name"]


# ---- the net ------------------------------------------------------------------

def test_every_function_that_gives_a_peer_something_belongs_to_one_row():
    found = _found()
    assert len(found) >= 15, f"the walk found too little ({len(found)}) — the detector is wrong, not app/"
    stated = [where for w in WAYS if "within" not in w for where in w["at"]]
    for w in WAYS:
        if "within" in w:                    # a part of what another row's function makes
            assert w["within"] in stated, f"{w['name']}: `{w['within']}` is no row's"
            for where in w["at"]:
                _function(*where.split(":"))
    twice = sorted({w for w in stated if stated.count(w) > 1})
    assert twice == [], f"a function belongs to one row: {twice}"
    missing = sorted(found - set(stated))
    assert missing == [], (
        "these functions make a digest, an event, a pull, a DHT announce or a torrent, send to a "
        "neighbour or answer a route of the peer API, and no row of app/peer_gives.toml answers for "
        "them — a way this peer's collection reaches another answers the five rules (gives, member, "
        "frozen, mode, budget):\n  " + "\n  ".join(missing))
    stale = sorted(set(stated) - found)
    assert stale == [], f"rows naming a function that gives a peer nothing any more: {stale}"


def test_a_send_to_a_neighbour_leaves_by_the_one_sender():
    """The budget's place (invariant 5): every POST to a neighbour is
    `gossip._post`, which draws before it sends."""
    path, _, function = THE_SENDER.partition(":")
    assert "_draw(len(data), stop=stop)" in _function(path, function)
    for where in (w for row in WAYS for w in row["at"] if w.startswith(SENDS_IN + ":")):
        text = _function(*where.split(":"))
        assert ".post(" not in text.replace("_post(", ""), f"{where} sends by itself, past the budget"


# ---- the cells ----------------------------------------------------------------

CELLS = [(w, rule) for w in GIVES for rule in RULES]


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
        if w["kind"] == "gives":
            assert cells <= set(RULES), f"{w['name']}: {sorted(cells - set(RULES))}"
        else:
            assert cells == set(), f"{w['name']} is `{w['kind']}`: it answers no rule, and states {sorted(cells)}"


KEPT = [(w, rule) for w in GIVES for rule in (w.get("heeds") or {})]


@pytest.mark.parametrize("cell", KEPT, ids=lambda x: f"{x[0]['name']}.{x[1]}")
def test_a_rule_is_kept_where_its_row_says(cell):
    w, rule = cell
    path, function, spelling = _cell(w["heeds"][rule])
    assert spelling and spelling in _function(path, function), (
        f"{w['name']}: `{rule}` is said to be kept by `{spelling}` in {path} `{function}`, "
        f"and that function does not hold it")


# ---- one resolution -----------------------------------------------------------

@pytest.mark.parametrize("w", [w for w in GIVES if "gives" in (w.get("heeds") or {})], ids=lambda w: w["name"])
def test_a_way_that_asks_whether_this_peer_gives_asks_the_one_resolution(w):
    """`seeder.refusal`, by name or through the pull answers' `withheld`,
    which is the Codex's bar and then `seeder.refusal`."""
    _path, _function_name, spelling = _cell(w["heeds"]["gives"])
    assert "refusal(" in spelling or "withheld(" in spelling, f"{w['name']}: {spelling}"
    assert "seeder.refusal(c)" in _function("app/share/messages.py", "withheld")


def test_the_parts_of_the_resolution_are_asked_apart_only_where_they_were():
    """`wants_serving` and `precision.shares` are parts of `seeder.refusal`.
    A way that asks a part and not the whole is how the terms, the copy's
    use or the Codex's privacy were left out, once per way. The places that
    ask a part today, each for what it is; none is added, and one leaves
    the list when it asks the whole."""
    asked: set[str] = set()
    for p in sorted((REPO / "app").rglob("*.py")):
        path = p.relative_to(REPO).as_posix()
        if path in ("app/share/seeder.py", "app/share/precision.py"):
            continue                                   # the resolution and its part, themselves
        source = _tree(path)[0]
        for name, node in _owners(path).items():
            text = ast.get_source_segment(source, node) or ""
            if re.search(r"\bwants_serving\(|\bprecision(_mod)?\.shares\(", text):
                asked.add(f"{path}:{name}")
    assert asked == {
        "app/acquire/seeding.py:tick",          # the live set: with the terms beside it (`allowed`)
        "app/engines/collections.py:desired_embed_mode",   # `embed = p2p` needs a share: a file's rule, no peer's
        "app/share/gossip.py:leads",            # digest-benchmarks.gives: open
        "app/node/collection_card.py:_share_not_served",         # a card's words
        "app/node/worker_publish.py:_publish_pass",          # bundle-event.gives: open
        "app/node/worker_publish.py:_publisher_beat",        # which collections the publisher passes over
    }, sorted(asked)


def _ways(node, c, codex, monkeypatch) -> dict[str, bool]:
    """Whether each way gives the collection now: the digest names it, the
    seeder publishes it and announces its key, a pull answers."""
    from app.engines import collections as collections_mod
    from app.store import db
    from app.share import gossip, messages, seeder
    from tests.share.test_seeder import FakeSession
    held = collections_mod.by_name(c.name) or c
    monkeypatch.setattr(seeder, "_last_announce", {})
    session = FakeSession()
    con = db.connect(c)
    try:
        got = seeder.sync([held], {c.name: con}, con, "running", session=session, port=30042)
        served = bool((seeder.served(con) or {}).get("torrents")) and c.name not in got["unpublished"]
    finally:
        con.close()
    return {
        "digest": [e["collection_id"] for e in gossip.entries(node, [held])] == [codex.collection_id],
        "seeder": served,
        "dht": bool(session.calls),
        "pull": bool(messages.answer_pull(node, {"what": "snapshot", "collection_id": codex.collection_id,
                                                 "snapshot_id": None})["items"]),
    }


from tests.deposit.test_deposit_identity import node  # noqa: E402, F401


@pytest.mark.parametrize("how", ["shared", "share-off", "terms-not-acknowledged", "copy-not-in-use"])
def test_the_ways_agree_on_what_this_peer_gives(node, monkeypatch, how):  # noqa: F811
    """04 §4.2: "announcing what you do not serve would be a lie" — and
    answering what is not announced gives what was withheld. Four ways, one
    answer, for each part of the resolution."""
    from app.engines import collections as collections_mod, licensing
    from app.hold import copy_state
    from tests.share.test_seeder import a_shared_collection, quiet_sessions
    c, codex, *_ = a_shared_collection(node, monkeypatch)
    quiet_sessions(monkeypatch)
    assert set(_ways(node, c, codex, monkeypatch).values()) == {True}, "shared from here: every way gives it"
    if how == "share-off":
        off = replace(c, share=False)
        real = collections_mod.by_name
        monkeypatch.setattr(collections_mod, "by_name", lambda name: off if name == c.name else real(name))
    elif how == "terms-not-acknowledged":
        monkeypatch.setattr(licensing, "state_for", lambda c, *a, **k: licensing.MISSING)
    elif how == "copy-not-in-use":
        monkeypatch.setattr(copy_state, "of", lambda collection: copy_state.CopyState(
            copy_state.QUARANTINE, ("its roots are not checked yet",), copy_state.ORIGIN_PASSED, True))
    now = _ways(node, c, codex, monkeypatch)
    assert set(now.values()) == {how == "shared"}, now


# ---- the count ----------------------------------------------------------------

def test_the_cells_nobody_decided_are_counted_and_only_go_down():
    """`open`: nobody decided or nobody measured — a question for the
    operator. `reading`: architecture's reading of a rule nobody wrote, the
    operator's to overrule. A cell leaves these lists when a document says
    its rule or the way keeps it; none is added."""
    kinds: dict[str, list[str]] = {"open": [], "reading": []}
    for w in GIVES:
        for rule, why in (w.get("unheeded") or {}).items():
            word = why.partition(":")[0]
            if word in kinds:
                kinds[word].append(f"{w['name']}.{rule}")
    assert sorted(kinds["open"]) == sorted([
        "digest-collections.mode",
        "digest-benchmarks.gives", "digest-benchmarks.mode",
        "bundle-event.gives", "bundle-event.member",
        "pull.mode",
        "pull-patch.frozen", "pull-patch.mode",
        "pointer-https.gives", "pointer-https.mode"])
    assert sorted(kinds["reading"]) == sorted([
        "attestation-event.gives", "attestation-event.mode",
        "dht.budget", "pull.frozen",
        "anchor.gives", "anchor.budget", "pointer-https.frozen", "pointer-https.budget"])
