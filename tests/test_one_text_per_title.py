"""ONE TEXT PER PERIODICAL TITLE (operator, 2026-12-26: "Decision 2 A";
docs/notes/internetculturale-collection.md §6): every issue is a record, one
issue of a title carries its text into the word index, the catalogue and the
encoder, and the hit lists the title's issues by date. Driven through the
stages on real issue records of the harvest (app/store/one_text.py,
app/engines/one_text_pass.py, app/ask/periodicals.py)."""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest

from app.acquire import oai_pmh
from app.acquire.oai_ledger import Head, Ledger
from app.ask import periodicals, reader, results, retrieval
from app.engines import collections as collections_mod, discovery, embed_select, embeddings, one_text_pass
from app.node import worker, worker_acquire, worker_fts
from app.plugins.internetculturale import card, pairing, source
from app.store import catalog, db, fts, one_text
from app.surfaces import api, web
from tests import test_internetculturale_plugin as ic

RUN_ID = ic.CASES["issue-of-a-run"]
BOOK = ic.CASES["kind-books"]
STAGES = {"rdf": "rdf_done", "fts": "fts_done", "embed": "embed_done"}


def _issue(n: int, year: str, number: str, *, title: str = "IEI0103821", name: str = "Osservatore del Trasimeno"):
    """The harvested issue as another: its identifier, title, year and number."""
    def edit(b: bytes) -> bytes:
        for was, now in ((b"IEI0103821_1542", f"{title}_{n}".encode()),
                         (b"<dc:identifier>IEI0103821<", f"<dc:identifier>{title}<".encode()),
                         (b"Osservatore del Trasimeno", name.encode()),
                         (b"<year>1856<", f"<year>{year}<".encode()),
                         (b'"dcterms:W3CDTF">1856<', f'"dcterms:W3CDTF">{year}<'.encode()),
                         (b'xsi:type="W3CDTF">1856<', f'xsi:type="W3CDTF">{year}<'.encode()),
                         (b"A. 31, giu., 3, fasc. 45", number.encode())):
            b = b.replace(was, now)
        # another title has none of this one's other names (`dc:relation`)
        return b if title == "IEI0103821" else b.replace(b"Trasimeno", name.encode())
    return edit


def _nid(n: int, title: str = "IEI0103821") -> int:
    return int(source.native_id_of(RUN_ID.replace("IEI0103821_1542", f"{title}_{n}")))


def _land(root, name, edits, *, run=ic.RUN, at=None):
    """One harvested page a format, of the run's issue edited each way, and a book."""
    for p in pairing.FORMATS:
        rel = f"oai/{run}/{p}/{name}.xml.zst"
        data = ic.HEAD + b"".join(e(ic.RECORDS[p][RUN_ID]) for e in edits)
        data += (ic.RECORDS[p][BOOK] if name == "00000000" else b"") + ic.TAIL
        oai_pmh._land(root / rel, oai_pmh._packed(data))
        heads = oai_pmh.read_answer(data, "ListRecords").heads
        Ledger(root).record(p, rel, [Head(h.identifier, at or h.datestamp) for h in heads])


ISSUES = [_issue(1, "1857", "n. 1"), _issue(2, "1855", "n. 9"), _issue(3, "1856", "n. 4"),
          _issue(7, "1901", "n. 2", title="TO00197310", name="La vedetta")]


def _coll(tmp_path, **kw):
    return collections_mod.Collection(
        name="internetculturale", plugin="internetculturale", profile=None, embed_mode_default=None,
        corpus_dir=tmp_path / "corpus", manifest_path=tmp_path / "manifest.db",
        fts_dir=tmp_path / "fts", lance_dir=tmp_path / "lancedb",
        embed=collections_mod.EmbedRecipe(url="http://cpu-encoder:1", api="openai", model="m",
                                          dtype="f16", ctx=512, dim=8, concurrency=2), **kw)


@pytest.fixture
def held(tmp_path, isolated_config, monkeypatch):
    _land(tmp_path / "corpus", "00000000", ISSUES)
    sent: list[str] = []

    def fake(items, recipe=None, **kw):
        sent.extend(str(i) for i in items)
        return [[1.0] + [0.0] * 7 for _ in items]
    monkeypatch.setattr(embeddings, "_embed_texts", fake)
    c = _coll(tmp_path)
    con = db.connect(c)
    scope = db.get_scope(con)
    scope["embed_mode"] = "all"
    db.set_scope(con, scope)
    discovery.sync_collection(con, c)
    yield SimpleNamespace(c=c, con=con, sent=sent, root=tmp_path / "corpus")
    catalog.close_all()
    fts.close_all()


