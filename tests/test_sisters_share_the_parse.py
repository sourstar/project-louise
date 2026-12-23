"""Sisters share the PARSE as they share the text index (operator, 2026-12-20:
"se ne faccia uno solo"; 02 §2.7; app/hold/text_index.py `copies_parse`,
app/node/worker_rdf.py `copy_round`): a corpus is parsed once on the node,
by the sister that writes the index; the others copy what her parse wrote
and make their own catalogue rows and work_kind from it."""
import shutil
from pathlib import Path

import pytest

from app.engines import collections as collections_mod, discovery
from app.store import catalog, db, fts
from app.hold import parse_share, text_index
from app.node import worker, worker_embed, worker_rdf, worker_shared

FIXTURE_CORPUS = Path(__file__).parent / "fixtures" / "gutenberg-mini" / "corpus"
PARSED = ("title", "authors", "lang", "subjects", "bookshelves", "work", "rdf_done")


@pytest.fixture(autouse=True)
def _fresh():
    text_index.invalidate()
    text_index.reset_queues()
    yield
    text_index.close_writer_connections()
    text_index.invalidate()
    text_index.reset_queues()
    fts.close_all()
    catalog.close_all()


def _collection(root: Path, name: str, corpus: Path):
    (root / f"{name}.toml").write_text("", encoding="utf-8")
    return collections_mod.Collection(
        name=name, plugin="gutenberg", profile=None, embed_mode_default=None,
        corpus_dir=corpus, manifest_path=root / name / "state" / "manifest.sqlite",
        fts_dir=root / name / "index", lance_dir=root / name / "lance")


def _sisters(tmp_path, names=("alpha", "beta"), writer="alpha"):
    """Two held sisters over one corpus, nothing parsed, `writer`'s index shared."""
    root = tmp_path / "collections"
    root.mkdir()
    corpus = tmp_path / "corpus"
    shutil.copytree(FIXTURE_CORPUS, corpus)
    out = []
    for n in names:
        c = _collection(root, n, corpus)
        (root / n).mkdir()
        con = db.connect(c)
        discovery.sync_collection(con, c)
        con.commit()
        out.append((c, con))
    rel = f"{writer}/index"
    (root / rel).mkdir(parents=True, exist_ok=True)
    for n in names:
        if n != writer:
            text_index.write_placement(root, n, rel, "abc", writer=writer)
    text_index.invalidate()
    return root, out


def _parse_all(con, c):
    while True:
        r = con.execute("SELECT * FROM documents WHERE rdf_done=0 AND error IS NULL LIMIT 1").fetchone()
        if r is None:
            return
        assert worker._execute_step(con, c, "rdf", r) is True


def _select_and_parse(con, c):
    """As the worker's rounds do: her rdf selection, then the step."""
    while True:
        stage, row = worker_embed._next_book(con, db.get_scope(con), embed_allowed=False, collection=c)
        if stage != "rdf":
            return
        assert worker._execute_step(con, c, "rdf", row) is True


def _parsed(con):
    return {r["uid"]: tuple(r[k] for k in PARSED) for r in con.execute("SELECT * FROM documents")}


def test_the_writer_parses_once_and_the_reader_copies_her_parse_without_parsing(tmp_path, monkeypatch):
    root, [(a, acon), (b, bcon)] = _sisters(tmp_path)
    assert text_index.copies_parse(b) and not text_index.copies_parse(a)
    # the reader selects no rdf work at all: nothing is parsed twice
    assert worker_embed._next_book(bcon, db.get_scope(bcon), embed_allowed=False, collection=b)[0] is None
    assert worker_rdf.copy_round(bcon, b) is False                     # her writer parsed nothing yet
    assert bcon.execute("SELECT COUNT(*) FROM documents WHERE error IS NOT NULL").fetchone()[0] == 0
    parses = []
    real = worker_rdf.parallel.metadata_for_rows
    monkeypatch.setattr(worker_rdf.parallel, "metadata_for_rows",
                        lambda c, rows: parses.append(c.name) or real(c, rows))
    _parse_all(acon, a)
    assert set(parses) == {"alpha"}
    # her commits were pushed to the reader, who copies them
    assert worker_rdf.copy_round(bcon, b) is True
    assert _parsed(bcon) == _parsed(acon)
    assert all(v[-1] == 1 for v in _parsed(bcon).values())
    assert set(parses) == {"alpha"}, "the reader parsed nothing"
    # her own catalogue, keyed on her own rowids
    assert catalog.count(b) == bcon.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
    # and the copy reached her index copy's queue (her writer indexes next)
    assert worker._execute_step(acon, a, "fts", acon.execute(
        "SELECT * FROM documents WHERE fts_done=0 LIMIT 1").fetchone()) is True
    assert worker._fts_copy_round(bcon, b) is True


