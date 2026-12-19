"""Wikipedia: one version per article in search (operator, 2026-11-10;
docs/notes/wikipedia-one-version.md, app/hold/wiki_versions.py). The version
shown is the largest, English on a tie or when its length is unknown; the
operator chose A: the shown version with its best passage."""
from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import numpy as np

from app.store import config
from app.hold import wiki_versions
from app.plugins.wikipedia import ids

EN, DE, FR, IT = (ids.LANG_ORDINAL[c] for c in ("en", "de", "fr", "it"))


def nid(lang: str, page: int) -> int:
    return ids.native_id_of(lang, page)


def test_the_largest_version_is_shown_english_on_a_tie_or_an_unknown_length():
    # item 1: it bigger than en -> it; item 2: en = de -> en; item 3: en unknown, fr known -> en;
    # item 4: no English, fr 50, it 80 -> it
    rows = [(1, EN, 100, nid("en", 1)), (1, IT, 200, nid("it", 1)),
            (2, EN, 100, nid("en", 2)), (2, DE, 100, nid("de", 2)),
            (3, EN, 0, nid("en", 3)), (3, FR, 300, nid("fr", 3)),
            (4, FR, 50, nid("fr", 4)), (4, IT, 80, nid("it", 4)),
            (0, DE, 999, nid("de", 9))]                                   # no item: not in the map
    qid, lang, tok, n = (np.array(c, dtype=np.int64) for c in zip(*rows))
    m = wiki_versions.arrays(qid, lang, tok, n)
    shown = {int(q): int(m["mem_nid"][m["item_start"][i]]) for i, q in enumerate(m["item_qid"])}
    assert shown == {1: nid("it", 1), 2: nid("en", 2), 3: nid("en", 3), 4: nid("it", 4)}
    assert nid("de", 9) not in set(m["doc_nid"].tolist())
    assert list(m["doc_nid"]) == sorted(m["doc_nid"])


def test_the_claims_are_a_star_around_the_version_shown():
    rows = [(7, EN, 500, nid("en", 7)), (7, IT, 100, nid("it", 7)), (7, DE, 300, nid("de", 7)),
            (8, EN, 100, nid("en", 8)), (8, DE, 900, nid("de", 8)),
            (9, FR, 10, nid("fr", 9))]                                     # one version: no claim
    qid, lang, tok, n = (np.array(c, dtype=np.int64) for c in zip(*rows))
    out = list(wiki_versions.claims(wiki_versions.arrays(qid, lang, tok, n)))
    pairs = [(c["subject"], c["object"]) for c in out]
    assert pairs == [(f"wikipedia:{nid('de', 7)}", f"wikipedia:{nid('en', 7)}"),
                     (f"wikipedia:{nid('it', 7)}", f"wikipedia:{nid('en', 7)}"),
                     (f"wikipedia:{nid('en', 8)}", f"wikipedia:{nid('de', 8)}")], \
        "n-1 claims per article, every one against the version shown (the largest)"
    c = out[2]
    assert c["type"] == "same-work" and c["subject_lang"] == "en" and c["object_lang"] == "de"
    assert c["evidence"] == {"wikidata": "Q8", "subject_tokens": 100, "object_tokens": 900}
    assert c["confidence"] == "1" and c["method"] == {"kind": "wikidata"}


def test_nothing_in_search_or_the_worker_groups_wikipedia_by_itself():
    """Operator, 2026-11-10: "I don't want to silently hijack the searches of
    the other peers": the grouping is an annotations collection's, never the
    wikipedia collection's own logic. The one user allowed is the method that
    WRITES that annotations collection's claims (app/hold/annotation_methods.py,
    2026-11-12: re-run by the node once wikipedia's snapshot moves) — claims a
    peer holds or not and a reader applies or not, as before."""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "app"
    users = sorted(p.relative_to(root).as_posix() for p in root.rglob("*.py")
                   if "wiki_versions" in p.read_text(encoding="utf-8")
                   # itself, and the table of where each module went (app/_moved.py), which names them all
                   and p.name not in ("wiki_versions.py", "_moved.py"))
    assert users == ["hold/annotation_methods.py"], users