def _run(h, *stages):
    for stage in stages:
        while (row := h.con.execute(f"SELECT * FROM documents WHERE {STAGES[stage]}=0 AND error IS NULL "
                                    "AND in_scope=1 LIMIT 1").fetchone()) is not None:
            worker.STAGES[stage](h.con, row, h.c)
            if h.con.in_transaction:
                h.con.execute("COMMIT")
    assert not [tuple(r) for r in h.con.execute("SELECT uid, error FROM documents WHERE error IS NOT NULL")]


def _all(h):
    _run(h, "rdf")
    embed_select.apply(h.con, h.c)
    _run(h, "fts", "embed")


def _rows(h) -> dict[int, dict]:
    return {int(r["native_id"]): dict(r) for r in h.con.execute("SELECT * FROM documents")}


def _carriers(h) -> set[int]:
    return {n for n, r in _rows(h).items() if one_text.carries(r["work"])}


def _search(h, q, **kw):
    return retrieval.search(h.con, q, k=10, mode=kw.pop("mode", "fts"), translate=False, collection=h.c, **kw)["hits"]


TRASIMENO = [_nid(1), _nid(2), _nid(3)]
FIRST = min(TRASIMENO)
VEDETTA = _nid(7, "TO00197310")


# ---- the key ------------------------------------------------------------------------

@pytest.mark.parametrize("ids,key", [
    (["EVA_216_F32246", "CFI0351259"], "CFI0351259"), (["info:sbn/TO00199690"], "TO00199690"),
    (["info:SBN/to00199690"], "TO00199690"), ([r"IT\ICCU\CFI\0351259"], "CFI0351259"),
    (["IT.ICCU.CFI.0288530", "x"], "CFI0288530"), (["http://fermi.example/1", "337316"], "337316"),
    (["http://fermi.example/1"], "http://fermi.example/1"),
    ([], None)])
def test_a_title_is_named_by_its_catalogue_number_in_one_spelling(ids, key):
    assert card.periodical_id(ids) == key


# ---- the pass -----------------------------------------------------------------------

def test_the_parse_holds_every_issue_back_and_the_pass_gives_each_title_one_text(held):
    h = held
    _run(h, "rdf")
    rows = _rows(h)
    assert not _carriers(h) and len(rows) == 5
    book = next(r for r in rows.values() if not r["work"])
    assert book["embed_done"] == 0, "a record that is no issue stands alone"
    assert all(rows[n]["embed_done"] == -1 for n in (*TRASIMENO, VEDETTA))
    assert catalog.count(h.c) == 1
    out = embed_select.apply(h.con, h.c)
    assert (out["titles"], out["issues"], out["moved"]) == (2, 4, 2)
    assert _carriers(h) == {FIRST, VEDETTA}
    assert catalog.count(h.c) == 3 and embed_select.ready(h.con, h.c)
    _run(h, "fts", "embed")
    rows = _rows(h)
    assert {n for n, r in rows.items() if (r["chunks"] or 0) > 0} == {FIRST, VEDETTA, int(book["native_id"])}
    assert all(r["fts_done"] == 1 for r in rows.values())
    assert len(h.sent) == 3, "one text a title, and the book's"
    assert embed_select.apply(h.con, h.c) == {"skipped": "up to date"}


def test_nothing_is_chosen_while_an_issue_waits_for_its_parse(held):
    h = held
    assert embed_select.ready(h.con, h.c), "never run: the parse goes first"
    _run(h, "rdf")
    h.con.execute("UPDATE documents SET rdf_done=0, work='' WHERE native_id=?", (str(FIRST),))   # as before its parse
    h.con.commit()
    assert embed_select.apply(h.con, h.c) == {"skipped": "up to date"}
    out = embed_select.apply(h.con, h.c, force=True)
    assert out["waiting"] == 2 and not _carriers(h)
    assert embed_select.ready(h.con, h.c), "it waits for the parse, and holds nothing up"
    _run(h, "rdf")
    assert not embed_select.ready(h.con, h.c)
    embed_select.apply(h.con, h.c)
    assert _carriers(h) == {FIRST, VEDETTA}


