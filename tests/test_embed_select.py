"""wikipedia's smart embedding (app/engines/embed_select.py; operator, 2026-11-02:
"download and embed english only, plus all the articles that are either
missing or that are longer in another language; in this case pick only the
longer article in another language … Make it the default option";
"Interpretation A is fine")."""
from __future__ import annotations

import json
import sqlite3
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from app.engines import collections as collections_mod, embed_select as es, slice_scope
from app.plugins.wikipedia import ids

EN, DE, FR, IT = (ids.LANG_ORDINAL[x] for x in ("en", "de", "fr", "it"))


def _sel(rows):
    lang, qid, tokens = zip(*rows)
    return list(es.smart(np.array(lang), np.array(qid), np.array(tokens), english=EN))


def test_english_always_and_the_longest_other_only_where_english_is_shorter():
    assert _sel([(EN, 1, 500), (DE, 1, 400), (FR, 1, 300)]) == [True, False, False]
    # German longer than English: German too, and only German (the longest)
    assert _sel([(EN, 2, 300), (DE, 2, 900), (FR, 2, 600), (IT, 2, 800)]) == [True, True, False, False]


def test_no_english_article_takes_the_longest_other_one():
    assert _sel([(DE, 3, 100), (FR, 3, 700), (IT, 3, 200)]) == [False, True, False]


def test_ties_go_to_the_lower_language_ordinal_then_the_first_document():
    assert _sel([(IT, 4, 500), (DE, 4, 500), (FR, 4, 500)]) == [False, True, False]
    assert _sel([(DE, 5, 500), (DE, 5, 500)]) == [True, False]


def test_nothing_is_declined_on_a_guess():
    # no Wikidata item: kept, whatever its length
    assert _sel([(DE, 0, 900), (FR, 0, 0)]) == [True, True]
    # length not known yet: kept, and an English one of unknown length keeps nothing out
    assert _sel([(EN, 6, 300), (DE, 6, 0)]) == [True, True]
    assert _sel([(EN, 7, 0), (DE, 7, 50), (FR, 7, 40)]) == [True, True, False]
    # an unknown language is kept
    assert _sel([(-1, 8, 10), (EN, 8, 900)]) == [True, True]


def test_ids_decode_both_layers():
    a = ids.native_id_of("de", 1234, archive=True)
    d = ids.native_id_of("fr", 98765)
    lang, page = es.decode(np.array([a, d]))
    assert list(lang) == [DE, FR] and list(page) == [1234, 98765]


def test_lookup_names_the_item_of_each_page():
    pages, qids = np.array([3, 10, 42]), np.array([7, 70, 420])
    assert list(es.lookup(pages, qids, np.array([42, 5, 3, 99]))) == [420, 0, 7, 0]


