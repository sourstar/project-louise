"""Parser 7's supersede rule and the dump pass read ONE article rule.

wikipedia.next, 2026-12-14: `_superseded` asked only whether the run's
multistream index listed an archive article's page, while the dump pass also
asked whether its title was an article (`namespace_prefixes`). 586 archive
articles the run had moved into `Wikipedia:` or `Portal:` were degraded for
a dump twin no scan lists: in neither layer, out of the records. The stream
index now carries `article` (source.is_article on the index title), and
`tools/wikipedia_supersede.py` puts such rows back in layer 1."""
from __future__ import annotations

import bz2

import pyarrow.parquet as pq
import pytest

from app.engines import collections as collections_mod
from app.store import db
from app.plugins.base import DiscoverState
from app.plugins.wikipedia import SOURCE, archive, stream_index
from app.plugins.wikipedia import source as wsrc
from app.plugins.wikipedia.ids import DUMP_BASE, native_id_of
from app.ask.superseded import SERVED_WHY
from tests.test_wikipedia_two_sources import DUMP, _rows
from tools import wikipedia_supersede as tool

EN = "en"
SITEINFO = ('<mediawiki xml:lang="en"><siteinfo><dbname>enwiki</dbname><namespaces>'
            '<namespace key="0" case="first-letter" />'
            '<namespace key="4" case="first-letter">Wikipedia</namespace>'
            '<namespace key="100" case="first-letter">Portal</namespace>'
            '<namespace key="118" case="first-letter">Draft</namespace>'
            '</namespaces></siteinfo>\n')
#: the run: 10 and 11 still articles, 12 and 13 moved out of the articles
#: since the archive, 20 new; "Star Trek: Voyager" is an article with a colon
RUN = [(10, 0, "Moon"), (11, 0, "Sun"), (12, 4, "Wikipedia:Gone"), (13, 100, "Portal:Lists"),
       (14, 0, "Star Trek: Voyager"), (20, 0, "Cheese")]
ARCHIVE = (10, 11, 12, 13, 14)


def _page(pid: int, ns: int, title: str) -> str:
    return (f"<page><title>{title}</title><ns>{ns}</ns><id>{pid}</id><revision>"
            f"<id>{pid}00</id><timestamp>2026-07-31T12:00:00Z</timestamp>"
            f"<text>Text of {pid}.</text></revision></page>\n")


def _corpus(tmp_path, *, header: bool):
    wsrc._stream_cache.clear()
    archive._groups.clear()
    archive._layouts.clear()
    root = tmp_path / ("with-header" if header else "no-header") / "wikipedia"
    (root / "data" / "en").mkdir(parents=True)
    pq.write_table(_rows(*[(str(p), 0, f"Archived {p}", f"old text {p}") for p in ARCHIVE]),
                   root / "data" / "en" / "000.parquet")
    d = root / "enwiki" / "latest"
    d.mkdir(parents=True)
    head = bz2.compress(SITEINFO.encode()) if header else b""
    (d / f"{DUMP}.xml.bz2").write_bytes(head + bz2.compress("".join(_page(*p) for p in RUN).encode()))
    (d / f"{DUMP}-index.txt.bz2").write_bytes(bz2.compress(
        "".join(f"{len(head)}:{pid}:{title}\n" for pid, _ns, title in RUN).encode()))
    from tests import wikipedia_props
    wikipedia_props.write(d / f"{DUMP}.xml.bz2", [(10, "wikibase_item", "Q405")])
    return root, d / f"{DUMP}.xml.bz2", d / f"{DUMP}-index.txt.bz2"


@pytest.fixture(params=[True, False], ids=["header", "fallback"])
def run(request, tmp_path):
    return _corpus(tmp_path, header=request.param)


def _refs(root, state_dir) -> set[int]:
    return {int(r.native_id) for r in SOURCE.discover(DiscoverState(corpus_root=root, state_dir=state_dir))
            if r.scope == "document" and not r.error}


def test_the_index_table_marks_exactly_the_pages_the_dump_pass_reads(run, tmp_path):
    root, _dump, index = run
    listed = {n - DUMP_BASE - 0 for n in _refs(root, tmp_path / "s") if n >= DUMP_BASE}
    pack = stream_index.ensure(index)
    for pid, _ns, _title in RUN:
        assert stream_index.article(pack, pid) == (pid in listed), pid
        assert stream_index.lookup(pack, pid) is not None, "every page is still located"
    assert listed == {10, 11, 14, 20}
    assert not stream_index.article(pack, 99), "a page the index does not list"


def test_superseded_holds_exactly_when_the_dump_pass_lists_the_twin(run, tmp_path):
    root, dump, _index = run
    listed = {n for n in _refs(root, tmp_path / "s") if n >= DUMP_BASE}
    rule = SOURCE._superseded([dump])
    for pid in (10, 11, 12, 13, 14, 20, 99):
        assert rule(EN, pid) == (native_id_of(EN, pid) in listed), pid