def test_a_new_issue_changes_no_text_already_given(held):
    h = held
    _all(h)
    sent = len(h.sent)
    lower = next(n for n in range(10, 4000) if _nid(n) < FIRST)
    _land(h.root, "00000001", [_issue(lower, "1858", "n. 3")], run=ic.UPDATE, at="2027-01-02T08:00:00Z")
    discovery.sync_collection(h.con, h.c)
    _all(h)
    assert _nid(lower) in _rows(h) and _carriers(h) == {FIRST, VEDETTA} and len(h.sent) == sent
    assert _search(h, "Trasimeno")[0]["issues"]["count"] == 4


def test_a_title_whose_carrier_leaves_gives_its_text_to_another(held):
    h = held
    _all(h)
    h.con.execute("UPDATE documents SET in_scope=0 WHERE native_id=?", (str(FIRST),))
    db.set_control(h.con, worker_acquire.WALK_BEGAN_KEY, "2027-01-02T00:00:00Z")
    h.con.commit()
    assert one_text_pass.WALK == worker_acquire.WALK_BEGAN_KEY and not embed_select.ready(h.con, h.c)
    _all(h)
    second = sorted(TRASIMENO)[1]
    assert {n for n in _carriers(h) if _rows(h)[n]["in_scope"]} == {second, VEDETTA}
    assert _rows(h)[second]["embed_done"] == 1


def test_a_carrier_parsed_again_keeps_the_text_and_one_of_another_title_loses_it(held):
    h = held
    _all(h)
    h.con.execute("UPDATE documents SET rdf_done=0 WHERE native_id=?", (str(FIRST),))
    h.con.commit()
    _run(h, "rdf")
    assert FIRST in _carriers(h) and _rows(h)[FIRST]["fts_done"] == 1 and catalog.count(h.c) == 3
    # the origin moved it to the other title
    row = _rows(h)[FIRST]
    h.con.execute("BEGIN IMMEDIATE")
    work, sets, listed = one_text_pass.at_parse(h.con, h.c, row["uid"],
                                                {"title": "TO00197310", "date": "1902", "issue": None}, "periodicals")
    h.con.execute("COMMIT")
    assert not listed and one_text.held_back(work) and "fts_done=0" in sets
    # and one that is an issue no more is indexed as any record is
    held_row = _rows(h)[max(TRASIMENO)]
    work, sets, listed = one_text_pass.at_parse(h.con, h.c, held_row["uid"], None, "books")
    assert listed and work == "" and "fts_done=0" in sets and "WHEN -1 THEN 0" in sets


def test_every_issue_with_its_own_text_where_the_file_says_all(held, tmp_path):
    h = held
    h.c = _coll(tmp_path, embed_select="all")
    _all(h)
    assert _carriers(h) == {*TRASIMENO, VEDETTA} and len(h.sent) == 5
    assert len(_search(h, "Trasimeno")) == 1, "still one hit a title"
    # back to one text: the issue that is embedded and lowest keeps it
    h.c = _coll(tmp_path)
    assert not embed_select.ready(h.con, h.c)
    embed_select.apply(h.con, h.c)
    assert _carriers(h) == {FIRST, VEDETTA}
    _run(h, "fts")
    assert _rows(h)[max(TRASIMENO)]["chunks"] == 0 and catalog.count(h.c) == 3


def test_the_slices_embedded_hold_with_one_text_a_title(held, tmp_path):
    h = held
    h.c = _coll(tmp_path, embed_slices=("kind=books",))
    _all(h)
    rows = _rows(h)
    assert _carriers(h) == {FIRST, VEDETTA} and rows[FIRST]["embed_done"] == -1 and len(h.sent) == 1
    assert _search(h, "Trasimeno"), "found by its words"
    h.c = _coll(tmp_path)
    _all(h)
    assert _rows(h)[FIRST]["embed_done"] == 1 and _rows(h)[max(TRASIMENO)]["embed_done"] == -1