def test_a_reader_walks_her_pending_parse_once_without_any_push(tmp_path):
    root, [(a, acon), (b, bcon)] = _sisters(tmp_path)
    _parse_all(acon, a)
    text_index.reset_queues()                     # a restart: the pushes are lost
    text_index.walk_parse_again(b)
    assert worker_rdf.copy_round(bcon, b) is True
    assert bcon.execute("SELECT COUNT(*) FROM documents WHERE rdf_done=0").fetchone()[0] == 0
    assert worker_rdf.copy_round(bcon, b) is False    # walked: nothing more, no spin


def test_a_different_record_version_is_never_copied(tmp_path):
    root, [(a, acon), (b, bcon)] = _sisters(tmp_path)
    _parse_all(acon, a)
    acon.execute("UPDATE documents SET txt_hash='theirs', content_hash=NULL")
    acon.commit()
    bcon.execute("UPDATE documents SET txt_hash='mine', content_hash=NULL")
    bcon.commit()
    text_index.walk_parse_again(b)
    assert worker_rdf.copy_round(bcon, b) is False
    assert bcon.execute("SELECT COUNT(*) FROM documents WHERE rdf_done=1").fetchone()[0] == 0
    assert bcon.execute("SELECT COUNT(*) FROM documents WHERE error IS NOT NULL").fetchone()[0] == 0
    # SISTERS ARE NOT ALIGNED: a version no sister holds is hers to parse, once
    assert worker_embed._next_book(bcon, db.get_scope(bcon), embed_allowed=False, collection=b)[0] == "rdf"
    _select_and_parse(bcon, b)
    assert bcon.execute("SELECT COUNT(*) FROM documents WHERE rdf_done=0").fetchone()[0] == 0


def test_a_parse_the_writer_failed_is_not_copied_and_her_error_stays_hers(tmp_path):
    root, [(a, acon), (b, bcon)] = _sisters(tmp_path)
    _parse_all(acon, a)
    uid = acon.execute("SELECT uid FROM documents LIMIT 1").fetchone()[0]
    acon.execute("UPDATE documents SET error='broken' WHERE uid=?", (uid,))
    acon.commit()
    text_index.walk_parse_again(b)
    assert worker_rdf.copy_round(bcon, b) is True
    row = bcon.execute("SELECT rdf_done, error FROM documents WHERE uid=?", (uid,)).fetchone()
    assert tuple(row) == (0, None), "deferred, never an error of the reader's"


def test_the_writer_s_issues_are_copied_in_the_codes_a_parse_examines(tmp_path, monkeypatch):
    root, [(a, acon), (b, bcon)] = _sisters(tmp_path)
    _parse_all(acon, a)
    uid = acon.execute("SELECT uid FROM documents LIMIT 1").fetchone()[0]
    plugin = a.plugin_instance()
    from app.store import issues as issues_mod
    from app.engines import plugin_io
    codes = sorted(issues_mod.declared(plugin))
    checked = sorted(plugin_io.metadata_checks(plugin))
    if not checked:
        monkeypatch.setattr(plugin_io, "metadata_checks", lambda p: frozenset(codes[:1]))
        checked = codes[:1]
    examined, other = checked[0], next((c for c in codes if c not in checked), None)
    acon.execute("INSERT INTO issues VALUES (?,?,?,?,?)", (uid, examined, "seen", 1, 1))
    if other:
        acon.execute("INSERT INTO issues VALUES (?,?,?,?,?)", (uid, other, "full parse only", 1, 1))
    acon.commit()
    text_index.walk_parse_again(b)
    assert worker_rdf.copy_round(bcon, b) is True
    got = {tuple(r) for r in bcon.execute("SELECT uid, code, detail FROM issues")}
    assert got == {(uid, examined, "seen")}


