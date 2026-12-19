"""The loader takes the root (docs/notes/architecture-layout.md §5.4).

`louise_root()` reads the environment. The surfaces and the daemon's entry
are where that belongs; below them a function that reads it cannot be
pointed at a copy of the node, at a test's folder or at a second node in one
process, and reads the node's own files whatever its caller meant.

TWO THINGS ARE HELD HERE:
  - the loader of one collection loads AT the root it is given;
  - the modules below the node layer that still read the ambient root are
    listed, so that none joins them and each that stops is struck off.
"""
from __future__ import annotations

import dataclasses
import re
import shutil
from pathlib import Path

from app.engines import collections as collections_mod
from app.hold import codex as cx
from tests.conftest import codex_collection
from tools import layout as lt

APP = Path(collections_mod.__file__).parents[1]


def _under(path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def test_a_collection_is_loaded_at_the_root_given(tmp_path, monkeypatch):
    """A copy of the node holds another Codex under the same name (here the
    same identity under another title, so the file's `codex` still names
    it). Until 2026-12-18 the loader read `louise_root()` and nothing else:
    pointed at the copy it would have loaded the node's own Codex."""
    node, copy, cfg = tmp_path / "node", tmp_path / "copy", tmp_path / "config"
    codex_collection("gutenberg", louise_root=node, config_dir=cfg)
    shutil.copytree(node / "collections", copy / "collections")
    theirs = copy / "collections" / "gutenberg" / "shard" / "codex.json"
    held = cx.loads(theirs.read_bytes())
    theirs.write_bytes(dataclasses.replace(
        held, descriptive=dataclasses.replace(held.descriptive, title="the copy's")).canonical())
    monkeypatch.setenv("LOUISE_ROOT", str(node))
    file = cfg / "collections" / "gutenberg.toml"

    here = collections_mod._load_one(file)
    there = collections_mod._load_one(file, node_root=copy)

    assert here.codex.descriptive.title == held.descriptive.title and _under(here.manifest_path, node)
    assert there.codex.descriptive.title == "the copy's", "the Codex of the root given"
    assert there.codex.collection_id == here.codex.collection_id
    paths = {f.name: getattr(there, f.name) for f in dataclasses.fields(there)
             if isinstance(getattr(there, f.name), Path)}
    assert {"manifest_path", "fts_dir", "lance_dir"} <= set(paths)
    astray = {k: v for k, v in paths.items() if _under(v, node)}
    assert not astray, f"loaded at the copy, and pointing into the node: {astray}"
    for k in ("manifest_path", "fts_dir", "lance_dir"):
        assert _under(paths[k], copy), (k, paths[k])


# ---- who still reads the ambient root --------------------------------------------------------

#: THE MODULES BELOW THE NODE LAYER THAT CALL `louise_root()` TODAY: 43 of the
#: 52 that call it (the other nine are surfaces and the daemon, whose
#: business it is; the note's 53 counted `config`, which only defines it).
#: A debt, not a licence: no module joins it, and one that stops reading the
#: environment is deleted from it. `collections` defines a `louise_root` of
#: its own and is listed for its calls.
READS_THE_AMBIENT_ROOT = {
    "share": {"share.gossip", "share.leading", "share.seeder", "share.transport"},
    "ask": {"ask.facets", "ask.figures", "ask.history", "ask.results", "ask.traverse", "ask.fillers",
            "ask.query_service", "ask.query_trace", "ask.speech", "ask.users", "ask.voiceprints"},
    "hold": {"hold.archive", "hold.collection_lock", "hold.copy_state", "hold.collection", "hold.deposit",
             "hold.records", "hold.sources", "hold.trust_file", "hold.workflow", "hold.record_source",
             "hold.shelf_mover"},
    "engines": {"acquire.cellar_listing", "acquire.cutoff_hold", "engines.collection_file",
                "engines.collections", "hold.cpu_reference", "hold.origin_run", "engines.licensing",
                "engines.model_evict", "engines.model_pins", "engines.oom_hold", "engines.own_unloads",
                "rage.card_record", "rage.settings", "engines.resident", "engines.run_check"},
    "store": {"store.node_state", "store.vector_place"},
    "format": set(),
}
ABOVE = ("surfaces", "node")
_CALL = re.compile(r"(?<!def )\blouise_root\(\)")


def _readers() -> dict[str, set[str]]:
    layout = lt.load()
    found: dict[str, set[str]] = {layer.name: set() for layer in layout.layers}
    for module in lt.modules():
        f = APP / (module.replace(".", "/") + ".py")
        if not f.is_file():
            f = APP / module.replace(".", "/") / "__init__.py"
        if _CALL.search(f.read_text(encoding="utf-8")):
            found[layout.owner(module).name].add(module)
    return found


def test_no_module_below_the_node_layer_starts_reading_the_ambient_root():
    found = _readers()
    assert sum(len(v) for v in found.values()) > 40, "the scan reads the code"
    for layer, listed in READS_THE_AMBIENT_ROOT.items():
        new = sorted(found[layer] - listed)
        assert not new, (f"{new} ({layer}) call louise_root(): below the node layer a function TAKES the "
                         f"root (architecture-layout.md §5.4). The surfaces and the daemon's entry read "
                         f"the environment and pass it down")
        gone = sorted(listed - found[layer])
        assert not gone, f"{gone} no longer read the ambient root: delete them from READS_THE_AMBIENT_ROOT"
    assert set(found) == set(READS_THE_AMBIENT_ROOT) | set(ABOVE), "a layer was added: say which side it is on"


def test_the_count_only_goes_down():
    """43 on 2026-12-18. Lower it with the list; it is never raised."""
    assert sum(len(v) for v in READS_THE_AMBIENT_ROOT.values()) <= 43
