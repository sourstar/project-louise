"""ONE UNIT, ONE DOCUMENT (2026-11-21: EUR-Lex5 held 37,695 units twice).
A unit dated by its tree's work day while it held no Formex, re-formed into
Formex dated by its wrapper's OJ day, got a second id; discovery never
retired the first. Now: a new id at a unit retires the rows held at that
very locator under the ids the unit could have had (`superseded_ids`) — out
of every index, the validity row forgotten, tombstoned; and a repair pass
for what is held twice already (app/hold/identity.py)."""
from __future__ import annotations

import pytest

import shutil
from pathlib import Path

from app.engines import collections as collections_mod, discovery, unindexable
from app.store import db, fts
from app.hold import identity
from app.plugins.base import DiscoverState
from app.plugins.eurlex import SOURCE, rdf
from app.plugins.eurlex import source as src
from tests.acquire.test_eurlex_dump import FORMEX, MTD, _items
from tests.test_eurlex_package import _scoped

CELEX = FORMEX[0]
KEYS = ("seen", "added", "changed", "missing", "container_errors", "relocated", "resigned", "retired",
        "superseded", "withdrawn")


def _coll(tmp_path) -> collections_mod.Collection:
    return collections_mod.Collection(
        name="eu", plugin="eurlex", profile=None, embed_mode_default=None, corpus_dir=tmp_path / "corpus",
        manifest_path=tmp_path / "eu" / "manifest.db", fts_dir=tmp_path / "eu" / "fts",
        lance_dir=tmp_path / "eu" / "lancedb")


def _scan(con, coll):
    refs = [r for r in SOURCE.discover(DiscoverState(corpus_root=coll.corpus_dir)) if r.scope == "document"]
    counts = {k: 0 for k in KEYS}
    assert discovery._apply_batch(con, SOURCE, refs, counts, None, wait=True,
                                  withdraw=lambda c, uids: unindexable.withdraw_many(c, coll, uids),
                                  collection=coll)
    return refs, counts


def test_a_unit_that_gains_its_formex_keeps_one_document(tmp_path, isolated_config):
    coll = _coll(tmp_path)
    unit = coll.corpus_dir / src.unit_rel("it", CELEX)
    unit.mkdir(parents=True)
    (unit / rdf.TREE_FILE).write_bytes(_scoped((FX := FORMEX[2] / MTD).read_bytes()))
    (unit / "L_1972160IT.01000101.doc.html").write_bytes(b"<html><body><p>Articolo 1</p></body></html>")
    con = db.connect(coll)
    try:
        (old,), _ = _scan(con, coll)
        uid_old = f"eurlex:{old.native_id}"
        con.execute("UPDATE documents SET rdf_done=1, fts_done=1, lang='it' WHERE uid=?", (uid_old,))
        con.commit()
        fts.index_book("it", int(old.native_id), [{"id": f"{uid_old}:0:1", "chapter": "", "text": "Articolo 1"}],
                       coll)
        # re-formed: its Formex lands (as the per-unit pass lands a package's members)
        for n, b in _items(FORMEX[2]).items():
            (unit / n).write_bytes(b)
        (new,), counts = _scan(con, coll)
        assert new.native_id != old.native_id, "the wrapper's OJ day is not the tree's work day here"
        assert old.native_id in SOURCE.superseded_ids(new)
        assert counts["retired"] == 1 and counts["added"] == 1, counts
        rows = {r["uid"]: r for r in con.execute("SELECT uid, error, rdf_done, fts_done, in_scope FROM documents")}
        # KEPT AND DEGRADED, NOT AN ERROR (operator, 2026-11-29: "Keep the newer and mark it as degraded")
        assert rows[uid_old]["error"] is None and rows[uid_old]["in_scope"] == db.SCOPE_DEGRADED
        assert tuple(con.execute("SELECT by, why FROM degraded WHERE uid=?", (uid_old,)).fetchone()) == (
            f"eurlex:{new.native_id}", db.SUPERSEDED_WHY)
        uid_new = f"eurlex:{new.native_id}"
        assert rows[uid_new]["error"] is None and rows[uid_new]["in_scope"] == 1, "the newer is the record in use"
        assert (rows[uid_old]["rdf_done"], rows[uid_old]["fts_done"]) == (0, 0)
        assert fts.books_held("it", [int(old.native_id)], coll) == 0, "out of the text index"
        # a scan again changes nothing: one document, one tombstone
        _refs, again = _scan(con, coll)
        assert again["retired"] == 0 and again["added"] == 0
    finally:
        con.close()