def test_a_changed_language_sends_her_index_marks_back_to_the_copy(tmp_path):
    root, [(a, acon), (b, bcon)] = _sisters(tmp_path)
    _parse_all(acon, a)
    uid = acon.execute("SELECT uid FROM documents LIMIT 1").fetchone()[0]
    acon.execute("UPDATE documents SET lang='xx' WHERE uid=?", (uid,))
    acon.commit()
    bcon.execute("UPDATE documents SET fts_done=1, fts_version=1, lang='en' WHERE uid=?", (uid,))
    bcon.commit()
    text_index.walk_parse_again(b)
    assert worker_rdf.copy_round(bcon, b) is True
    row = bcon.execute("SELECT lang, fts_done FROM documents WHERE uid=?", (uid,)).fetchone()
    assert tuple(row) == ("xx", 0)


def test_a_withheld_reader_parses_on_her_own(tmp_path, monkeypatch):
    root, [(a, acon), (b, bcon)] = _sisters(tmp_path)
    text_index.write_placement(root, "beta", "alpha/index", "abc", writer="alpha")
    import json
    pf = text_index.placement_file(root, "beta")
    body = json.loads(pf.read_text())
    body["withheld"] = "her index identity no longer matches alpha's"
    pf.write_text(json.dumps(body))
    text_index.invalidate()
    assert text_index.role(b).withheld and not text_index.copies_parse(b)
    assert worker_rdf.copy_round(bcon, b) is False
    assert worker_embed._next_book(bcon, db.get_scope(bcon), embed_allowed=False, collection=b)[0] == "rdf"


def test_ingest_pending_says_no_parse_work_for_a_sister_that_copies(tmp_path):
    from app.node import worker_acquire
    root, [(a, acon), (b, bcon)] = _sisters(tmp_path)
    assert worker_acquire._ingest_pending(acon, a) is True
    assert worker_acquire._ingest_pending(bcon, b) is False
    assert worker_shared._copies_parse(b) and not worker_shared._copies_parse(None)


def test_the_reader_s_parse_queries_use_the_integer_key_or_the_uid_index(tmp_path):
    root, [(a, acon), (b, bcon)] = _sisters(tmp_path)
    for sql, args in ((text_index._P_ROW, ("u",)), (text_index._P_WALK, (0, 10, 5)),
                      (text_index._W_PARSE, ("u",))):
        plan = " ".join(r[-1] for r in bcon.execute("EXPLAIN QUERY PLAN " + sql, args))
        assert "TEMP B-TREE" not in plan and "SCAN documents" not in plan, plan


# ---- W3: the parse group, beyond a shared text index (app/hold/parse_share.py)

def _unplaced(tmp_path, monkeypatch, names=("alpha", "beta"), paused=()):
    """Sisters of one parse (the same parse key) with NO text index shared:
    different layers, say, so each writes her own index."""
    root = tmp_path / "collections"
    root.mkdir()
    corpus = tmp_path / "corpus"
    shutil.copytree(FIXTURE_CORPUS, corpus)
    out = []
    for n in names:
        c = _collection(root, n, corpus)
        (root / n).mkdir()
        con = db.connect(c)
        discovery.sync_collection(con, c)
        con.commit()
        out.append((c, con))
    held = [c for c, _ in out]
    monkeypatch.setattr(parse_share, "parse_key", lambda c: "one-parse")
    monkeypatch.setattr(parse_share, "_held", lambda: list(held))
    monkeypatch.setattr(parse_share, "_paused", lambda: set(paused))
    text_index.invalidate()
    return root, out


