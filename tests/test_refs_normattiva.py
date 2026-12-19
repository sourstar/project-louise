"""The Italian acts as a reference source (app/refs/normattiva.py; 06 §6.5;
review §3.12): acts and versions synced from the members' heads, citations
resolved to acts by key, facts pinned and never ranked, and the record
writing its registered ids into `keys` (05 §5.2)."""
import base64
import zipfile
from pathlib import Path

import pytest

from app.engines import entities
from app import refs
from app.plugins.base import Entity, RefSyncState
from app.refs import normattiva as nref, store as refs_store

from tests.test_normattiva import L306, LC67, LC_O, M306, SARD, SARD_MEMBERS, _nid, _zip

FIXTURE_REFS = Path(__file__).parent / "fixtures" / "refs-mini"
URN_306 = "urn:nir:stato:legge:2003-10-31;306"
URN_SARD = "urn:nir:stato:legge.costituzionale:1948-02-26;3"


@pytest.fixture
def store(tmp_path):
    root = tmp_path / "refs"
    _zip(root / "normattiva/akn/M/leggi-costituzionali.zip", {**SARD_MEMBERS, LC_O: LC67})
    _zip(root / "normattiva/akn/M/codici.zip", {M306: base64.b64encode(L306)})
    for p in FIXTURE_REFS.iterdir():                 # the gene tables beside the acts
        (root / p.name).write_bytes(p.read_bytes())
    con = refs.connect(tmp_path / "refs.db")
    refs_store.sync_all(con, root)
    nref.invalidate_cache()
    return refs.RefStore(con, [s.schema() for s in refs.REFS_REGISTRY.values()])


def test_the_acts_and_their_versions_are_synced_from_the_members_heads(store):
    atti = {r["urn"]: r for r in store.rows("atto")}
    assert set(atti) == {URN_306, URN_SARD, "urn:nir:stato:legge.costituzionale:1967-06-21;1"}
    a = atti[URN_306]
    assert (a["tipo"], a["anno"], a["numero"], a["data"]) == ("legge", 2003, "306", "2003-10-31")
    assert a["titolo"].startswith("Disposizioni per l'adempimento di obblighi")
    assert a["denominazione"] == "LEGGE 31 ottobre 2003, n. 306"
    assert a["eli"] == "http://www.normattiva.it/eli/id/2003/11/15/003G0333", "the work, versionless"
    assert (a["codice"], a["pubblicazione"]) == ("003G0333", "2003-11-15")
    assert a["akn"] == "akn:it/act/legge/stato/2003-10-31/306", "the work path, the id its cross-references use"
    s = atti[URN_SARD]
    assert (s["tipo"], s["numero"], s["anno"]) == ("legge.costituzionale", "3", 1948)
    versions = store.rows("versione", {"urn": URN_SARD}, order_by="valid_from")
    assert [v["valid_from"] for v in versions] == ["1948-03-09", "2001-02-01", "2001-02-16"]
    assert [v["expression"] for v in versions] == ["ORIGINAL", "CONSOLIDATED/20010201", "CONSOLIDATED/20010216"]
    assert versions[1]["uid"] == f"normattiva:{_nid('1948-03-09', '048C0003', '2001-02-01', 'CONSOLIDATED/20010201')}"
    assert versions[0]["member"] == "akn/M/leggi-costituzionali.zip#" + SARD + "ORIGINALE_V0.xml"
    assert store.rows("versione", {"urn": URN_306})[0]["member"].endswith(M306), "a base64 member, read decoded"
    assert store.owner_of("atto") == "normattiva-refs" and store.pk_of("versione") == "uid"


@pytest.mark.parametrize("text", [
    "l. 306/2003", "legge 306/2003", "legge n. 306 del 2003", "la legge 31 ottobre 2003, n. 306",
    "LEGGE 31 ottobre 2003, n. 306", "art. 5, comma 3, della legge 306/2003",
])
def test_a_citation_in_any_of_its_forms_names_the_act(store, text):
    got = refs.RESOLVER.resolve(text, store)
    assert [e.entity_id for e in got] == [URN_306]
    assert got[0].kind == "atto" and got[0].source_id == "normattiva-refs"
    assert got[0].label.startswith("LEGGE 31 ottobre 2003, n. 306")


