"""THE TEXT INDEX HANDED OVER AT SHELVING (operator, 2026-12-25, "A";
architecture's verdict the same day). A writer whose index one sister reads
may go offline: the worker's mover RENAMES its language groups into hers
before the folder moves, journalled, and she writes it from then on; back
online, it reads hers (`text_index.share`), only the documents that differ
reset. Two readers are still refused, a lock still refuses, and a fetch is
handed over only where a served sister would take it.

On real manifests and real tantivy indexes (tests/test_text_index.py's
helpers): RULE 1's shape — nothing copied, nothing indexed again."""
from __future__ import annotations

import dataclasses
import os
import types
from pathlib import Path

import pytest

from app.engines import collections as collections_mod
from app.hold import collection_lock, shelf_mover, text_index
from app.node import worker
from app.store import fts
from tests.test_text_index import _discovered, _fresh, _pending, _share  # noqa: F401


def _pair(tmp_path, monkeypatch):
    """alpha writes, beta reads alpha's index; alpha has indexed one document
    and beta copied its mark. alpha is the one going offline."""
    root, [(a, acon), (b, bcon)] = _discovered(tmp_path)
    _share(root, ["alpha", "beta"], "alpha")
    assert worker._execute_step(acon, a, "fts", _pending(acon)) is True
    assert worker._fts_copy_round(bcon, b) is True
    monkeypatch.setattr(text_index, "identity", lambda c: "abc")
    monkeypatch.setattr(shelf_mover, "_served_or_kept",
                        lambda name: ([b], a) if name == "alpha" else ([a], b))
    return root, a, acon, b, bcon


def _a_new_book(b, bcon, native="10004"):
    """A book the origin gives while alpha is offline: discovered by beta alone."""
    from app.engines import discovery
    src = next(p for p in Path(b.corpus_dir).iterdir() if p.is_dir())
    dst = Path(b.corpus_dir) / native
    dst.mkdir()
    for f in src.iterdir():
        (dst / f.name.replace(src.name, native)).write_bytes(f.read_bytes().replace(src.name.encode(), native.encode()))
    discovery.sync_collection(bcon, b)
    bcon.execute("UPDATE documents SET rdf_done=1")
    bcon.commit()


def _marks(con):
    return {r[0]: tuple(r[1:]) for r in con.execute(
        "SELECT uid, fts_done, fts_version, entity_version, chunks, tokens FROM documents")}


def _inodes(d):
    return {g.name: os.stat(g / "meta.json").st_ino for g in text_index.group_dirs(d)}


def test_shelving_renames_the_groups_and_she_writes_them_from_then_on(tmp_path, monkeypatch):
    root, a, acon, b, bcon = _pair(tmp_path, monkeypatch)
    before, marks = _inodes(root / "alpha" / "index"), _marks(bcon)
    assert before and shelf_mover._index_owed(root, "alpha")
    said: list[str] = []
    rec = shelf_mover._hand_index(root, "alpha", said.append)
    assert rec["to"] == "beta" and rec["done"] and rec["reset"] == 0
    assert _inodes(root / "beta" / "index") == before, "RENAMED, never copied: the same files"
    assert text_index.group_dirs(root / "alpha" / "index") == []
    assert text_index.placement(root, "beta") is None and text_index.writes(b)
    assert _marks(bcon) == marks, "her marks are its writer's: nothing to index again"
    assert not shelf_mover._index_owed(root, "alpha")
    assert any("handed to beta" in m for m in said)


def test_a_document_taken_in_while_her_ancestor_is_offline_is_indexed_by_her(tmp_path, monkeypatch):
    root, a, acon, b, bcon = _pair(tmp_path, monkeypatch)
    shelf_mover._hand_index(root, "alpha", lambda m: None)
    writes = []
    real = fts.index_books
    monkeypatch.setattr(fts, "index_books", lambda entries, collection=None:
                        writes.append(collection.name) or real(list(entries), collection))
    _a_new_book(b, bcon)
    row = _pending(bcon)
    assert row is not None
    assert worker._execute_step(bcon, b, "fts", row) is True
    assert writes == ["beta"], "she writes her own index now"
    assert bcon.execute("SELECT fts_done FROM documents WHERE uid=?", (row["uid"],)).fetchone()[0] == 1