def test_the_units_held_twice_already_are_repaired(tmp_path, isolated_config):
    """EUR-Lex5 as it stands: both rows live at one locator. The one the unit
    names now is kept; the other leaves every index and is tombstoned."""
    coll = _coll(tmp_path)
    unit = coll.corpus_dir / src.unit_rel("it", CELEX)
    shutil.copytree(FORMEX[2], unit, ignore=shutil.ignore_patterns("notice.xml", "LEG_MTD*"))
    con = db.connect(coll)
    try:
        (now,), _ = _scan(con, coll)
        stale = "1234567890123"
        con.execute("INSERT INTO documents(uid, source, native_id, path, rdf_done, fts_done) VALUES(?,?,?,?,1,1)",
                    (f"eurlex:{stale}", "eurlex", stale, now.locator))
        con.commit()
        counts, retire = identity.plan(con, SOURCE, log=lambda m: None)
        assert (counts["shared_units"], counts["retire"], counts["unresolved"]) == (1, 1, 0)
        assert retire == [(f"eurlex:{stale}", f"eurlex:{now.native_id}")]
        assert identity.apply(con, coll, retire) == 1
        err, scope = con.execute("SELECT error, in_scope FROM documents WHERE uid=?", (f"eurlex:{stale}",)).fetchone()
        assert err is None and scope == db.SCOPE_DEGRADED
        assert con.execute("SELECT by FROM degraded WHERE uid=?", (f"eurlex:{stale}",)).fetchone()[0] == \
            f"eurlex:{now.native_id}"
        assert identity.plan(con, SOURCE, log=lambda m: None)[0]["shared_units"] == 0, "repaired once"
    finally:
        con.close()


def test_a_unit_registered_by_the_worker_withdraws_its_old_row_too(tmp_path, isolated_config):
    """Architecture's review of #799 (2026-11-23): `register` (the history's
    adopt path) called `_apply_batch` with neither `withdraw` nor the
    collection: the retired row was tombstoned with its text-index rows
    left, and nothing repairs a tombstone. Now it withdraws from THIS
    collection's indexes, as a scan does."""
    coll = _coll(tmp_path)
    unit = coll.corpus_dir / src.unit_rel("it", CELEX)
    unit.mkdir(parents=True)
    (unit / rdf.TREE_FILE).write_bytes(_scoped((FORMEX[2] / MTD).read_bytes()))
    (unit / "L_1972160IT.01000101.doc.html").write_bytes(b"<html><body><p>Articolo 1</p></body></html>")
    con = db.connect(coll)
    try:
        (old,), _ = _scan(con, coll)
        uid_old = f"eurlex:{old.native_id}"
        con.execute("UPDATE documents SET rdf_done=1, fts_done=1, lang='it' WHERE uid=?", (uid_old,))
        con.commit()
        fts.index_book("it", int(old.native_id), [{"id": f"{uid_old}:0:1", "chapter": "", "text": "Articolo 1"}],
                       coll)
        for n, b in _items(FORMEX[2]).items():
            (unit / n).write_bytes(b)
        new = next(r for r in SOURCE.discover(DiscoverState(corpus_root=coll.corpus_dir)) if r.scope == "document")
        counts = discovery.register(con, coll, [new])
        assert counts["retired"] == 1 and counts["added"] == 1, counts
        assert fts.books_held("it", [int(old.native_id)], coll) == 0, "out of THIS collection's text index"
    finally:
        con.close()