def test_an_archive_article_the_run_moved_out_of_the_articles_stays_in_layer_1(run, tmp_path):
    root, _dump, _index = run
    refs = _refs(root, tmp_path / "s")
    assert refs == {native_id_of(EN, p) for p in (10, 11, 14, 20)} | \
        {native_id_of(EN, p, archive=True) for p in (12, 13)}


def test_an_index_without_its_dump_judges_nothing(tmp_path):
    _root, dump, index = _corpus(tmp_path, header=True)
    dump.unlink()
    pack = stream_index.ensure(index)
    assert stream_index.lookup(pack, 10) is not None
    assert not stream_index.article(pack, 10) and not stream_index.article(pack, 12)


# --- the tool: the rows the old rule degraded go back to layer 1 ------------

def _uid(nid: int) -> str:
    return f"wikipedia:{nid}"


def _manifest(where):
    root, _dump, _index = _corpus(where, header=True)
    c = collections_mod.Collection(
        name="wikipedia.next", plugin="wikipedia", profile=None, embed_mode_default=None,
        corpus_dir=root, manifest_path=where / "n" / "manifest.db",
        fts_dir=where / "n" / "fts", lance_dir=where / "n" / "lancedb")
    con = db.connect(c)
    for p in ARCHIVE:
        nid = native_id_of(EN, p, archive=True)
        con.execute("INSERT INTO documents(uid, source, native_id, path, lang, rdf_done, fts_done, embed_done) "
                    "VALUES(?,?,?,?,?,1,1,1)", (_uid(nid), "wikipedia", str(nid), "x", EN))
    # as the rule of 2026-12-13 left them: 10..13 degraded, 14 not yet; the
    # scan listed 10's twin only (11's waits for it; 12's and 13's never come)
    for p in (10, 11, 12, 13):
        db.degrade(con, _uid(native_id_of(EN, p, archive=True)), _uid(native_id_of(EN, p)), SERVED_WHY)
    twin = native_id_of(EN, 10)
    con.execute("INSERT INTO documents(uid, source, native_id, path, lang) VALUES(?,?,?,?,?)",
                (_uid(twin), "wikipedia", str(twin), "x", EN))
    return c, con


@pytest.fixture
def held(tmp_path, isolated_config):
    c, con = _manifest(tmp_path)
    yield c, con
    con.close()


def _row(con, p: int):
    return con.execute("SELECT in_scope, embed_done, rdf_done FROM documents WHERE uid=?",
                       (_uid(native_id_of(EN, p, archive=True)),)).fetchone()


