"""Wikipedia: one version per article in search (operator, 2026-11-10;
docs/notes/wikipedia-one-version.md, app/wiki_versions.py). The version
shown is the largest, English on a tie or when its length is unknown; the
operator chose A: the shown version with its best passage."""
from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import numpy as np

from app import config, wiki_versions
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
                   if "wiki_versions" in p.read_text(encoding="utf-8") and p.name != "wiki_versions.py")
    assert users == ["hold/annotation_methods.py"], users


def test_the_claims_name_only_documents_the_records_hold_never_a_degraded_one():
    """München, 2026-12-15 (wikipedia at parser 7, step 9): an archive page the
    dump now reads is DEGRADED for its dump twin, and the records build leaves
    it out; a claim naming it names a record no snapshot holds (21,755,889 ends
    refused). The method claims the twin instead. Read from a real manifest:
    `from_manifest` called a reader embed_select no longer has (548f039c), so
    the method could not run at all."""
    from app import db
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE documents (native_id TEXT, tokens INTEGER, in_scope INTEGER)")
    archive_en = ids.native_id_of("en", 5, archive=True)
    rows = [(archive_en, 900, db.SCOPE_DEGRADED),                 # degraded for its twin below
            (nid("en", 5), 0, 1),                                 # the twin: length not measured yet
            (nid("de", 5), 300, 1),
            (ids.native_id_of("it", 5, archive=True), 50, 0),     # layer 1: the run no longer holds it
            ("Q42", 10, 1),                                       # not a wikipedia id
            (nid("fr", 6), 70, None)]                             # no item: not in the map
    con.executemany("INSERT INTO documents VALUES (?, ?, ?)", [(str(a), b, c) for a, b, c in rows])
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
    assert ends == {f"wikipedia:{nid('en', 5)}", f"wikipedia:{nid('de', 5)}",
                    f"wikipedia:{ids.native_id_of('it', 5, archive=True)}"}
    assert asked == [[EN, DE, FR, IT]]
    shown = int(m["mem_nid"][m["item_start"][0]])
    assert shown == nid("en", 5), "English shown while its length is unknown, as before"