def test_an_article_stays_on_the_label_and_an_unknown_act_resolves_to_nothing(store):
    got = refs.RESOLVER.resolve("art. 5, comma 3, della legge 306/2003", store)
    assert got[0].label.endswith("— art. 5, comma 3")
    assert refs.RESOLVER.resolve("d.lgs. 82/2005 e il d.p.r. 445/2000", store) == []
    assert refs.RESOLVER.resolve("legge costituzionale 26 febbraio 1948, n. 3", store)[0].entity_id == URN_SARD
    assert refs.RESOLVER.resolve("legge 306/2004", store) == [], "the year is part of the key"
    assert nref.citations("l.cost. 3/1948 e la L. 26 febbraio 1948 n. 4") == [
        {"tipo": "legge.costituzionale", "numero": "3", "anno": 1948, "data": None, "art": None},
        {"tipo": "legge", "numero": "4", "anno": 1948, "data": "1948-02-26", "art": None}]


@pytest.mark.parametrize("text", [
    # a title between the form and the date (operator, 2026-10-13: "art. 12
    # della legge sull'emigrazione testo unico 13 novembre 1919, n. 2205")
    "art. 12 della legge sugli obblighi comunitari 31 ottobre 2003, n. 306",
    # a form that is not the origin's, or none: the date and number decide
    "decreto-legge 31 ottobre 2003, n. 306",
    "testo unico 31 ottobre 2003, n. 306",
    "art. 2 del t.u. delle norme comunitarie 31 ottobre 2003, n. 306",
])
def test_a_dated_citation_names_the_act_by_its_date_and_number(store, text):
    got = refs.RESOLVER.resolve(text, store)
    assert [e.entity_id for e in got] == [URN_306], text


def test_a_form_that_is_not_the_origin_s_needs_the_date():
    """Without the date, the form is part of the key: "d.l. 306/2003" is
    not the law 306/2003 — two acts of one year may share a number."""
    assert nref.citations("d.l. 306/2003")[0]["tipo"] == "decreto.legge"
    got = nref.citations("art. 12 della legge sull'emigrazione testo unico 13 novembre 1919, n. 2205")
    assert got == [{"tipo": "legge", "numero": "2205", "anno": 1919, "data": "1919-11-13",
                    "art": "art. 12"}]


def test_an_undated_citation_in_another_form_resolves_to_nothing(store):
    assert refs.RESOLVER.resolve("d.l. 306/2003", store) == []
    assert refs.RESOLVER.resolve("decreto-legge 30 ottobre 2003, n. 306", store) == [], \
        "a date that is not the act's names no act"


def test_the_gene_resolver_still_answers_beside_the_citations(store):
    got = refs.RESOLVER.resolve("BRCA2 and the legge 306/2003", store)
    assert {e.entity_id for e in got} == {"hgnc:1101", URN_306}


def test_expanding_an_act_pins_its_versions_as_facts(store):
    act = refs.RESOLVER.resolve("legge costituzionale 3/1948", store)[0]
    reached = refs.RESOLVER.expand_bounded(act, store, 10)
    assert len(reached) == 1 and reached[0].table == "versione" and reached[0].total == 3
    assert {e.kind for e in reached[0].entities} == {"versione"}
    assert all(e.entity_id.startswith("normattiva-refs:normattiva:") for e in reached[0].entities)
    assert len(refs.RESOLVER.expand(act, store)) == 3


def test_tagging_a_record_writes_the_acts_it_names(store, tmp_path):
    from app.engines import collections as collections_mod
    from app.store import db
    c = collections_mod.Collection(
        name="normattiva", plugin="normattiva", profile=None, embed_mode_default=None,
        corpus_dir=tmp_path, manifest_path=tmp_path / "manifest.db",
        fts_dir=tmp_path / "fts", lance_dir=tmp_path / "lancedb")
    con = db.connect(c)
    con.execute("INSERT INTO documents(uid,source,native_id,path,updated_at) VALUES(?,?,?,?,0)",
                ("normattiva:1", "normattiva", "1", "/x"))
    ids = entities.tag_document(con, "normattiva:1", "LEGGE 31 ottobre 2003, n. 306 — Disposizioni",
                                ["Art. 1. La legge costituzionale 26 febbraio 1948, n. 3 è modificata."],
                                refs.RESOLVER, store)
    assert ids == sorted([URN_306, URN_SARD])
    # `eli` is its one owner's since 2026-11-08 (app/refs/eli.py), routed here by jurisdiction
    assert nref.NAMESPACES == ("urn", "akn") and nref.NormattivaRefSource.eli_jurisdiction == "it"
    assert "normattiva-refs" in refs.REFS_REGISTRY and "eli-refs" in refs.REFS_REGISTRY


