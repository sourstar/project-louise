"""COLLECTION STATES (operator, 2026-11-29; 07 §7.8 `state`;
docs/notes/collection-states.md). Online — `ready`, `lazy` — or offline —
`shelved`, `boxed`. Offline is kept the way a lock keeps it (not searched by
anyone, nothing fetched or processed, its models not loaded, only renamed,
exported or removed, its state changed), and unlike a lock it still SEEDS
(the operator's Q3). Step 1: the state, honoured; no bytes move yet."""
import argparse

import pytest

from app.engines import collection_file
from app.hold import collection_lock
from app.surfaces import louise
from app.engines import collections as collections_mod
from tests.test_collection_lock import node  # noqa: F401 — the fixture


def test_state_is_one_of_four(node):  # noqa: F811
    _, path, write = node
    for s in collections_mod.STATES:
        write(f'state = "{s}"\n')
        assert collections_mod._load_one(path).state == s
    write('state = "parked"\n')
    with pytest.raises(ValueError, match="state is one of ready, lazy, shelved, boxed"):
        collections_mod._load_one(path)


@pytest.mark.parametrize("state", ["ready", "lazy"])
def test_an_online_collection_is_served(node, state):  # noqa: F811
    _, _, write = node
    write(f'state = "{state}"\n')
    assert [c.name for c in collections_mod.load_all()] == ["gutenberg"]
    assert collections_mod.load_locked() == [] and collections_mod.load_offline() == []
    assert not collections_mod.is_locked("gutenberg")


@pytest.mark.parametrize("state", ["shelved", "boxed"])
def test_an_offline_collection_is_held_kept_and_said(node, state):  # noqa: F811
    _, _, write = node
    write(f'state = "{state}"\n')
    assert collections_mod.load_all() == [], "searched by nobody, nothing run for it"
    (r,) = collections_mod.refusals()
    assert f"offline ({state})" in r.reason and "still seeds" in r.reason
    assert "hold collection state gutenberg ready" in r.reason
    assert [c.name for c in collections_mod.load_offline()] == ["gutenberg"]
    assert [c.name for c in collections_mod.load_locked()] == ["gutenberg"]
    assert collections_mod.is_locked("gutenberg") and not collections_mod.has_lock("gutenberg")


def test_set_state_writes_the_one_line_and_keeps_the_rest(node):  # noqa: F811
    _, path, write = node
    write()
    said = collection_lock.set_state("gutenberg", "shelved")
    assert said["state"] == "shelved" and "offline (shelved)" in said["says"]
    text = path.read_text(encoding="utf-8")
    assert 'state = "shelved"' in text and 'title = "PG"' in text and "share = true" in text
    assert collections_mod.load_all() == []
    assert collection_lock.set_state("gutenberg", "shelved")["says"] == "gutenberg was already shelved"
    collection_lock.set_state("gutenberg", "boxed")            # offline to offline: allowed
    said = collection_lock.set_state("gutenberg", "lazy")
    assert "online" in said["says"]
    assert [c.name for c in collections_mod.load_all()] == ["gutenberg"]
    with pytest.raises(collection_lock.LockRefused, match="state is one of"):
        collection_lock.set_state("gutenberg", "parked")


def test_a_rewrite_carries_the_state(node):  # noqa: F811
    """A rewrite that dropped it would bring an offline collection back online."""
    _, path, write = node
    write('state = "boxed"\n')
    collection_file.rewrite(collections_mod._load_one(path), title="other")
    assert collections_mod._load_one(path).state == "boxed"


def test_an_offline_file_changes_only_by_its_state_lock_name_and_seeding(node):  # noqa: F811
    """Its seeding too since 2026-12-17 (the operator: "Boxed collections can
    be seeded or not, it shall be selectable in the archive tab";
    `collection_file.OFFLINE_SETTABLE`, 07 §7.8): offline still seeds as
    `share` says. Everything else stays refused."""
    _, path, write = node
    write('state = "shelved"\n')
    before = path.read_text(encoding="utf-8")
    with pytest.raises(collection_file.SetRefused, match="offline"):
        collection_file.set_values("gutenberg", {"embed": "none"})
    with pytest.raises(collection_file.SetRefused, match="offline"):
        collection_file.set_values("gutenberg", {"share": "false", "embed": "none"})
    assert path.read_text(encoding="utf-8") == before
    assert collection_file.set_values("gutenberg", {"share": "true"})["share"] is True
    assert collections_mod._load_one(path).share is True
    collection_file.set_values("gutenberg", {"title": "kept"})
    collection_file.set_values("gutenberg", {"locked": "true"})
    assert collections_mod.has_lock("gutenberg")
    # brought online and unlocked in one call, with more: allowed
    collection_file.set_values("gutenberg", {"state": "ready", "locked": "false", "share": "false"})
    c = collections_mod._load_one(path)
    assert (c.state, c.locked, c.share) == ("ready", False, False)


