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
from app.hold import text_index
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


def test_a_withheld_reader_or_one_that_declares_validity_parses_on_her_own(tmp_path, monkeypatch):
    root, [(a, acon), (b, bcon)] = _sisters(tmp_path)
    from app.engines import validity
    monkeypatch.setattr(validity, "declared", lambda c: {"start": "x"})
    assert not text_index.copies_parse(b)
    assert worker_embed._next_book(bcon, db.get_scope(bcon), embed_allowed=False, collection=b)[0] == "rdf"
    monkeypatch.undo()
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