def test_the_record_writes_its_registered_ids_into_keys(tmp_path):
    """05 §5.2: `keys` hold only ids a reference source registers — now `urn`
    and `eli` are — sorted by bytes (09 §9.5)."""
    from app.engines import plugin_io
    from app.plugins.base import DiscoverState
    from app.plugins.normattiva import SOURCE
    from app.plugins.normattiva import source as nsrc
    nsrc._zip_cache.clear()
    root = tmp_path / "normattiva"
    _zip(root / "akn/M/codici.zip", {M306: base64.b64encode(L306)})
    ref = next(r for r in SOURCE.discover(DiscoverState(corpus_root=root)) if r.locator.endswith(M306))
    doc = plugin_io.canonical_doc(SOURCE, {"native_id": ref.native_id, "path": ref.locator})
    assert doc.keys == ["akn:it/act/legge/stato/2003-10-31/306", "eli:it:id/2003/11/15/003G0333", URN_306]
    assert doc.keys == sorted(doc.keys) and SOURCE.PARSER_VERSION == 10


def _citations_unfiltered(query: str) -> list[dict]:
    """`citations` as it was before the month pre-check: both patterns always."""
    found, seen = [], set()
    for pattern in (nref._CITE_DATED, nref._CITE_SHORT):
        for m in pattern.finditer(query):
            tipo = nref._type_token(m.group("type"))
            if tipo is None:
                continue
            data = None
            if pattern is nref._CITE_DATED:
                month = nref._MONTHS[m.group("month").lower()]
                data = f"{int(m.group('year')):04d}-{month:02d}-{int(m.group('day')):02d}"
            num = nref._WS.sub("", m.group("num").replace(" ", "")).lower()
            key = (tipo, num, int(m.group("year")))
            if key in seen:
                continue
            seen.add(key)
            found.append((m.start(), {
                "tipo": tipo, "numero": num, "anno": int(m.group("year")), "data": data,
                "art": nref._text(m.group("art")).rstrip(" ,") if m.group("art") else None}))
    return [c for _, c in sorted(found, key=lambda t: t[0])]


def test_the_month_pre_check_finds_exactly_what_both_patterns_find():
    """A dated citation names its month, so a text without one skips the
    dated pattern — a third of `citations`' cost over every chunk of every
    book in the text-index stage (2026-10-30); the scan now tries either
    pattern only before the digits a citation holds (2026-11-02,
    tests/test_citations_fast_path.py). The answer is the same on every
    text: the fixtures' acts, citations in each form, an English book, and
    a month named with no citation."""
    fixtures = Path(__file__).parent / "fixtures"
    texts = [p.read_text(encoding="utf-8", errors="replace")
             for p in sorted((fixtures / "normattiva").glob("*.xml"))]
    texts += [p.read_text(encoding="utf-8", errors="replace")[:400_000]
              for p in sorted((fixtures / "gutenberg-mini").rglob("*.txt"))][:3]
    texts += ["legge 31 ottobre 2003, n. 306", "l. 306/2003 e d.lgs. n. 82 del 2005",
              "art. 5, comma 3, della legge sull'emigrazione testo unico 13 novembre 1919, n. 2205",
              "d.lgs. 82 del 7 marzo 2005", "Nel marzo del 2005 nessuna legge fu citata",
              "the Roman calendar named maggio and giugno", "D.P.R. 445/2000", "R.D. 16 marzo 1942, n. 262",
              "L. 241/1990 ; LEGGE 7 AGOSTO 1990, N. 241"]
    assert any(_citations_unfiltered(t) for t in texts), "the texts cite something"
    for t in texts:
        assert nref.citations(t) == _citations_unfiltered(t), t[:80]


@pytest.mark.parametrize("key", ["urn:nir:stato:legge:2003-10-31;306", "eli:it:id/2003/11/15/003G0333",
                                 "akn:it/act/legge/stato/2003-10-31/306"])