def test_sisters_of_one_parse_without_a_shared_index_parse_once(tmp_path, monkeypatch):
    root, [(a, acon), (b, bcon)] = _unplaced(tmp_path, monkeypatch)
    assert not text_index.role(b).reader                       # no index shared
    assert parse_share.group(b).writer == "alpha" and text_index.copies_parse(b)
    assert not text_index.copies_parse(a)
    assert worker_embed._next_book(bcon, db.get_scope(bcon), embed_allowed=False, collection=b)[0] is None
    _parse_all(acon, a)
    assert worker_rdf.copy_round(bcon, b) is True                # pushed by her sister's commits
    assert _parsed(bcon) == _parsed(acon)
    # her index is her own: her fts work is hers (no index copy)
    assert worker_embed._next_book(bcon, db.get_scope(bcon), embed_allowed=False, collection=b)[0] == "fts"


def test_a_paused_writer_leaves_the_parse_to_her_sister_and_takes_it_back(tmp_path, monkeypatch):
    root, [(a, acon), (b, bcon)] = _unplaced(tmp_path, monkeypatch, paused=("alpha",))
    assert parse_share.group(b).writer == "beta" and not text_index.copies_parse(b)
    _parse_all(bcon, b)
    monkeypatch.setattr(parse_share, "_paused", lambda: set())
    text_index.invalidate()
    assert parse_share.group(a).writer == "alpha"
    # her copy round runs before her own parse: what beta parsed is taken
    text_index.walk_parse_again(a)
    assert worker_rdf.copy_round(acon, a) is True
    assert acon.execute("SELECT COUNT(*) FROM documents WHERE rdf_done=0").fetchone()[0] == 0
    assert _parsed(acon) == _parsed(bcon)


def test_the_writer_is_the_first_free_name_never_a_reader_of_another_index(tmp_path):
    from types import SimpleNamespace as NS
    mk = lambda n: NS(name=n, manifest_path=tmp_path / n / "m.sqlite", fts_dir=None)   # noqa: E731
    a, b, c = mk("a"), mk("b"), mk("c")
    key = {"a": "k", "b": "k", "c": "k"}
    import app.hold.parse_share as ps
    orig = ps.parse_key
    try:
        ps.parse_key = lambda x: key[x.name]
        assert ps._compute(c, held=[a, b, c], paused=set()).writer == "a"
        assert ps._compute(c, held=[a, b, c], paused={"a"}).writer == "b"
        assert ps._compute(a, held=[a, b, c], paused={"a", "b", "c"}).writer is None
        key["b"] = "other"
        g = ps._compute(c, held=[a, b, c], paused=set())
        assert g.writer == "a" and g.names == ("a",)
        key["a"] = "third"
        assert ps._compute(c, held=[a, b, c], paused=set()).alone
    finally:
        ps.parse_key = orig


def test_a_collection_that_declares_validity_copies_its_statements_with_the_parse(tmp_path, monkeypatch):
    root, [(a, acon), (b, bcon)] = _unplaced(tmp_path, monkeypatch)
    from app.engines import validity
    monkeypatch.setattr(validity, "declared", lambda c: {"start": "x"})
    monkeypatch.setattr(validity, "today", lambda c: 20261220)
    assert text_index.copies_parse(b)
    _parse_all(acon, a)
    uids = [r[0] for r in acon.execute("SELECT uid FROM documents ORDER BY uid")]
    first, second = uids[0], uids[1]
    nid = {r[0]: r[1] for r in acon.execute("SELECT uid, native_id FROM documents")}
    acon.execute("BEGIN IMMEDIATE")
    validity.record(acon, first, nid[first], {
        "from": 20200101, "work": "W1", "start_basis": None, "has_text": True, "in_force": 1,
        "keys": ["K1", "K1b"], "closes": [("K9", 20250101)],
        "amends": [("K7", "art1", "", 20210101, "amends")], "changes_end": False}, day=20261220)
    acon.execute("COMMIT")
    # beta held an old version of `second`; alpha's parse states no start for it
    bcon.execute("BEGIN IMMEDIATE")
    validity.record(bcon, second, nid[second], {
        "from": 19990101, "work": "W2", "has_text": True, "keys": ["K2"], "closes": []}, day=20261220)
    bcon.execute("COMMIT")
    text_index.walk_parse_again(b)
    assert worker_rdf.copy_round(bcon, b) is True

    def held(con):
        return (con.execute("SELECT uid, work, valid_from, valid_to, has_text, in_force FROM validity "
                            "ORDER BY uid").fetchall(),
                con.execute("SELECT key, work FROM validity_works WHERE work='W1' ORDER BY key").fetchall(),
                con.execute("SELECT * FROM validity_closures ORDER BY key").fetchall(),
                con.execute("SELECT * FROM validity_amendments ORDER BY target").fetchall())
    assert [tuple(r) for part in held(bcon) for r in part] == [tuple(r) for part in held(acon) for r in part]
    assert bcon.execute("SELECT COUNT(*) FROM validity WHERE uid=?", (second,)).fetchone()[0] == 0