def test_a_page_props_pack_gives_each_page_its_item(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    rows = [b"\xff(12,'wikibase_item','Q7',NULL)",
            b"(5,'wikibase_item','Q42',NULL),(5,'defaultsort','Adams',NULL)",
            b"(9,'disambiguation','',NULL)"]
    pq.write_table(pa.table({"page": pa.array([12, 5, 9], pa.int64()), "start": [0, 0, 0], "end": [0, 0, 0],
                             "rows": pa.array(rows, pa.binary())}), tmp_path / "p.parquet")
    pages, qids = es.qids_of_pack(tmp_path / "p.parquet")
    assert list(pages) == [5, 12] and list(qids) == [42, 7]


# ---- the pass ---------------------------------------------------------------

def _manifest(rows):
    con = sqlite3.connect(":memory:", isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE documents (uid TEXT, native_id TEXT, tokens INTEGER, embed_done INTEGER, "
                "in_scope INTEGER DEFAULT 1, rdf_done INTEGER DEFAULT 1, fts_done INTEGER DEFAULT 1, "
                "error TEXT, retries INTEGER DEFAULT 0)")
    con.execute("CREATE TABLE control (key TEXT PRIMARY KEY, value TEXT)")
    for i, (lang, page, tokens, done) in enumerate(rows):
        con.execute("INSERT INTO documents(uid, native_id, tokens, embed_done) VALUES (?,?,?,?)",
                    (f"u{i}", str(ids.native_id_of(lang, page)), tokens, done))
    return con


def _coll(tmp_path, **kw):
    return SimpleNamespace(name="wikipedia", plugin="wikipedia", embed_select=kw.get("select"),
                           embed_slices=kw.get("slices"), snapshot="20261001", corpus_dir=tmp_path)


#: page -> item, per language (the packs' answer)
ITEMS = {"en": {1: 100, 2: 200}, "de": {11: 100, 12: 200, 13: 300}, "fr": {21: 300, 22: 0}}


def _qids(collection, langs):
    out = {}
    for lang, m in ITEMS.items():
        pages = np.array(sorted(p for p, q in m.items() if q), dtype=np.int64)
        out[ids.LANG_ORDINAL[lang]] = (pages, np.array([m[p] for p in pages], dtype=np.int64))
    return {o: v for o, v in out.items() if o in langs}


def _done(con):
    return [r[0] for r in con.execute("SELECT embed_done FROM documents ORDER BY rowid")]


def test_the_pass_declines_the_redundant_and_keeps_what_is_embedded(tmp_path):
    con = _manifest([("en", 1, 500, 0),     # item 100, English
                     ("de", 11, 300, 0),    # item 100, shorter than English: declined
                     ("en", 2, 100, 1),     # item 200, English, already embedded
                     ("de", 12, 900, 0),    # item 200, longer than English: embedded
                     ("de", 13, 200, 1),    # item 300, no English, shorter than French: kept (embedded already)
                     ("fr", 21, 400, 0),    # item 300, the longest: embedded
                     ("fr", 22, 50, 0)])    # no item: kept
    c = _coll(tmp_path)
    assert es.policy(c) == "smart" and not es.ready(con, c)
    out = es.apply(con, c, qids_for=_qids)
    assert out["selected"] == 5 and out["declined"] == 2 and out["newly_declined"] == 1
    assert _done(con) == [0, -1, 1, 0, 1, 0, 0], "an embedded document keeps its vectors"
    assert es.ready(con, c)
    assert es.apply(con, c, qids_for=_qids) == {"skipped": "up to date"}
    # a new document: the pass is redone for it
    con.execute("INSERT INTO documents(uid, native_id, tokens, embed_done) VALUES ('u7', ?, 1000, 0)", (str(ids.native_id_of("it", 5)),))
    assert not es.ready(con, c)
    es.apply(con, c, qids_for=_qids)
    assert es.ready(con, c) and _done(con)[-1] == 0


def test_all_unwinds_the_marks_and_the_file_can_say_so(tmp_path):
    con = _manifest([("en", 1, 500, 0), ("de", 11, 300, 0)])
    es.apply(con, _coll(tmp_path), qids_for=_qids)
    assert _done(con) == [0, -1]
    every = _coll(tmp_path, select="all")
    assert es.policy(every) == "all" and not es.ready(con, every)
    es.apply(con, every)
    assert _done(con) == [0, 0] and es.ready(con, every)
    assert con.execute("SELECT COUNT(*) FROM control").fetchone()[0] == 0


def test_embed_slices_narrow_the_smart_choice_too(tmp_path):
    con = _manifest([("en", 1, 500, 0), ("de", 12, 900, 0), ("fr", 22, 50, 0)])
    c = _coll(tmp_path, slices=("lang=en",))
    assert slice_scope.embedded(c) is None, "the smart pass owns the marks"
    assert slice_scope.embedded(_coll(tmp_path, select="all", slices=("lang=en",))) == ("lang=en",)
    es.apply(con, c, qids_for=_qids)
    assert _done(con) == [0, -1, -1]


def test_a_stop_ends_the_pass_at_a_window_and_it_resumes(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "WINDOW", 1)
    con = _manifest([("en", 1, 500, 0), ("de", 11, 300, 0), ("de", 13, 10, 0)])
    stop = threading.Event()
    stop.set()
    out = es.apply(con, _coll(tmp_path), stop=stop, qids_for=_qids)
    assert out["interrupted"] and not es.ready(con, _coll(tmp_path))
    es.apply(con, _coll(tmp_path), qids_for=_qids)
    assert es.ready(con, _coll(tmp_path)) and _done(con) == [0, -1, 0]


def test_a_missing_page_props_defers_the_pass(tmp_path):
    con = _manifest([("en", 1, 500, 0)])
    out = es.apply(con, _coll(tmp_path))
    assert "page_props not on disk" in out["deferred"] and not es.ready(con, _coll(tmp_path))


def test_only_wikipedia_defaults_to_smart_and_another_plugin_is_skipped(tmp_path):
    assert es.policy(SimpleNamespace(plugin="gutenberg", embed_select=None)) == "all"
    con = _manifest([("en", 1, 500, 0)])
    g = SimpleNamespace(name="g", plugin="gutenberg", embed_select="smart", embed_slices=None)
    assert "no such grouping" in es.apply(con, g)["skipped"]


# ---- the collection file ------------------------------------------------------

def test_the_file_states_embed_select_and_refuses_another_value(tmp_path):
    from app.engines import collection_file
    assert collection_file._parse("embed_select", "smart", "f") == "smart"
    assert collection_file._parse("embed_select", "default", "f") is None
    with pytest.raises(collection_file.SetRefused, match="embed_select is one of"):
        collection_file._parse("embed_select", "some", "f")


def test_the_loader_reads_embed_select_and_refuses_smart_where_nothing_groups(tmp_path, isolated_config,
                                                                             monkeypatch):
    from app.hold import collection as col
    from tests.hold.conftest import KEY, NOW, PLATFORM, fake_embed, fake_query_embed
    from tests.hold.test_template import recipe
    root = tmp_path / "louise"
    (root / "collections").mkdir(parents=True)
    cx = col.create_from_recipe(root / "collections", "gutenberg", recipe(), platform_image=PLATFORM,
                                embed=fake_embed, embed_query=fake_query_embed, name="gutenberg",
                                key=KEY, now=NOW)
    cfg = tmp_path / "config"
    (cfg / "collections").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("LOUISE_ROOT", str(root))
    monkeypatch.setenv("CONFIG_DIR", str(cfg))
    monkeypatch.setattr(collections_mod.config, "DATA_DIR", root)
    path = cfg / "collections" / "gutenberg.toml"
    base = (f'codex = "{cx.collection_id}"\nslices = "all"\nkinds = ["records", "vectors"]\n'
            'share = false\n\n[encoder]\nurl = "http://enc:8080"\napi = "openai"\n'
            'embed_model = "m"\nquery_model = "m"\n')
    path.write_text(base.replace("share = false", 'embed_select = "all"\nshare = false'))
    assert collections_mod._load_one(path).embed_select == "all"
    path.write_text(base.replace("share = false", 'embed_select = "smart"\nshare = false'))
    with pytest.raises(ValueError, match="no such grouping"):
        collections_mod._load_one(path)
    path.write_text(base.replace("share = false", 'embed_select = "loud"\nshare = false'))
    with pytest.raises(ValueError, match="embed_select is one of all, smart"):
        collections_mod._load_one(path)


def test_the_card_names_the_languages_held_not_hand_populated():
    from app.surfaces import web
    from app.node import collection_card
    from app.acquire.specs import ACQUIRE_REGISTRY
    assert ACQUIRE_REGISTRY["wikipedia"].profile_mode == "additive"
    held = SimpleNamespace(plugin="wikipedia", profile=None, slices=("lang=en", "lang=it"))
    assert collection_card._profile_label(held) == "en,it"
    assert collection_card._profile_held(held) == ["en", "it"]
    # a file naming nothing (the node's `slices = []`) is still said as such
    assert collection_card._profile_label(SimpleNamespace(plugin="wikipedia", profile=None, slices=())) == \
        "(hand-populated)"
    assert collection_card._profile_label(SimpleNamespace(plugin="wikipedia", profile="en,de", slices=None)) == "en,de"


def test_the_card_offers_the_choice_only_where_the_plugin_groups():
    from app.surfaces import web
    from app.node import collection_card
    wiki = SimpleNamespace(plugin="wikipedia", embed_select=None)
    assert collection_card._embed_select_view(wiki) == {"policy": "smart", "stated": None}
    assert collection_card._embed_select_view(SimpleNamespace(plugin="wikipedia", embed_select="all"))["policy"] == "all"
    assert collection_card._embed_select_view(SimpleNamespace(plugin="gutenberg", embed_select=None)) is None


def test_the_route_writes_the_file_and_refuses_another_value(monkeypatch):
    from fastapi import HTTPException
    from app.engines import collection_file
    from app.surfaces import web
    monkeypatch.setattr(web, "_collection_or_404", lambda name: SimpleNamespace(name=name))
    written = []
    monkeypatch.setattr(collection_file, "set_values", lambda name, values: written.append((name, values)))
    assert web.collection_embed_select("wikipedia", web.EmbedSelectBody(value="all"))["embed_select"] == "all"
    assert written == [("wikipedia", {"embed_select": "all"})]
    with pytest.raises(HTTPException):
        web.collection_embed_select("wikipedia", web.EmbedSelectBody(value="most"))


def test_the_card_names_the_profile_a_running_pass_fetches():
    """The Louvre, 2026-12-12: `slices = []` while its `--profile full` pass
    ran read "(hand-populated)"; the pass's listing names the profile."""
    from app.surfaces import web
    from app.node import collection_card
    empty = SimpleNamespace(plugin="louvre", profile=None, slices=())
    assert collection_card._profile_label(empty, pass_profile="full", active=True) == "full (fetching)"
    assert collection_card._profile_label(empty, pass_profile="full", active=False) == "full (fetch not finished)"
    assert collection_card._profile_label(empty) == "(hand-populated)"
    # the file's own profile wins once the pass has written it
    named = SimpleNamespace(plugin="louvre", profile="full", slices=None)
    assert collection_card._profile_label(named, pass_profile="demo", active=True) == "full"


def test_a_step_sister_s_card_names_what_she_reads_never_hand_populated(monkeypatch):
    """The operator, 2026-12-14: "Why profile is still hand populated?" —
    a step-sister's corpus is written by her read stage."""
    from app.surfaces import web
    from app.node import collection_card
    from app.hold import codex as cx
    monkeypatch.setattr(cx, "is_step", lambda codex: codex == "step")
    sis = SimpleNamespace(plugin="step", profile=None, slices="all", codex="step")
    assert collection_card._profile_label(sis) == "every figure of her source"
    assert collection_card._profile_label(SimpleNamespace(plugin="step", profile=None, slices=(), codex="step")) \
        == "nothing yet: grow her to choose"
    assert collection_card._profile_label(SimpleNamespace(plugin="step", profile=None, slices=("view=on",),
                                              codex="step")) == "1 choice of her source's figures"
    assert collection_card._profile_label(SimpleNamespace(plugin="louvre", profile=None, slices=(), codex=None)) \
        == "(hand-populated)"


def test_the_columns_are_narrow_and_a_deleted_rowid_is_no_document(tmp_path):
    """München, 2026-12-14: the preview was killed at 6 GB on 53.4 M
    documents (123 bytes a document as measured on 5 M synthetic ones; 54
    now). The columns are indexed by rowid, int8 / int32, and a rowid no
    document holds is in no count and no choice."""
    con = _manifest([("en", 1, 500, 0), ("de", 11, 400, 0), ("fr", 21, 300, 0), ("de", 12, 900, 0)])
    con.execute("DELETE FROM documents WHERE uid='u2'")
    m = es.columns(con)
    assert (m["lang"].dtype, m["page"].dtype, m["tokens"].dtype) == (np.int8, np.int32, np.int32)
    assert m["lang"][0] == es.ABSENT and m["lang"][3] == es.ABSENT, "rowid 0 and the deleted row 3"
    rowids, selected, counts = es.decide(_coll(tmp_path, select="smart"), con, qids_for=_qids)
    assert list(rowids) == [1, 2, 4] and counts["documents"] == 3
    # en 1 (item 100) kept; de 11 (item 100, shorter) declined; de 12 (item 200, no English) kept
    assert list(selected) == [True, False, True]


def test_a_degraded_archive_page_does_not_decline_its_own_twin(tmp_path):
    """Wikipedia at parser 7: the archive page (layer 1, degraded for its
    dump twin) and the twin share their language and item. The archive's
    length counts its title once a paragraph, so it measured longer and
    declined the twin — which would then be embedded nowhere."""
    from app.store import db
    con = _manifest([("de", 11, 300, 0), ("fr", 21, 200, 0)])          # de 11 and fr 21: no English
    archive = ids.native_id_of("de", 11, archive=True)
    con.execute("INSERT INTO documents(uid, native_id, tokens, embed_done, in_scope) VALUES (?,?,?,?,?)",
                ("old", str(archive), 5000, 0, db.SCOPE_DEGRADED))
    items = {**ITEMS, "de": {11: 300, 12: 200, 13: 300}}

    def qids(collection, langs):
        out = {}
        for lang, m in items.items():
            pages = np.array(sorted(p for p, q in m.items() if q), dtype=np.int64)
            out[ids.LANG_ORDINAL[lang]] = (pages, np.array([m[p] for p in pages], dtype=np.int64))
        return {o: v for o, v in out.items() if o in langs}
    rowids, selected, counts = es.decide(_coll(tmp_path, select="smart"), con, qids_for=qids)
    assert list(rowids) == [1, 2] and counts["documents"] == 2, "the degraded page competes for nothing"
    # item 300: the twin de 11 (300 tokens) is the longest in use, fr 21 (200) declined
    assert list(selected) == [True, False]


def test_english_first_and_the_rest_once_their_lengths_are_known(tmp_path):
    """Operator, 2026-12-14: "You fucking start anyway from english
    articles, it is more than enough to keep the card busy until we don't
    know the dize of the non English articles". Wikipedia at parser 7: the
    scan adds the dump twins with no length (only the text index writes
    `tokens`); before this they were kept on the unknown length and never
    decided again (München's preview: 501,642 of 53.4 M declined)."""
    con = _manifest([("en", 1, 0, 0),       # item 100, English, not indexed yet
                     ("de", 11, 0, 0),      # item 100, not indexed yet
                     ("en", 2, 100, 0),     # item 200, English, indexed
                     ("de", 12, 900, 0),    # item 200, indexed, longer
                     ("fr", 22, 0, 0)])     # no item: nothing to wait for
    con.execute("UPDATE documents SET fts_done=0 WHERE uid IN ('u0','u1','u4')")
    c = _coll(tmp_path)
    out = es.apply(con, c, qids_for=_qids)
    assert out["waiting"] == 1 and out["length_unknown"] == 3 and out["declined"] == 0
    # English embedded now; de 11 held back; item 200 decided; fr 22 kept
    assert _done(con) == [0, -1, 0, 0, 0]
    assert es.ready(con, c), "the encoder starts on what is decided"
    # the text index measures u0 and u4: something still waits, nothing redone
    con.execute("UPDATE documents SET fts_done=1, tokens=500 WHERE uid='u0'")
    con.execute("UPDATE documents SET fts_done=1, tokens=10 WHERE uid='u4'")
    assert es.ready(con, c)
    # ... and u1, the last: the text index is done, the pass is redone
    con.execute("UPDATE documents SET fts_done=1, tokens=300 WHERE uid='u1'")
    assert not es.ready(con, c)
    out = es.apply(con, c, qids_for=_qids)
    assert out["waiting"] == 0 and out["declined"] == 1 and _done(con) == [0, -1, 0, 0, 0]
    assert es.ready(con, c)
    # had it been longer than English, it would have been given back
    con.execute("UPDATE documents SET tokens=900 WHERE uid='u1'")
    out = es.apply(con, c, qids_for=_qids, force=True)
    assert out["given_back"] == 1 and _done(con) == [0, 0, 0, 0, 0]


def test_a_document_the_text_index_refused_waits_for_nothing(tmp_path):
    """An error or spent retries: no length will come, so nothing waits on
    it — it is kept, as any document of unknown length was."""
    from app.store import config
    con = _manifest([("en", 1, 500, 0), ("de", 11, 0, 0), ("en", 2, 100, 0), ("de", 12, 0, 0)])
    con.execute("UPDATE documents SET fts_done=0, error='x' WHERE uid='u1'")
    con.execute("UPDATE documents SET fts_done=0, retries=? WHERE uid='u3'", (config.MAX_RETRIES,))
    out = es.apply(con, _coll(tmp_path), qids_for=_qids)
    assert out["waiting"] == 0 and out["length_unknown"] == 0 and _done(con) == [0, 0, 0, 0]
    assert es.ready(con, _coll(tmp_path))


def test_the_pass_is_not_redone_every_round_when_the_columns_and_the_probe_disagree(tmp_path, monkeypatch):
    """A pass that stored "pending" while the round's probe reads "known"
    would be redone every round, the pipeline waiting on it each time."""
    con = _manifest([("en", 1, 500, 0), ("de", 11, 0, 0)])
    con.execute("UPDATE documents SET fts_done=0 WHERE uid='u1'")
    monkeypatch.setattr(es, "_LENGTH_PENDING", es._LENGTH_PENDING.replace("fts_done=0", "fts_done=7"))
    c = _coll(tmp_path)
    out = es.apply(con, c, qids_for=_qids)
    assert out["waiting"] == 0 and es.ready(con, c)


def test_the_round_asks_the_text_index_only_while_something_waits(tmp_path):
    """`ready` runs every round: the backlog probe only while documents
    wait, and through the scope index, never a scan (scheduling.md §6, 3)."""
    from app.store import db
    con = _manifest([("en", 1, 500, 0), ("de", 11, 300, 0)])
    c = _coll(tmp_path)
    es.apply(con, c, qids_for=_qids)
    seen = []
    con.set_trace_callback(seen.append)
    assert es.ready(con, c)
    con.set_trace_callback(None)
    assert not any("fts_done=0" in q for q in seen)
    real = sqlite3.connect(":memory:")
    real.executescript(db.SCHEMA)
    plan = " ".join(r[3] for r in real.execute("EXPLAIN QUERY PLAN " + es._LENGTH_PENDING, (3,)))
    assert "USING INDEX idx_documents_scope" in plan and "SCAN" not in plan, plan


def test_redo_goes_with_apply(monkeypatch):
    from app.surfaces import louise
    monkeypatch.setattr(collections_mod, "by_name", lambda n: _coll(None))
    with pytest.raises(louise.CodexError, match="--redo goes with --apply"):
        louise.cmd_dev_embed_select(SimpleNamespace(collection="wikipedia", apply=False, redo=True,
                                                    root=None))


def test_a_decline_is_final_only_once_the_pass_has_caught_up_and_nothing_waits(tmp_path):
    """Operator, 2026-12-15, on Wikipedia's rebuild: "drop any embedding not
    fitting the smart embedding profile if it requires rebuild effort". What
    acts on a declined mark — the retire of a declined twin's archive page —
    asks first whether the mark is the selection's last word: a WAITING
    article carries the same -1 and may be given back."""
    con = _manifest([("en", 1, 0, 0), ("de", 11, 0, 0), ("en", 2, 100, 0), ("de", 12, 50, 0)])
    con.execute("UPDATE documents SET fts_done=0 WHERE uid IN ('u0','u1')")
    c = _coll(tmp_path)
    assert es.declines_final(con, c) == "the smart selection has not caught up with the manifest"
    es.apply(con, c, qids_for=_qids)
    assert _done(con) == [0, -1, 0, -1], "de 11 waits, de 12 is declined: one mark for both"
    assert es.ready(con, c) and es.declines_final(con, c) == "1 article(s) still wait for the text index's lengths"
    con.execute("UPDATE documents SET fts_done=1, tokens=500 WHERE uid='u0'")
    con.execute("UPDATE documents SET fts_done=1, tokens=300 WHERE uid='u1'")
    es.apply(con, c, qids_for=_qids)
    assert _done(con) == [0, -1, 0, -1] and es.declines_final(con, c) is None
    # a new document: not caught up again until the pass has seen it
    con.execute("INSERT INTO documents(uid, native_id, tokens, embed_done) VALUES ('u4', ?, 10, 0)",
                (str(ids.native_id_of("it", 5)),))
    assert es.declines_final(con, c) is not None


def test_with_all_a_decline_is_final_once_the_slice_scope_has_caught_up(tmp_path):
    con = _manifest([("en", 1, 10, 0), ("de", 11, 10, 0)])
    assert es.declines_final(con, _coll(tmp_path, select="all")) is None, "nothing narrowed, nothing declined"
    narrowed = _coll(tmp_path, select="all", slices=["lang=en"])
    assert es.declines_final(con, narrowed).startswith("the slice scope has not caught up")