def test_every_key_a_record_carries_is_looked_up_to_its_act(store, key):
    """`louise_lookup` answers each id a Normattiva record writes into `keys`
    (test_the_record_writes_its_registered_ids_into_keys). Until 2026-11-08
    none resolved: the lookup read each table's primary key with the
    namespace stripped (`nir:stato:…`), and `eli:it:`/`akn:` are not the key."""
    from app.ask import lookup
    out = lookup.lookup(key, store=store)
    assert out["unresolved"] == [], out
    (fact,) = out["facts"]
    assert (fact["kind"], fact["source_id"], fact["fields"]["urn"]) == ("atto", "normattiva-refs", URN_306)
    assert fact["label"] == "LEGGE 31 ottobre 2003, n. 306"


def test_an_eli_of_another_jurisdiction_is_not_looked_up_among_the_italian_acts(store):
    """06 §6.5: `eli` has one owner, which routes by jurisdiction; no source
    declares `zz`, so the key is unresolved — never an Italian act."""
    from app.ask import lookup
    assert lookup.lookup("eli:zz:id/2003/11/15/003G0333", store=store) == {
        "facts": [], "unresolved": ["eli:zz:id/2003/11/15/003G0333"]}
    assert lookup.lookup("eli:it:id/1999/01/01/NOPE", store=store)["facts"] == []


def test_the_lookup_by_a_second_id_is_an_index_search(store):
    """`atto.eli` and `atto.akn` are read by value: indexed (RefTable.indexes)."""
    for col in ("eli", "akn"):
        plan = " ".join(r[3] for r in store.con.execute(
            f"EXPLAIN QUERY PLAN SELECT * FROM atto WHERE {col}=?", ("x",)))
        assert f"USING INDEX idx_atto_{col}" in plan, plan


def test_the_acts_index_holds_only_what_the_resolver_reads(store):
    """2026-11-24 (fts_child_memory.py on the node): every parse child built
    this index from every `atto` row whole — title, ELI, AKN path,
    publication — ~390 MB in each of twelve, the worker's 24 GB crossed. The
    index holds the three fields resolve reads, asks the store for the six
    columns it needs, and resolves as before."""
    from app.refs import normattiva as nm
    nm.invalidate_cache()
    index = nm._acts_index(store)
    kept = [r for rows in index.values() for r in rows]
    assert kept and all(set(r) == set(nm._ACT_KEPT) for r in kept)
    got = nm.CitationResolver().resolve("ai sensi della legge 31 ottobre 2003, n. 306", store)
    assert [e.entity_id for e in got] == ["urn:nir:stato:legge:2003-10-31;306"]
    assert got[0].label.startswith("LEGGE 31 ottobre 2003, n. 306")
    with pytest.raises(ValueError, match="no column"):
        store.rows("atto", columns=("urn", "nope"))
    nm.invalidate_cache()


def test_a_citation_s_acts_are_read_by_their_year_and_no_child_holds_the_table(store, monkeypatch):
    """2026-11-24: twelve parse children each held the whole `atto` table
    (~224 MB kept to three fields, 1.0-1.25 GiB a child on the node). A
    citation now reads its year's acts through SQLite's index on `anno`: the
    same act, the whole-table index never built, the year's query on the
    index, and no more than _YEARS_HELD years kept."""
    from app.refs import normattiva as nm
    nm.invalidate_cache()
    monkeypatch.setattr(nm, "_acts_index", lambda refs: (_ for _ in ()).throw(AssertionError("the table index")))
    got = nm.CitationResolver().resolve("ai sensi della legge 31 ottobre 2003, n. 306", store)
    assert [e.entity_id for e in got] == ["urn:nir:stato:legge:2003-10-31;306"]
    assert got[0].label.startswith("LEGGE 31 ottobre 2003, n. 306")
    plan = " ".join(r[3] for r in store.con.execute(
        "EXPLAIN QUERY PLAN SELECT tipo, numero, urn, data, denominazione FROM atto WHERE anno=? ORDER BY rowid",
        (2003,)))
    assert "idx_atto_anno" in plan, plan
    monkeypatch.setattr(nm, "_YEARS_HELD", 2)
    stamp = nm._stamp(store)
    for year in (1990, 1991, 1992, 2003):
        nm._acts_of_year(store, year, stamp)
    assert len(nm._years) == 2 and (stamp, 2003) in nm._years, "the last years asked, bounded"
    nm.invalidate_cache()
    assert not nm._years


