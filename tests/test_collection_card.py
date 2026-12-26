"""WHAT A COLLECTION'S CARD SAYS COMES FROM ONE FUNCTION
(docs/notes/architecture-layout.md §5.5): `collection_card.card` returns the
whole card; the Library's page renders it and `hold collection show --card`
prints it, which makes it `GET /api/hold/collection/show?card=true` too
(app/surfaces/api_commands.py builds a route from every command).

A command's card only READS: the page's process keeps the counts — it scans,
stores the row in the manifest and samples the rates — and a command that did
the same would write a manifest from outside the worker and the page, in a
process that ends before its scan does. So a command's card opens every
manifest read-only, begins no count and keeps no sample, and says in plain
words what it did not count and what counts it.

The last test is §5.5's own: the page and the API may not query. The
functions of app/surfaces/web.py and app/surfaces/api.py that still do are listed, and the
list only goes down."""
from __future__ import annotations

import ast
import json
import threading
from pathlib import Path

import pytest

from app.node import collection_card
from app.engines import collections as collections_mod
from app.store import db, node_state
from tests.test_one_status import NAME, _counted, _louise, node  # noqa: F401 — `node` is a fixture

APP = Path(__file__).resolve().parents[1] / "app"

#: what differs between two readings of one card a moment apart: the age of
#: a count, and what only the page's process keeps (its rate samples, its
#: p2p line counted behind the page)
MOVES = {"counts_age", "p2p", "stage_rates", "stage_etas", "stage_eta_why", "embed_eta"}


def _root() -> str:
    return str(collections_mod.louise_root() / "collections")


def _show(*flags: str) -> dict:
    code, out = _louise("hold", "collection", "show", NAME, "--root", _root(), *flags)
    assert code == 0, out
    return json.loads(out)


def _plain(card: dict) -> dict:
    return json.loads(json.dumps({k: v for k, v in card.items() if k not in MOVES}, sort_keys=True))


def test_the_command_prints_the_card_the_page_renders(node):
    _counted(node)
    page = collection_card.card(node, measured={}, worker_state="running")
    printed = _show("--card")["card"]
    assert set(printed) - {"not_counted"} == set(page), "one card: the same keys on both surfaces"
    assert _plain({k: v for k, v in printed.items() if k != "not_counted"}) == _plain(page)
    # the stages are the one status the command already printed beside it
    stages = _show()["status"]["stages"]
    assert {k: printed["status"][k]["waiting"] for k in stages} == {k: v["waiting"] for k, v in stages.items()}


def test_show_without_the_flag_is_as_it_was(node):
    _counted(node)
    assert "card" not in _show()


def _files(root: Path) -> dict[str, int]:
    return {str(p.relative_to(root)): p.stat().st_size for p in sorted(root.rglob("*"))
            if p.is_file() and not p.name.endswith(("-wal", "-shm"))}


def _control(c) -> list[tuple]:
    con = db.read_only_connect(c)
    try:
        return [tuple(r) for r in con.execute("SELECT * FROM control ORDER BY 1")]
    finally:
        con.close()


def test_a_commands_card_only_reads(node, monkeypatch):
    """No manifest opened for writing (`db.connect` runs the schema script
    and makes folders), no thread begun, no file and no control row changed."""
    _counted(node)
    root = collections_mod.louise_root()
    before, rows = _files(root), _control(node)
    opened, begun = [], []
    real_connect, real_start = db.connect, threading.Thread.start
    monkeypatch.setattr(db, "connect", lambda *a, **k: opened.append(a) or real_connect(*a, **k))
    monkeypatch.setattr(threading.Thread, "start", lambda t: begun.append(t.name) or real_start(t))
    card = collection_card.card(node, live=False)
    monkeypatch.undo()
    assert opened == [], "a command's card opens its manifest read-only"
    assert begun == [], "a command's card begins no count behind itself"
    assert _files(root) == before and _control(node) == rows
    assert card["total"] > 0 and card["counts_pending"] is False
    assert card["p2p"] is None or "not_counted" in card["p2p"]


def test_a_commands_card_says_what_it_did_not_count_and_the_pages_card_begins_the_count(node, monkeypatch):
    """A collection nothing has counted yet: the page begins the scan and
    shows it once it lands; a command does not scan — it says so, and what
    counts it."""
    begun = []
    real_start = threading.Thread.start
    monkeypatch.setattr(threading.Thread, "start", lambda t: begun.append(t.name) or real_start(t))
    monkeypatch.setattr(collection_card, "_COUNTS_COLD_WAIT_S", 0.0)
    collection_card.invalidate_counts()
    cold = collection_card.card(node, live=False)
    assert begun == []
    assert cold["counts_pending"] is True
    (says,) = [s for s in cold["not_counted"] if s.startswith("the documents")]
    assert "node show" in says and "Library" in says
    collection_card.card(node, measured={}, worker_state="running")
    assert any(n.startswith("counts:") for n in begun), "the page's card begins the count"
    for t in threading.enumerate():
        if t.name.startswith("counts:"):
            t.join(30)


def test_the_card_reads_the_workers_measurements_and_the_nodes_mode_itself(node, monkeypatch):
    _counted(node)
    stats = {NAME: {"in_flight": 1}}
    monkeypatch.setattr(collection_card, "_worker_stats", lambda: stats)
    node_state.set_worker_state("paused")
    try:
        assert _plain(collection_card.card(node)) == _plain(collection_card._collection_shelf(node, stats, "paused"))
        assert _plain(collection_card.card(node)) != _plain(collection_card._collection_shelf(node, stats, "running"))
    finally:
        node_state.set_worker_state("running")