def test_a_stopped_pass_goes_on_and_ends_the_same(held, monkeypatch):
    h = held
    _run(h, "rdf")
    monkeypatch.setattr(one_text_pass, "MOVES", 1)
    monkeypatch.setattr(one_text_pass, "WINDOW", 1)
    stop = threading.Event()
    real = one_text_pass._write
    monkeypatch.setattr(one_text_pass, "_write", lambda *a: (real(*a), stop.set()))
    assert one_text_pass.apply(h.con, h.c, stop=stop)["interrupted"]
    assert len(_carriers(h)) == 1 and not embed_select.ready(h.con, h.c)
    stop.clear()
    monkeypatch.setattr(one_text_pass, "_write", real)
    out = one_text_pass.apply(h.con, h.c, stop=stop)
    assert out["titles"] == 1, "from where it stopped"
    assert _carriers(h) == {FIRST, VEDETTA}


def test_an_issue_given_its_text_while_it_is_indexed_is_indexed_again(held, monkeypatch):
    h = held
    _run(h, "rdf")
    real = worker_fts.fts.index_books

    def meanwhile(*a, **kw):
        """The pass gives the texts between the stage's read and its marks."""
        monkeypatch.setattr(worker_fts.fts, "index_books", real)
        out = real(*a, **kw)
        embed_select.apply(h.con, h.c)
        return out
    monkeypatch.setattr(worker_fts.fts, "index_books", meanwhile)
    _run(h, "fts")
    rows = _rows(h)
    assert _carriers(h) == {FIRST, VEDETTA} and all(rows[n]["chunks"] > 0 for n in (FIRST, VEDETTA))
    assert all(rows[n]["chunks"] == 0 for n in TRASIMENO if n != FIRST)


# ---- the hit ------------------------------------------------------------------------

def test_a_title_is_one_hit_with_its_issues_by_date(held):
    h = held
    _all(h)
    for mode in ("fts", "hybrid"):
        hits = [x for x in _search(h, "Osservatore del Trasimeno", mode=mode) if int(x["book_id"]) in TRASIMENO]
        assert [int(x["book_id"]) for x in hits] == [FIRST]
    got = hits[0]["issues"]
    assert (got["count"], got["first"], got["last"]) == (3, "1855", "1857")
    assert [(i["date"], i["issue"], i["native_id"]) for i in got["listed"]] == [
        ("1855", "n. 9", _nid(2)), ("1856", "n. 4", _nid(3)), ("1857", "n. 1", _nid(1))]
    assert [i["date"] for i in _search(h, "Trasimeno 1856")[0]["issues"]["listed"]] == ["1856", "1857"]
    assert len(_search(h, "Trasimeno 1950")[0]["issues"]["listed"]) == 3


def test_a_search_over_collections_says_the_issues_and_keeps_its_filter(held):
    h = held
    _all(h)
    for ids in (None, {max(TRASIMENO)}):
        got = retrieval.federated_search([h.c], "Trasimeno", k=10, mode="fts", translate=False,
                                     **({"book_ids_for": lambda c: ids} if ids else {}))["hits"]
        assert [int(x["book_id"]) for x in got] == [FIRST]
        assert got[0]["issues"]["count"] == 3 and got[0]["issues"].get("admitted") == (1 if ids else None)


def test_the_page_the_api_and_the_reader_say_the_issues(held):
    h = held
    _all(h)
    hit = {**_search(h, "Trasimeno")[0], "source_collection": "internetculturale"}
    ctx = dict.fromkeys(("collection_id", "lineage_id", "snapshot_id", "trust_level", "certification", "figures", "red"))
    assert results.result_of(h.c, ctx, hit, 1, own_key=None, reranked=True)["issues"] == hit["issues"]
    assert api.source_entries([hit])[0]["issues"] == hit["issues"]
    html = web.TEMPLATES.env.get_template("_ask_results.html").render(
        result={"hits": [hit], "catalog": [], "facts": [], "timings": {}})
    assert "3 issues, 1855 to 1857" in " ".join(html.split())
    assert f'/read/internetculturale/{_nid(2)}"' in html and "1855, no. n. 9" not in html and "1855, n. 9" in html
    doc = reader.document(h.c, _nid(2))
    page = web.TEMPLATES.env.get_template("reader.html").render(
        doc=doc, collection="internetculturale", book_id=_nid(2), highlights=[], fragment=True, plugin_label="x")
    assert "This issue: 1855, n. 9" in page and f"/read/internetculturale/{_nid(2)}?year=1857" in page