# ---- sisters not aligned: what no sister holds in that version is hers -----

def test_a_document_only_she_holds_is_hers_to_parse_and_nothing_else(tmp_path, monkeypatch):
    root, [(a, acon), (b, bcon)] = _unplaced(tmp_path, monkeypatch)
    uids = [r[0] for r in acon.execute("SELECT uid FROM documents ORDER BY uid")]
    mine = uids[0]
    acon.execute("DELETE FROM documents WHERE uid=?", (mine,))          # a slice alpha does not hold
    acon.commit()
    calls = []
    from app.engines import parallel
    real = parallel.metadata_for_rows

    def counting(collection, rows):
        calls.append((collection.name, [r["uid"] for r in rows]))
        return real(collection, rows)
    monkeypatch.setattr(parallel, "metadata_for_rows", counting)
    text_index.walk_parse_again(b)
    assert worker_rdf.copy_round(bcon, b) is False            # nothing to copy yet; hers is queued
    assert worker_embed._next_book(bcon, db.get_scope(bcon), embed_allowed=False, collection=b)[0] == "rdf"
    _select_and_parse(bcon, b)
    assert [u for n, us in calls if n == "beta" for u in us] == [mine]     # only hers parsed by her
    _parse_all(acon, a)
    assert worker_rdf.copy_round(bcon, b) is True                         # the rest, copied
    assert bcon.execute("SELECT COUNT(*) FROM documents WHERE rdf_done=0").fetchone()[0] == 0
    assert [u for n, us in calls if n == "beta" for u in us] == [mine]


def test_a_version_pending_at_her_sister_is_in_flight_and_waited_for(tmp_path, monkeypatch):
    root, [(a, acon), (b, bcon)] = _unplaced(tmp_path, monkeypatch)
    text_index.walk_parse_again(b)
    assert worker_rdf.copy_round(bcon, b) is False
    assert not text_index.has_own_parse(b)
    assert worker_embed._next_book(bcon, db.get_scope(bcon), embed_allowed=False, collection=b)[0] is None


def test_a_scan_that_adds_documents_walks_her_pending_parse_again(tmp_path, monkeypatch):
    root, [(a, acon), (b, bcon)] = _unplaced(tmp_path, monkeypatch)
    q = text_index._parse_queue_of(b.manifest_path)
    with q.lock:
        q.walk_due = False
    worker_shared._scanned_rows(b)
    with q.lock:
        assert q.walk_due and q.cursor == 0


def test_a_parse_walk_goes_on_past_windows_it_cannot_take_within_one_round(tmp_path, monkeypatch):
    """The index copy's walk defect, one layer down (2026-12-23): a window
    that took nothing ended the round before a WORKER_IDLE_SLEEP."""
    root, [(a, acon), (b, bcon)] = _sisters(tmp_path)
    _parse_all(acon, a)
    last = bcon.execute("SELECT MAX(rowid) FROM documents").fetchone()[0]
    bcon.execute("UPDATE documents SET rdf_done=1 WHERE rowid<?", (last,))   # only the last is pending
    bcon.commit()
    monkeypatch.setattr(text_index, "WALK_WINDOW", 1)
    text_index.reset_queues()
    text_index.walk_parse_again(b)
    assert worker_rdf.copy_round(bcon, b) is True, "one round reaches the last window"
    assert bcon.execute("SELECT rdf_done FROM documents WHERE rowid=?", (last,)).fetchone()[0] == 1
    monkeypatch.setattr(worker_rdf, "COPY_WALK_BUDGET_S", 0.0)
    text_index.walk_parse_again(b)
    assert worker_rdf.copy_round(bcon, b) is False, "nothing left: a bounded round"