def test_unshelving_reads_her_index_and_resets_only_what_differs(tmp_path, monkeypatch):
    root, a, acon, b, bcon = _pair(tmp_path, monkeypatch)
    shelf_mover._hand_index(root, "alpha", lambda m: None)
    # beta takes in and indexes one more while alpha is offline; alpha's manifest stands still
    _a_new_book(b, bcon)
    assert worker._execute_step(bcon, b, "fts", _pending(bcon)) is True
    alpha_before = _marks(acon)
    indexed_before = {u for u, m in alpha_before.items() if m[0] == 1}
    # back online
    monkeypatch.setattr(collections_mod, "state_in_file", lambda n: "ready")
    out = shelf_mover._take_back_index(root, "alpha", lambda m: None)
    assert out == {"reads": "beta/index"}
    assert text_index.placement(root, "alpha")["dir"] == "beta/index"
    assert not text_index.writes(a), "the writer stays with her (sticky)"
    after = _marks(acon)
    assert {u for u, m in after.items() if m[0] == 1} == indexed_before, \
        "the one alpha had indexed is the same version there: kept, nothing indexed again"
    assert not shelf_mover._handed(root, "alpha").exists()
    # and, once alpha takes in the same book, a copy round brings its mark: never an index write
    from app.engines import discovery
    discovery.sync_collection(acon, a)
    acon.execute("UPDATE documents SET rdf_done=1")
    acon.commit()
    assert worker._fts_copy_round(acon, a) is True
    assert sum(m[0] for m in _marks(acon).values()) == len(indexed_before) + 1


def test_with_no_served_sister_back_online_it_indexes_on_its_own(tmp_path, monkeypatch):
    root, a, acon, b, bcon = _pair(tmp_path, monkeypatch)
    shelf_mover._hand_index(root, "alpha", lambda m: None)
    monkeypatch.setattr(shelf_mover, "_served_or_kept", lambda name: ([], a))    # beta forgotten or offline
    out = shelf_mover._take_back_index(root, "alpha", lambda m: None)
    assert out["own"] and out["reset"] == 3
    assert text_index.placement(root, "alpha") is None and text_index.writes(a)
    assert sum(m[0] for m in _marks(acon).values()) == 0


