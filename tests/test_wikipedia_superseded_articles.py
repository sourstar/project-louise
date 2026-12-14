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

from app import collections as collections_mod, db
from app.plugins.base import DiscoverState
from app.plugins.wikipedia import SOURCE, archive, stream_index
from app.plugins.wikipedia import source as wsrc
from app.plugins.wikipedia.ids import DUMP_BASE, native_id_of
from app.superseded import SERVED_WHY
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


@pytest.fixture
def held(tmp_path, isolated_config):
    root, _dump, _index = _corpus(tmp_path, header=True)
    c = collections_mod.Collection(
        name="wikipedia.next", plugin="wikipedia", profile=None, embed_mode_default=None,
        corpus_dir=root, manifest_path=tmp_path / "n" / "manifest.db",
        fts_dir=tmp_path / "n" / "fts", lance_dir=tmp_path / "n" / "lancedb")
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
    assert (out["superseded"], out["kept"]) == (1, 0)       # 14, an article the run still holds
    assert {_row(con, p)[0] for p in (10, 11, 12, 13)} == {db.SCOPE_DEGRADED}


def test_the_rows_whose_page_is_no_longer_an_article_are_revived(held):
    c, con = held
    out = tool.degrade(con, c, SOURCE, apply=True, log=lambda *_: None)
    assert (out["revived"], out["awaiting"], out["interrupted"]) == (2, 1, False)
    for p in (12, 13):
        assert tuple(_row(con, p)) == (1, 0, 0), "back in layer 1, derived afresh"
    assert {_row(con, p)[0] for p in (10, 11, 14)} == {db.SCOPE_DEGRADED}
    assert _degraded(con) == {_uid(native_id_of(EN, p, archive=True)) for p in (10, 11, 14)}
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