def test_a_first_scan_never_asks_which_ids_a_unit_supersedes(tmp_path, isolated_config, monkeypatch):
    """Architecture's review of #799 (2026-11-23): `superseded_ids` was asked
    for every new ref — for EUR-Lex the package unpacked and the tree parsed
    again, doubling a first scan on its one thread — where a manifest empty
    when the scan began can hold no row under another id."""
    coll = _coll(tmp_path)
    unit = coll.corpus_dir / src.unit_rel("it", CELEX)
    shutil.copytree(FORMEX[2], unit, ignore=shutil.ignore_patterns("notice.xml", "LEG_MTD*"))
    asked = []
    real = type(SOURCE).superseded_ids
    monkeypatch.setattr(type(SOURCE), "superseded_ids", lambda self, ref: asked.append(ref) or real(self, ref))
    con = db.connect(coll)
    try:
        got = discovery.sync_collection(con, coll)
        assert got["added"] == 1 and asked == [], "a first scan: nothing to supersede, nothing asked"
        con.execute("UPDATE documents SET native_id='1', uid='eurlex:1'")      # a later scan meets a new id
        con.commit()
        discovery.sync_collection(con, coll)
        assert len(asked) == 1, "a held manifest: asked for the new id only"
    finally:
        con.close()


def test_a_row_the_worker_indexes_between_the_withdrawal_and_the_tombstone_is_withdrawn_again(tmp_path, isolated_config):
    """Architecture's review of #799, defect 7: the retirement is decided and
    withdrawn outside the write lock, so the worker's text-index stage could
    write the old row again before the tombstone commits. Withdrawn once
    more after the commit, from which no stage selects it."""
    coll = _coll(tmp_path)
    unit = coll.corpus_dir / src.unit_rel("it", CELEX)
    unit.mkdir(parents=True)
    (unit / rdf.TREE_FILE).write_bytes(_scoped((FORMEX[2] / MTD).read_bytes()))
    (unit / "L_1972160IT.01000101.doc.html").write_bytes(b"<html><body><p>Articolo 1</p></body></html>")
    con = db.connect(coll)
    try:
        (old,), _ = _scan(con, coll)
        uid_old = f"eurlex:{old.native_id}"
        con.execute("UPDATE documents SET rdf_done=1, fts_done=1, lang='it' WHERE uid=?", (uid_old,))
        con.commit()
        chunk = [{"id": f"{uid_old}:0:1", "chapter": "", "text": "Articolo 1"}]
        fts.index_book("it", int(old.native_id), chunk, coll)
        for n, b in _items(FORMEX[2]).items():
            (unit / n).write_bytes(b)
        calls = []

        def racing(c, uids):
            unindexable.withdraw_many(c, coll, uids)
            if not calls:
                fts.index_book("it", int(old.native_id), chunk, coll)   # the worker, in between
            calls.append(list(uids))
        refs = [r for r in SOURCE.discover(DiscoverState(corpus_root=coll.corpus_dir)) if r.scope == "document"]
        counts = {k: 0 for k in KEYS}
        assert discovery._apply_batch(con, SOURCE, refs, counts, None, wait=True, withdraw=racing, collection=coll)
        assert counts["retired"] == 1 and len(calls) == 2
        assert fts.books_held("it", [int(old.native_id)], coll) == 0, "nothing of the retired row is left"
    finally:
        con.close()


# ---- DEGRADED, NOT ERRORED (operator, 2026-11-29: "Keep the newer and mark it as degraded") -----

def test_a_degraded_duplicate_is_in_no_selection_and_no_error_count(tmp_path, isolated_config):
    coll = _coll(tmp_path)
    con = db.connect(coll)
    try:
        con.execute("INSERT INTO documents(uid, source, native_id, path) VALUES('eurlex:1','eurlex','1','/u')")
        con.execute("INSERT INTO documents(uid, source, native_id, path) VALUES('eurlex:2','eurlex','2','/u')")
        db.degrade(con, "eurlex:1", "eurlex:2")
        con.commit()
        assert con.execute("SELECT COUNT(*) FROM documents WHERE error IS NOT NULL").fetchone()[0] == 0
        assert [r[0] for r in con.execute("SELECT uid FROM documents WHERE in_scope=1")] == ["eurlex:2"]
        from app.engines import discovery
        discovery.apply_scope(con)
        assert con.execute("SELECT in_scope FROM documents WHERE uid='eurlex:1'").fetchone()[0] == \
            db.SCOPE_DEGRADED, "apply_scope widens 0 only: a degraded row stays out"
    finally:
        con.close()