def test_a_crash_at_each_act_resumes_from_the_journal(tmp_path, monkeypatch):
    root, a, acon, b, bcon = _pair(tmp_path, monkeypatch)
    groups = _inodes(root / "alpha" / "index")
    # 1. cut after the journal, before any rename
    real = text_index.hand_over
    monkeypatch.setattr(text_index, "hand_over", lambda *a_, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        shelf_mover._hand_index(root, "alpha", lambda m: None)
    rec = shelf_mover._read_handed(root, "alpha")
    assert rec == {**rec, "to": "beta", "done": False}, "durable before the first rename"
    assert shelf_mover._index_owed(root, "alpha")
    # 2. cut after the renames, before `done`
    monkeypatch.setattr(text_index, "hand_over", real)
    writes = []
    real_write = shelf_mover._write_handed

    def cut_at_done(root_, name, r):
        if r.get("done"):
            writes.append(r)
            raise KeyboardInterrupt()
        real_write(root_, name, r)
    monkeypatch.setattr(shelf_mover, "_write_handed", cut_at_done)
    with pytest.raises(KeyboardInterrupt):
        shelf_mover._hand_index(root, "alpha", lambda m: None)
    assert _inodes(root / "beta" / "index") == groups and shelf_mover._index_owed(root, "alpha")
    monkeypatch.setattr(shelf_mover, "_write_handed", real_write)
    rec = shelf_mover._hand_index(root, "alpha", lambda m: None)
    assert rec["done"] and rec["to"] == "beta" and _inodes(root / "beta" / "index") == groups
    # 3. back online, cut after the share, before the record goes
    monkeypatch.setattr(collections_mod, "state_in_file", lambda n: "ready")
    real_unlink = type(shelf_mover._handed(root, "alpha")).unlink
    monkeypatch.setattr(type(shelf_mover._handed(root, "alpha")), "unlink",
                        lambda self, missing_ok=False: (_ for _ in ()).throw(KeyboardInterrupt())
                        if self.name == "alpha.handed" else real_unlink(self, missing_ok=missing_ok))
    with pytest.raises(KeyboardInterrupt):
        shelf_mover._take_back_index(root, "alpha", lambda m: None)
    monkeypatch.undo()
    monkeypatch.setattr(text_index, "identity", lambda c: "abc")
    monkeypatch.setattr(shelf_mover, "_served_or_kept", lambda name: ([b], a))
    marks = _marks(acon)
    assert shelf_mover._take_back_index(root, "alpha", lambda m: None) == {"reads": "beta/index"}
    assert _marks(acon) == marks, "the second share resets nothing more"
    assert not shelf_mover._handed(root, "alpha").exists()


def test_the_shelf_takes_one_reader_and_refuses_two_and_a_lock_refuses_one(monkeypatch):
    monkeypatch.setattr(collection_lock, "sisters_fetched_for", lambda name: [])
    monkeypatch.setattr(collection_lock, "sisters_reading", lambda name, root=None: ["gutenberg-nemo"])
    offline = ("Offline", "take {who} offline as well")
    assert collection_lock.why_not_lock("gutenberg", act=offline) is None
    assert "unshare gutenberg-nemo" in collection_lock.why_not_lock("gutenberg"), "a lock still refuses"
    monkeypatch.setattr(collection_lock, "sisters_reading", lambda name, root=None: ["nemo", "qi"])
    assert "read by nemo, qi" in collection_lock.why_not_lock("gutenberg", act=offline)


def _fetching_pair(stated: bool):
    """gutenberg fetches its folder; nemo, her case-J sister on it, either
    stating `acquire_enabled = false` or stating nothing."""
    cid_g, cid_n = "sha256:" + "a" * 64, "sha256:" + "b" * 64
    base = collections_mod.Collection(
        name="gutenberg", plugin="gutenberg", profile=None, embed_mode_default=None,
        corpus_dir="/corpora/gutenberg", manifest_path="/x/m", fts_dir="/x/i", lance_dir="/x/l",
        acquire_enabled=True)
    g = dataclasses.replace(base, codex=types.SimpleNamespace(collection_id=cid_g, derived_from=None))
    n = dataclasses.replace(base, name="gutenberg-nemo", acquire_enabled=not stated, acquire_stated=stated,
                            codex=types.SimpleNamespace(collection_id=cid_n, derived_from=cid_g))
    return g, n


@pytest.mark.parametrize("stated", [False, True])
def test_a_fetch_is_handed_over_only_where_a_served_sister_takes_it(monkeypatch, stated):
    g, n = _fetching_pair(stated)
    monkeypatch.setattr(collections_mod, "coming_back", lambda name: False)
    judged = {c.name: c for c in collections_mod._one_acquirer([g, n])}
    assert not judged["gutenberg-nemo"].acquire_enabled, "served, her ancestor fetches"
    monkeypatch.setattr(collections_mod, "load_all",
                        lambda skip_unreadable=False: ([g, n], []) if skip_unreadable else [g, n])
    monkeypatch.setattr(collections_mod, "load_locked", lambda: [])
    monkeypatch.setattr(collection_lock, "sisters_reading", lambda name, root=None: [])
    monkeypatch.setattr(collection_lock, "sisters_fetched_for", lambda name: ["gutenberg-nemo"])
    why = collection_lock.why_not_lock("gutenberg", act=("Offline", "take {who} offline as well"))
    if stated:
        assert "stop fetching for her" in why, "her file says false: the folder would be left to nobody"
    else:
        assert why is None
        off = dataclasses.replace(g, state="shelved")
        judged = {c.name: c for c in collections_mod._one_acquirer([off, n])}
        assert judged["gutenberg-nemo"].acquire_enabled, "she fetches while it is offline"
    # a LOCKED ancestor keeps her folder (collection-lock.md §4)
    locked = dataclasses.replace(g, locked=True)
    assert not {c.name: c for c in collections_mod._one_acquirer([locked, n])}["gutenberg-nemo"].acquire_enabled


@pytest.mark.parametrize("state", ["shelved", "boxed"])
def test_the_mover_hands_over_before_a_prune_and_without_an_archive_root(tmp_path, monkeypatch, state):
    """No archive root: the folder stays where it is, and her index is handed
    over all the same; a box prunes only what is left, never her index."""
    import threading
    from app.hold import shelf
    root, a, acon, b, bcon = _pair(tmp_path, monkeypatch)
    groups = _inodes(root / "alpha" / "index")
    monkeypatch.setattr(shelf, "archive_root", lambda: None)
    assert shelf_mover.needs(root, "alpha", state), "owed with no archive root too"
    until = shelf_mover._Until(threading.Event(), "alpha", True)
    out = shelf_mover._out(root, "alpha", state, until, lambda m: None, None)
    assert out["text_index"]["to"] == "beta" and _inodes(root / "beta" / "index") == groups
    assert not shelf_mover.needs(root, "alpha", "shelved")