def test_going_offline_asks_the_lock_s_refusals(node, monkeypatch):  # noqa: F811
    """Offline, the writer of TWO sisters' text index would stop indexing for
    one of them: refused, nothing written, in the words of the act asked. ONE
    reader is no refusal since 2026-12-25 (operator, "A"): the worker's mover
    hands her the index (tests/test_shelf_hand_over.py)."""
    from app.hold import text_index
    _, path, write = node
    write()
    before = path.read_text(encoding="utf-8")
    monkeypatch.setattr(text_index, "readers", lambda root, name: ["gutenberg-nemo", "gutenberg-qi"])
    with pytest.raises(collection_lock.LockRefused, match="Offline, gutenberg would stop indexing") as e:
        collection_lock.set_state("gutenberg", "shelved")
    assert "take gutenberg-nemo, gutenberg-qi offline as well" in str(e.value)
    assert path.read_text(encoding="utf-8") == before
    monkeypatch.setattr(text_index, "readers", lambda root, name: ["gutenberg-nemo"])
    assert collection_lock.set_state("gutenberg", "shelved", dry_run=True)["dry_run"]


def test_coming_online_is_refused_while_its_index_writer_is_offline(node, monkeypatch):  # noqa: F811
    _, _, write = node
    write('state = "shelved"\n')
    monkeypatch.setattr(collection_lock, "index_writer", lambda name, root=None: "gutenberg-ur")
    monkeypatch.setattr(collections_mod, "is_locked", lambda n: n in ("gutenberg", "gutenberg-ur"))
    real = collections_mod.state_in_file
    monkeypatch.setattr(collections_mod, "state_in_file",
                        lambda n: "shelved" if n == "gutenberg-ur" else real(n))
    with pytest.raises(collection_lock.LockRefused, match="state gutenberg-ur ready"):
        collection_lock.set_state("gutenberg", "ready")


def test_an_offline_collection_still_seeds_and_a_locked_one_does_not(node, monkeypatch):  # noqa: F811
    from app.store import db
    from app.share import seeder
    _, _, write = node
    monkeypatch.setattr(db, "connect", lambda c: object())
    monkeypatch.setattr(seeder, "_annotation_cons", {})
    write('state = "shelved"\n')
    got, cons = seeder.with_annotations([], {})
    assert [c.name for c in got] == ["gutenberg"] and "gutenberg" in cons, "Q3: it still seeds"
    write('state = "shelved"\nlocked = true\n')
    got, _ = seeder.with_annotations([], {})
    assert got == [], "locked as well: not shared (operator, 2026-11-27)"


def _ns(fn, collection, **kw):
    return argparse.Namespace(fn=fn, collection=collection, root=None, **kw)


def test_a_command_on_an_offline_collection_is_refused_but_its_state(node, monkeypatch):  # noqa: F811
    _, _, write = node
    write('state = "boxed"\n')
    monkeypatch.setattr(louise.col, "name_of", lambda root, ref, **kw: ref)
    why = louise._locked_refusal(_ns(louise.cmd_vectors_build, "gutenberg"))
    assert why and "gutenberg is offline (boxed)" in why and "state gutenberg ready" in why
    for fn in (louise.cmd_collection_state, louise.cmd_collection_rename, louise.cmd_config_show):
        assert louise._locked_refusal(_ns(fn, "gutenberg")) is None, fn.__name__


def test_the_state_command(node, monkeypatch, capsys):  # noqa: F811
    _, path, write = node
    write()
    monkeypatch.setattr(louise.col, "name_of", lambda root, ref, **kw: ref)
    assert louise.main(["hold", "collection", "state", "gutenberg", "shelved"]) == 0
    assert collections_mod._load_one(path).state == "shelved"
    assert louise.main(["hold", "collection", "state", "gutenberg", "ready"]) == 0
    assert collections_mod._load_one(path).state == "ready"


def test_node_show_names_the_offline_state(node, monkeypatch):  # noqa: F811
    from app.node import node_show
    _, _, write = node
    write('state = "shelved"\n')
    rows = [r for r in node_show.show()["collections"] if r["name"] == "gutenberg"]
    assert rows and rows[0]["state"] == "offline (shelved)"


def test_a_search_naming_an_offline_collection_says_it_is_offline(node):  # noqa: F811
    from fastapi import HTTPException

    from app.ask import query_service
    _, _, write = node
    write('state = "shelved"\n')
    with pytest.raises(HTTPException) as e:
        query_service.resolve_collections(["gutenberg"])
    assert e.value.status_code == 409 and "offline" in e.value.detail