@pytest.mark.parametrize("kept", [db.SCOPE_DEGRADED, db.SCOPE_HELD])
def test_a_narrowing_scope_never_sends_a_degraded_or_held_row_back_through_zero(tmp_path, isolated_config, kept):
    """Review, 2026-11-29: apply_scope's language and id narrowings set ANY
    row to 0, and the next pass widens 0 to 1 — a degraded duplicate (or a
    row held for rederive) back in every selection. They narrow in_scope=1
    alone now."""
    from app.engines import discovery
    coll = _coll(tmp_path)
    con = db.connect(coll)
    try:
        con.execute("INSERT INTO documents(uid, source, native_id, path, lang, in_scope) "
                    "VALUES('eurlex:1','eurlex','1','/u','hr',?)", (kept,))
        con.execute("INSERT INTO documents(uid, source, native_id, path, lang) VALUES('eurlex:2','eurlex','2','/u','it')")
        con.execute("INSERT INTO documents(uid, source, native_id, path, lang) VALUES('eurlex:3','eurlex','3','/u','hr')")
        db.set_scope(con, {**db.get_scope(con), "languages": ["it"], "book_ids": [1, 2]})
        for _ in range(2):                                # twice: the widening that followed a 0
            discovery.apply_scope(con)
        scope = dict(con.execute("SELECT uid, in_scope FROM documents").fetchall())
        assert scope == {"eurlex:1": kept, "eurlex:2": 1, "eurlex:3": 0}
    finally:
        con.close()


def test_a_degraded_row_revives_when_its_unit_gives_its_id_again(tmp_path, isolated_config):
    """The unit's form comes back to an id it had: that row is the document
    again — in scope, its `degraded` row gone."""
    coll = _coll(tmp_path)
    unit = coll.corpus_dir / src.unit_rel("it", CELEX)
    shutil.copytree(FORMEX[2], unit, ignore=shutil.ignore_patterns("notice.xml", "LEG_MTD*"))
    con = db.connect(coll)
    try:
        (now,), _ = _scan(con, coll)
        uid = f"eurlex:{now.native_id}"
        db.degrade(con, uid, "eurlex:999")
        con.commit()
        con.execute("UPDATE documents SET mtime=0 WHERE uid=?", (uid,))   # the unit seen as changed
        con.commit()
        _scan(con, coll)
        assert tuple(con.execute("SELECT in_scope, error FROM documents WHERE uid=?", (uid,)).fetchone()) == (1, None)
        assert con.execute("SELECT COUNT(*) FROM degraded WHERE uid=?", (uid,)).fetchone()[0] == 0
    finally:
        con.close()


def test_the_migration_degrades_old_superseded_errors_once(tmp_path, isolated_config):
    coll = _coll(tmp_path)
    con = db.connect(coll)
    try:
        con.execute("INSERT INTO documents(uid, source, native_id, path, error) VALUES('eurlex:1','eurlex','1','/u',"
                    "'superseded by eurlex:2: the same unit under another id (one unit, one document)')")
        con.execute("INSERT INTO documents(uid, source, native_id, path, error) VALUES('eurlex:3','eurlex','3','/v',"
                    "'a file is not the one its name says')")
        con.commit()
        assert db.migrate_superseded(con, window=1, apply=False)["degraded"] == 1
        assert con.execute("SELECT error FROM documents WHERE uid='eurlex:1'").fetchone()[0], "a count writes nothing"
        assert db.migrate_superseded(con, window=1)["degraded"] == 1
        assert tuple(con.execute("SELECT in_scope, error FROM documents WHERE uid='eurlex:1'").fetchone()) == (
            db.SCOPE_DEGRADED, None)
        assert tuple(con.execute("SELECT by, why FROM degraded WHERE uid='eurlex:1'").fetchone()) == (
            "eurlex:2", db.SUPERSEDED_WHY)
        assert con.execute("SELECT error FROM documents WHERE uid='eurlex:3'").fetchone()[0], "a fault stays one"
        assert db.migrate_superseded(con)["degraded"] == 0, "idempotent"
    finally:
        con.close()