def test_a_filter_that_admits_an_issue_finds_its_title(held):
    h = held
    _all(h)
    other = max(TRASIMENO)
    hits = _search(h, "Trasimeno", book_ids={other})
    assert [int(x["book_id"]) for x in hits] == [FIRST]
    assert hits[0]["issues"]["admitted"] == 1 and hits[0]["issues"]["listed"][0]["native_id"] == other
    assert _search(h, "Trasimeno", book_ids=set()) == []


def test_the_reader_shows_an_issue_with_its_titles_text_and_the_years(held):
    h = held
    _all(h)
    other = max(TRASIMENO)
    doc = reader.document(h.c, other)
    assert "Osservatore del Trasimeno" in doc["chunks"][0]["text"]
    said = one_text.read(_rows(h)[other]["work"])
    assert (doc["issues"]["date"], doc["issues"]["issue"]) == (said["date"], said["issue"])
    assert doc["issues"]["years"] == [("1855", 1), ("1856", 1), ("1857", 1)] and doc["issues"]["count"] == 3
    assert [i["date"] for i in reader.document(h.c, other, year="1855")["issues"]["listed"]] == ["1855"]
    book = next(n for n, r in _rows(h).items() if not r["work"])
    assert "issues" not in reader.document(h.c, book)


def test_other_collections_are_untouched():
    other = SimpleNamespace(plugin="gutenberg", name="g", embed_select=None)
    hits = [{"book_id": 1}, {"book_id": 2}]
    assert periodicals.one_hit_per_title(None, other, hits) is hits
    assert periodicals.with_carriers(None, other, {1}) == {1}
    periodicals.attach(None, other, hits)
    assert hits == [{"book_id": 1}, {"book_id": 2}]


def test_the_rows_word_sorts_by_date_within_its_title():
    words = [one_text.value("T1", d, n, text=t) for d, n, t in
             (("", None, False), ("1855", "9", True), ("1856-01-02", "1", False))]
    lo, hi = one_text.span("T1")
    assert words == sorted(words) and all(lo <= w < hi for w in words)
    assert not lo <= one_text.value("T10", "1855", None) < hi
    assert one_text.HEAD <= words[0] < one_text.END
    lo, hi = one_text.span("T1", "1856")
    assert [w for w in words if lo <= w < hi] == words[2:]
    assert json.loads(words[1])["text"] == 1 and one_text.with_text(words[1], False) == one_text.value("T1", "1855", "9")


# ---- pictures of one description -------------------------------------------------------

PICTURE = ic.CASES["kind-images"]


def _shots(root, names, words):
    """One harvested picture as several: its identifier, and its title's words."""
    for p in pairing.FORMATS:
        rel = f"oai/{ic.RUN}/{p}/00000100.xml.zst"
        rec = ic.RECORDS[p][PICTURE]
        data = ic.HEAD + b"".join(
            rec.replace(PICTURE.encode(), f"{PICTURE}-{n}".encode()).replace(b"</dc:title>", f" {w}</dc:title>".encode())
            for n, w in zip(names, words)) + ic.TAIL
        oai_pmh._land(root / rel, oai_pmh._packed(data))
        Ledger(root).record(p, rel, oai_pmh.read_answer(data, "ListRecords").heads)
    return [int(source.native_id_of(f"{PICTURE}-{n}")) for n in names]


def test_pictures_described_in_the_same_words_are_one_text_and_one_hit(held):
    a, b, c, alone = _shots(held.root, "abcd", ["ritrattoalfa"] * 3 + ["ritrattobeta"])
    discovery.sync_collection(held.con, held.c)
    _all(held)
    carrier = min(a, b, c)
    assert _carriers(held) & {a, b, c, alone} == {carrier, alone}
    hit, = _search(held, "ritrattoalfa")
    assert hit["book_id"] == carrier
    assert hit["issues"]["alike"] and hit["issues"]["count"] == 3
    assert {i["native_id"] for i in hit["issues"]["listed"]} == {a, b, c}
    one, = _search(held, "ritrattobeta")
    assert "issues" not in one, "one alone is an ordinary hit"
    assert "issues" not in reader.document(held.c, alone) and reader.document(held.c, a)["issues"]["alike"]
    assert sum("ritrattoalfa" in t for t in held.sent) == 1


def test_the_page_says_the_same_description_and_never_issues_of_pictures():
    env = web.TEMPLATES.env
    src = env.loader.get_source(env, "_ask_results.html")[0]
    assert "'with this same description' if h.issues.alike else 'issues'" in src