def test_cards_gives_each_card_and_names_the_ones_it_cannot_read(node, monkeypatch):
    _counted(node)
    got, broken = collection_card.cards([node], measured={}, worker_state="running")
    assert [c["name"] for c in got] == [NAME] and broken == []

    def gone(*a, **k):
        raise db.NoManifest(f"{NAME}: no manifest yet")
    monkeypatch.setattr(collection_card, "_collection_shelf", gone)
    got, broken = collection_card.cards([node], measured={}, worker_state="running")
    assert got == [] and broken == [{"name": NAME, "reason": f"{NAME}: no manifest yet"}]


def test_show_card_of_an_annotations_collection_is_its_own_card(isolated_config, monkeypatch):
    from tests.test_web_collections import _an_annotations_collection
    _an_annotations_collection(monkeypatch)
    (held,) = collections_mod.load_annotations()
    code, out = _louise("hold", "collection", "show", "pubmed-same-work", "--root", _root(), "--card")
    assert code == 0, out
    printed = json.loads(out)["card"]
    page = collection_card.annotations_card(held, collections_mod.load_all())
    assert json.loads(json.dumps(page, sort_keys=True)) == printed
    assert printed["name"] == "pubmed-same-work" and printed["targets"]


def test_show_card_of_a_tree_this_node_does_not_run_says_so(node, tmp_path):
    """`--root` elsewhere: a tree of collections that are not this node's. No
    card is made of another node's files by this node's settings."""
    import shutil
    other = tmp_path / "elsewhere"
    shutil.copytree(Path(_root()) / NAME, other / NAME)
    code, out = _louise("hold", "collection", "show", NAME, "--root", str(other), "--card")
    assert code == 0, out
    card = json.loads(out)["card"]
    assert set(card) == {"says"} and "this node" in card["says"]


# --- the pages render that function's result -------------------------------------------

def _calls(path: Path) -> dict[str, list[str]]:
    """{function: [what it calls: `x.y(`, `f(`]} for every function of a module, nested
    ones under their outermost function's name."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out: dict[str, list[str]] = {}
    for top in tree.body:
        if not isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for n in ast.walk(top):
            if isinstance(n, ast.Call) and isinstance(n.func, (ast.Attribute, ast.Name)):
                out.setdefault(top.name, []).append(ast.unparse(n.func))
    return out


def test_the_pages_render_the_one_functions_result():
    web = _calls(APP / "surfaces" / "web.py")
    # the page and the API's route of the same cards go through one function (07 §7.4)
    for page, cards in (("library_page", "library_cards"), ("user_library_page", "reader_library")):
        assert cards in web[page] and "collection_card.cards" in web[cards], page
    assert "web.library_cards" in _calls(APP / "surfaces" / "admin_api.py")["cards"]
    assert "collection_card.annotations_card" in web["library_cards"]
    inside = ("collection_card._collection_shelf", "collection_card._shelves",
              "collection_card._annotations_shelf", "collection_card._worker_stats",
              "collection_card._genesis_state", "collection_card._document_counts")
    for path in sorted(APP.rglob("*.py")):
        if path.name == "collection_card.py":
            continue
        text = path.read_text(encoding="utf-8")
        assert not [w for w in inside if w + "(" in text], \
            f"{path.relative_to(APP.parent)} assembles a card itself: `collection_card.card` is the card"


#: §5.5: "The page and the API are rendered from that function's result and
#: may not query." What still runs SQL in the two modules — none of it the
#: card — and the list ONLY GOES DOWN: a function that stops querying is
#: taken off, and a new query goes behind a reader in the layer that owns it.
QUERIES = {
    "surfaces/web.py": {"_recent_events_all", "_recent_events", "collection_embed_mode", "collection_resume",
               "collection_unfreeze", "collection_share", "collection_bundle_export"},
    "surfaces/admin_api.py": set(),
    "surfaces/api.py": {"stats", "status", "_langs_of", "events", "books", "book_detail", "reindex"},
}
SQL = ("execute", "executemany", "executescript")


@pytest.mark.parametrize("module", sorted(QUERIES))
def test_the_page_and_the_api_do_not_query(module):
    found = {fn for fn, calls in _calls(APP / module).items()
             if any(c.rsplit(".", 1)[-1] in SQL for c in calls)}
    assert found - QUERIES[module] == set(), \
        f"app/{module} runs SQL in {sorted(found - QUERIES[module])}: a surface renders what a reader returns"
    assert QUERIES[module] - found == set(), \
        f"no longer querying — take off the list: {sorted(QUERIES[module] - found)}"


def test_the_commands_route_takes_the_flag():
    """`GET /api/hold/collection/show?card=true`: a route for every command,
    a key for every flag (app/surfaces/api_commands.py) — the API returns the card
    because the command prints it."""
    from app.surfaces import api_commands as ac
    argv = ac.argv_for(*ac.resolve(["hold", "collection", "show"]), {"codex_id": NAME, "card": True})
    assert argv[:3] == ["hold", "collection", "show"] and "--card" in argv and argv[-1] == NAME