# ---- a law named by its number alone (operator, 2026-12-11) --------------------------------

def _yearless(text, store, limit=25):
    return [(name, [e.entity_id for e in got], total)
            for name, got, total in refs.RESOLVER.yearless(text, store, limit)]


@pytest.mark.parametrize("text", [
    "Parlami della legge 306", "parlami della legge n. 306", "la legge numero 306", "l. 306",
    "Parlami della legge n trecentosei.",      # a spoken question's number, as words
    # a short year `citations` cannot read: yearless, never nothing (Architecture's B2)
    "la legge 306 del 3", "la legge trecentosei duemilatre", "legge 306/03",
])
def test_a_law_named_by_its_number_alone_pins_the_act(store, text):
    assert _yearless(text, store) == [("legge n. 306", [URN_306], 1)], text


def test_a_yearless_citation_pins_its_form_and_number_newest_first(store):
    assert _yearless("la legge costituzionale n. 3", store) == [("legge.costituzionale n. 3", [URN_SARD], 1)]
    assert _yearless("la legge 3", store) == [("legge n. 3", [], 0)], "the form is part of the key"
    got = refs.RESOLVER.yearless("art. 5 della legge 306", store, 25)
    assert got[0][1][0].label.endswith("— art. 5")


def test_the_verb_and_a_cited_year_are_not_yearless_citations(store):
    assert nref.bare_citations("Mario legge 3 libri") == []
    assert refs.RESOLVER.resolve_query("legge 306/2004", store) == [], "the year given is part of the key"
    assert nref.bare_citations("legge 306/2004") == nref.bare_citations("legge n. 306 del 2004") == []
    assert _yearless("legge 306/2004", store) == []
    assert [e.entity_id for e in refs.RESOLVER.resolve_query(
        "la legge trecentosei del duemilatre", store)] == [URN_306], "a spoken year is read"


def test_a_yearless_citation_is_bounded_counted_and_not_expanded(store):
    """Architecture's review B1: a "legge n. 1" for most years since 1861.
    FACTS_PER_LINK newest pinned, the rest counted in `facts_withheld`, the
    acts pinned without their versions."""
    from app.ask import retrieval
    store.con.executemany(
        "INSERT INTO atto (urn, tipo, data, anno, numero, denominazione) VALUES (?,?,?,?,?,?)",
        [(f"urn:nir:stato:legge:{y}-01-01;1", "legge", f"{y}-01-01", y, "1", f"LEGGE 1 gennaio {y}, n. 1")
         for y in range(1900, 2020)])
    store.con.commit()
    named, facts, withheld = retrieval._entity_facts("Parlami della legge n. 1", store)
    assert [e.entity_id for e in named] == [f"urn:nir:stato:legge:{y}-01-01;1" for y in range(2019, 1994, -1)]
    assert withheld == [{"entity_id": "legge n. 1", "table": "atto", "reached": 120, "pinned": 25}]
    assert len(facts) == 25 and all(f.via is None for f in facts), "no act's versions expanded"


def test_yearless_citations_are_read_on_the_query_only(store):
    """A document cites with the year: its tags (app/engines/entities.py) and the
    text index's scan are unchanged, or a document would name every year's act."""
    assert nref.citations("Parlami della legge 104") == []
    assert refs.RESOLVER.resolve("della legge 306 e la legge n trecentosei", store) == []
    assert entities.entity_ids_of("della legge 306", [], refs.RESOLVER, store) == []


@pytest.mark.parametrize("word,value", [
    ("centoquattro", 104), ("millenovecentonovantadue", 1992), ("duemilaventisei", 2026),
    ("ventotto", 28), ("centottanta", 180), ("trecentosei", 306), ("mille", 1000), ("tre", 3),
    ("casa", None), ("centro", None), ("quarantena", None), ("centuno", 101), ("unocento", None),
])
def test_italian_number_words(word, value):
    assert nref.it_number(word) == value


def test_spoken_digits_reads_a_spoken_citation():
    assert nref.spoken_digits("legge n centoquattro del millenovecentonovantadue") == "legge n 104 del 1992"
    assert nref.citations(nref.spoken_digits("legge centoquattro del millenovecentonovantadue"))[0]["anno"] == 1992