def _degraded(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT uid FROM degraded")}


def test_a_dry_run_counts_the_rows_to_revive_and_writes_nothing(held):
    c, con = held
    out = tool.degrade(con, c, SOURCE, log=lambda *_: None)
    assert (out["revived"], out["awaiting"]) == (2, 1)
    # 14, an article the run still holds; kept counts layer 1 once applied,
    # the two revived included — the dry run says what --apply will
    assert (out["superseded"], out["kept"]) == (1, 2)
    assert {_row(con, p)[0] for p in (10, 11, 12, 13)} == {db.SCOPE_DEGRADED}


def test_the_rows_whose_page_is_no_longer_an_article_are_revived(held):
    c, con = held
    out = tool.degrade(con, c, SOURCE, apply=True, log=lambda *_: None)
    assert (out["revived"], out["awaiting"], out["interrupted"]) == (2, 1, False)
    for p in (12, 13):
        assert tuple(_row(con, p)) == (1, 0, 0), "back in layer 1, derived afresh"
    assert {_row(con, p)[0] for p in (10, 11, 14)} == {db.SCOPE_DEGRADED}
    assert _degraded(con) == {_uid(native_id_of(EN, p, archive=True)) for p in (10, 11, 14)}
    assert (out["superseded"], out["kept"]) == (1, 2)
    again = tool.degrade(con, c, SOURCE, apply=True, log=lambda *_: None)
    assert (again["revived"], again["superseded"], again["kept"]) == (0, 0, 2)


def test_a_staged_records_build_is_planned_afresh(tmp_path):
    from app.hold import records as hold_records
    from app.pack import build as pack_build
    staging = hold_records._paths(tmp_path, "wikipedia.next")[2]
    assert tool.replan(tmp_path, "wikipedia.next", log=lambda *_: None) is False
    (staging / pack_build.BUILD_DIR).mkdir(parents=True)
    (staging / pack_build.BUILD_DIR / pack_build.BUILD_DB).write_bytes(b"plan")
    (staging / "records").mkdir()
    assert tool.replan(tmp_path, "wikipedia.next", log=lambda *_: None) is True
    assert not (staging / pack_build.BUILD_DIR).exists() and (staging / "records").is_dir()


def test_the_orphaned_query_is_a_rowid_range(held):
    _, con = held
    plan = " ".join(r[-1] for r in con.execute(
        "EXPLAIN QUERY PLAN " + tool._ORPHANED, (0, 10, 10 ** 12, db.SCOPE_DEGRADED, "x")))
    assert "INTEGER PRIMARY KEY" in plan and "TEMP B-TREE" not in plan and "SCAN t" not in plan, plan


# --- the walk: windows read in parallel, applied in rowid order -------------

def _state(con) -> list[tuple]:
    return [tuple(r) for r in con.execute(
        "SELECT d.uid, d.in_scope, d.embed_done, g.by FROM documents d "
        "LEFT JOIN degraded g ON g.uid = d.uid ORDER BY d.rowid")]


def test_many_readers_count_and_write_what_one_reader_does(held, tmp_path):
    c, con = held
    one = tool.degrade(con, c, SOURCE, window=1, workers=1, log=lambda *_: None)
    many = tool.degrade(con, c, SOURCE, window=1, workers=4, log=lambda *_: None)
    assert one == many == {"revived": 2, "awaiting": 1, "superseded": 1, "kept": 2, "interrupted": False}
    out = tool.degrade(con, c, SOURCE, apply=True, window=1, workers=4, log=lambda *_: None)
    assert out == one
    after = _state(con)
    # the same manifest walked by one reader, from the same start
    (tmp_path / "one").mkdir()
    c1, con1 = _manifest(tmp_path / "one")
    tool.degrade(con1, c1, SOURCE, apply=True, window=1, workers=1, log=lambda *_: None)
    assert [r[1:] for r in _state(con1)] == [r[1:] for r in after]
    con1.close()


def test_windows_are_yielded_in_rowid_order_whatever_order_they_are_read_in(held):
    import threading
    import time
    c, con = held
    first = threading.Event()

    def read(_con, lo, hi):
        if lo == 0:
            first.wait(5)           # the first window ends last
            time.sleep(0.05)
        else:
            first.set()
        return lo
    assert list(tool._walk(c, 6, read, window=1, workers=3)) == [0, 1, 2, 3, 4, 5]


def test_a_stop_starts_no_window_and_a_rerun_takes_the_rest(held):
    import threading
    c, con = held
    stop = threading.Event()
    stop.set()
    out = tool.degrade(con, c, SOURCE, apply=True, window=1, workers=2, stop=stop, log=lambda *_: None)
    assert out["interrupted"] is True
    assert out["revived"] + out["superseded"] < 3, "the walk ended at the first window applied"
    rest = tool.degrade(con, c, SOURCE, apply=True, window=1, workers=2, log=lambda *_: None)
    assert out["revived"] + rest["revived"] == 2 and out["superseded"] + rest["superseded"] == 1
    assert rest["interrupted"] is False


def test_a_stopped_retire_takes_nothing_read_ahead_and_says_so(held):
    import threading
    c, con = held
    tool.degrade(con, c, SOURCE, apply=True, log=lambda *_: None)
    con.execute("UPDATE documents SET embed_done=1 WHERE uid=?", (_uid(native_id_of(EN, 10)),))
    stop = threading.Event()
    stop.set()
    out = tool.retire(con, c, SOURCE, batch=50, window=1, workers=2, stop=stop, log=lambda *_: None)
    assert out["interrupted"] is True and out["removed"] == 0
    assert tool.retire(con, c, SOURCE, window=1, workers=2, log=lambda *_: None)["removed"] == 1


def test_the_readers_follow_the_node_profile(monkeypatch):
    from app.store import cpu_limit
    monkeypatch.setattr(cpu_limit, "current", lambda: cpu_limit.Limit(cores=2))
    assert tool.readers() == min(2, tool.os.cpu_count() or 1)
    monkeypatch.setattr(cpu_limit, "current", lambda: cpu_limit.Limit(cores=0))
    assert tool.readers() == 1, "a paused profile slows the pass to one reader, never to none"
    monkeypatch.setattr(cpu_limit, "current", lambda: cpu_limit.Limit(cores=None))
    assert tool.readers() == min(tool.READERS, tool.os.cpu_count() or 1)


def test_a_languages_pack_is_ensured_once_when_threads_ask_together(run, monkeypatch):
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    _root, dump, _index = run
    real, calls = stream_index.ensure, []

    def slow(index):
        calls.append(index)
        time.sleep(0.05)
        return real(index)
    monkeypatch.setattr(stream_index, "ensure", slow)
    rule = SOURCE._superseded([dump])
    gate = threading.Barrier(8)

    def ask(_):
        gate.wait(5)
        return rule(EN, 10)
    with ThreadPoolExecutor(8) as pool:
        assert all(pool.map(ask, range(8)))
    assert len(calls) == 1