def test_the_claims_name_only_documents_the_records_hold_never_a_degraded_one():
    """München, 2026-12-15 (wikipedia at parser 7, step 9): an archive page the
    dump now reads is DEGRADED for its dump twin, and the records build leaves
    it out; a claim naming it names a record no snapshot holds (21,755,889 ends
    refused). The method claims the twin instead. Read from a real manifest:
    `from_manifest` called a reader embed_select no longer has (548f039c), so
    the method could not run at all. Then (the same day) two WITHDRAWN pages —
    in scope, an error, no text — refused the create: no record either."""
    from app.store import db
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE documents (native_id TEXT, tokens INTEGER, in_scope INTEGER, error TEXT)")
    archive_en = ids.native_id_of("en", 5, archive=True)
    withdrawn = "withdrawn: eswiki's run 20261101 no longer holds page 5 (its run 20260801 did)"
    rows = [(archive_en, 900, db.SCOPE_DEGRADED, None),           # degraded for its twin below
            (nid("en", 5), 0, 1, None),                           # the twin: length not measured yet
            (nid("de", 5), 300, 1, None),
            (nid("es", 5), 40, 1, withdrawn),                     # withdrawn: no record
            (ids.native_id_of("it", 5, archive=True), 50, 1, None),   # layer 1, in use
            (nid("ru", 5), 60, 0, None),                          # scoped out: not built here
            ("Q42", 10, 1, None),                                 # not a wikipedia id
            (nid("fr", 6), 70, 1, None)]                          # no item: not in the map
    con.executemany("INSERT INTO documents VALUES (?, ?, ?, ?)", [(str(a), b, c, d) for a, b, c, d in rows])
    pages = {EN: [5], DE: [5], IT: [5], FR: []}
    asked = []

    def qids_for(collection, langs):
        asked.append(sorted(langs))
        return {o: (np.array(pages[o], dtype=np.int64), np.full(len(pages[o]), 7, dtype=np.int64))
                for o in langs}

    m = wiki_versions.from_manifest(SimpleNamespace(name="wikipedia.next", plugin="wikipedia"), con,
                                    qids_for=qids_for)
    out = list(wiki_versions.claims(m))
    ends = {e for c in out for e in (c["subject"], c["object"])}
    assert f"wikipedia:{archive_en}" not in ends, "a degraded document is never a claim's end"
    assert f"wikipedia:{nid('es', 5)}" not in ends, "nor a withdrawn one"
    assert ends == {f"wikipedia:{nid('en', 5)}", f"wikipedia:{nid('de', 5)}",
                    f"wikipedia:{ids.native_id_of('it', 5, archive=True)}"}
    assert asked == [[EN, DE, FR, IT]]
    shown = int(m["mem_nid"][m["item_start"][0]])
    assert shown == nid("en", 5), "English shown while its length is unknown, as before"


def test_the_method_names_exactly_the_documents_the_records_build_plans():
    """One rule for both (`db.makes_a_record`): every in_scope the manifest
    holds (unset, scoped out, in use, HELD, DEGRADED) with and without an
    error — the method keeps a row iff the records build plans it."""
    from app.store import db
    from app.pack import build as pack_build, slicing
    from app.plugins.met import SOURCE
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE documents (uid TEXT, native_id TEXT, path TEXT, lang TEXT, tokens INTEGER, "
                "in_scope INTEGER, error TEXT)")
    grid = [(s, e) for s in (None, 0, 1, db.SCOPE_HELD, db.SCOPE_DEGRADED)
            for e in (None, "withdrawn: its run no longer holds it", "parse: ValueError")]
    con.executemany("INSERT INTO documents VALUES (?, ?, 'p', NULL, 1, ?, ?)",
                    [(f"met:{n}", str(n), s, e) for n, (s, e) in enumerate(grid, 1)])
    page = con.execute("SELECT rowid, uid, native_id, path, lang, in_scope, error FROM documents").fetchall()
    planned, _ = pack_build._plan_rows(page, SOURCE, "met", slicing.scheme_for("met"), None)
    nids, _ = wiki_versions.held_documents(con)
    assert sorted(int(n) for n in nids) == sorted(o for _, _, o in planned)
    assert len(planned) == 2, "in use and HELD, each without an error"
