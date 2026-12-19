"""An elided word typed without its apostrophe (the operator, 2026-12-17:
'"Giovanna D'arco" is found "Giovanna darco" is not found'): app/format/elision.py,
the catalog leg and the text leg."""
from app.store import catalog, db, fts
from app.engines import collections as collections_mod
from app.format import elision


def test_splits_and_recover_touch_only_a_word_that_matches_nothing():
    assert ("d", "arco") in elision.splits("darco") and ("dell", "arte") in elision.splits("dellarte")
    assert elision.splits("da") == [] and elision.splits("xyz") == []
    held = {"giovanna", '"d arco"', "dante"}
    got = elision.recover(["giovanna", "darco", "dante", "lago"], held.__contains__)
    assert got == {"darco": ['"d arco"']}          # dante matches itself; lago has no matching phrase


def test_the_catalog_finds_the_title_without_the_apostrophe(isolated_config):
    c = collections_mod.default_collection()
    con = db.connect(c)
    for n, title in ((1, "Giovanna d'Arco"), (2, "Giovanna e il mare"), (3, "Dell'arte della guerra")):
        con.execute("INSERT INTO documents(uid,source,native_id,path,lang,title,authors,subjects,"
                    "rdf_done,updated_at) VALUES(?,?,?,?,?,?,?,?,1,0)",
                    (f"gutenberg:{n}", "gutenberg", str(n), f"/f/{n}", "it", title, "", ""))
    catalog.backfill(con, c, budget_s=60)
    ids = lambda q: [h["book_id"] for h in catalog.search(con, c, q, 10)]   # noqa: E731
    assert ids("Giovanna D'arco") == [1]
    assert ids("Giovanna darco") == [1]
    assert ids("dellarte guerra") == [3]
    assert ids("giovanna mare") == [2] and ids("giovanna unicorno") == []
    con.close()


def test_the_text_leg_finds_it_too_stemmed_or_not(tmp_path):
    for lang in ("it", "en"):
        c = collections_mod.Collection(
            name="g", plugin="gutenberg", profile=None, embed_mode_default=None,
            corpus_dir=tmp_path / lang / "corpus", manifest_path=tmp_path / lang / "m.db",
            fts_dir=tmp_path / lang / "fts", lance_dir=tmp_path / lang / "lance")
        fts.index_book(lang, 7, [{"id": "gutenberg:7:0:1", "chapter": "I",
                                  "text": "La storia di Giovanna d'Arco, la pulzella."}], c)
        fts.index_book(lang, 8, [{"id": "gutenberg:8:0:1", "chapter": "I",
                                  "text": "Un arco di pietra sul fiume."}], c)
        group = fts.group_for(lang)
        hits = fts.search(group, "darco", limit=5, collection=c)
        assert [h["book_id"] for h in hits] == [7], lang      # the phrase "d arco", not every arco
        fts.close_all()