# ---- step 2: ready and lazy move the vector table (2026-11-29) -------------------

def _table_on(monkeypatch, root_tier: str):
    from app.store import vector_place
    monkeypatch.setattr(vector_place, "hot_applies", lambda root: True)
    monkeypatch.setattr(vector_place, "tier", lambda path: root_tier)
    monkeypatch.setattr(vector_place, "plan", lambda root, name, to: {
        "say": f"{name}: 1 GiB from {root_tier} to {to}", "room": {"enough": True}})


def test_lazy_without_apply_says_the_move_it_needs(node, monkeypatch, capsys):  # noqa: F811
    root, path, write = node
    write()
    (root / "collections" / "gutenberg" / "lance").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(louise.col, "name_of", lambda root, ref, **kw: ref)
    _table_on(monkeypatch, "hot")
    assert louise.main(["hold", "collection", "state", "gutenberg", "lazy"]) == 0
    assert collections_mod._load_one(path).state == "lazy"
    out = capsys.readouterr()
    assert "louise hold collection state gutenberg lazy --apply" in out.out
    assert "1 GiB from hot to lazy" in out.err


def test_apply_is_refused_unless_the_collection_is_paused(node, monkeypatch, capsys):  # noqa: F811
    from app.store import node_state
    root, path, write = node
    write()
    (root / "collections" / "gutenberg" / "lance").mkdir(parents=True, exist_ok=True)
    before = path.read_text(encoding="utf-8")
    monkeypatch.setattr(louise.col, "name_of", lambda root, ref, **kw: ref)
    _table_on(monkeypatch, "hot")
    monkeypatch.setattr(node_state, "paused_collections", lambda *a, **k: set())
    monkeypatch.setattr(node_state, "worker_state", lambda *a, **k: "running")
    assert louise.main(["hold", "collection", "state", "gutenberg", "lazy", "--apply"]) == 2
    assert "louise node pause gutenberg" in capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == before, "nothing written"


def test_apply_moves_the_table_where_the_state_says(node, monkeypatch, capsys):  # noqa: F811
    from app.store import node_state, vector_place
    from app.hold import records as rec
    root, path, write = node
    write()
    (root / "collections" / "gutenberg" / "lance").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(louise.col, "name_of", lambda root, ref, **kw: ref)
    monkeypatch.setattr(louise.col, "resolve", lambda root, ref, **kw: (ref, None))
    monkeypatch.setattr(louise, "_take_write_lock", lambda *a, **k: None)
    monkeypatch.setattr(rec, "_local_collection", lambda root, name, codex: None)
    _table_on(monkeypatch, "lazy")
    monkeypatch.setattr(node_state, "paused_collections", lambda *a, **k: {"gutenberg"})
    moved = []
    monkeypatch.setattr(vector_place, "move", lambda root, name, to, **kw: moved.append((name, to)) or
                        {"collection": name, "moved": True, "tier": to})
    assert louise.main(["hold", "collection", "state", "gutenberg", "ready", "--apply"]) == 0
    assert moved == [("gutenberg", "hot")], "ready is the Lance root"
    assert collections_mod._load_one(path).state == "ready"


@pytest.mark.parametrize("extra", ['state = "shelved"\n', 'state = "boxed"\n', "locked = true\n"])
def test_a_collection_kept_on_purpose_is_said_and_is_no_fault(node, extra):  # noqa: F811
    """A deploy's staging asserts `faults()` empty, never `refusals()`: a
    shelved or boxed collection is the operator's act (Normattiva-DAR boxed,
    2026-12-03, stopped 4989962c's staging at step 3)."""
    _, path, write = node
    write(extra)
    collections_mod.load_all()
    (r,) = collections_mod.refusals()
    assert r.kept and collections_mod.faults() == ()
    (path.parent / "nocodex.toml").write_text('title = "no Codex named"\n', encoding="utf-8")
    collections_mod.load_all()
    assert {x.name for x in collections_mod.refusals()} == {"gutenberg", "nocodex"}
    assert [x.name for x in collections_mod.faults()] == ["nocodex"], "a file naming no Codex is a fault"


def test_the_staging_check_asserts_faults_not_refusals():
    from pathlib import Path
    script = (Path(__file__).resolve().parents[1] / "deploy" / "16f" / "deploy-louise-madlad-t5.sh").read_text()
    step3 = script[script.index('say "3. the live config loads'):script.index('say "4')]
    assert "assert not c.faults(), c.faults()" in step3 and "assert not c.refusals()" not in step3
