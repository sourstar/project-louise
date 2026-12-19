"""Some documents embedded first (app/engines/embed_first.py; operator, 2026-12-02,
"7. I agree": wikidata's 2,832 property records not yet embedded, first):
queued in the worker's embed queue, which every embed selection reads before
its rowid order — held and not embedded only — and a numeric range read as
primary-key ranges, the ids that sort inside it skipped."""
from __future__ import annotations

import pytest

from app.engines import collections as collections_mod, embed_first, licensing
from app.store import db
from app.node import worker_embed


def _collection(tmp_path):
    return collections_mod.Collection(
        name="wikidata", plugin="wikidata", profile=None, embed_mode_default=None,
        corpus_dir=tmp_path / "corpus", manifest_path=tmp_path / "m.db",
        fts_dir=tmp_path / "fts", lance_dir=tmp_path / "lance")


def _doc(con, native: str, *, embed_done: int = 0, in_scope: int = 1) -> None:
    con.execute("INSERT INTO documents(uid,source,native_id,path,in_scope,rdf_done,fts_done,embed_done) "
                "VALUES(?,?,?,?,?,1,1,?)", (f"wikidata:{native}", "wikidata", native, "p", in_scope, embed_done))


def test_a_range_is_one_primary_key_range_per_digit_count():
    assert embed_first.uid_ranges("w", 1_000_000_000, 1_000_099_999) == [("w:1000000000", "w:1000099999")]
    assert embed_first.uid_ranges("w", 5, 120) == [("w:5", "w:9"), ("w:10", "w:99"), ("w:100", "w:120")]
    assert embed_first.uid_ranges("w", 0, 3) == [("w:0", "w:3")]
    assert embed_first.parse_range("1000000000:1000099999") == (1_000_000_000, 1_000_099_999)
    for bad in ("1000", "a:b", "9:1"):
        with pytest.raises(ValueError):
            embed_first.parse_range(bad)


def test_the_properties_are_queued_and_the_worker_embeds_them_first(isolated_config, tmp_path, monkeypatch):
    c = _collection(tmp_path)
    con = db.connect(c)
    _doc(con, "42")                                     # an item, lower rowid: the backfill's first
    _doc(con, "100000001")                              # an item whose id sorts inside the range
    _doc(con, "10000001")                               # another
    _doc(con, "1000000020")                             # P20, not embedded
    _doc(con, "1000000570")                             # P570, not embedded
    _doc(con, "1000000031", embed_done=1)               # P31, embedded
    _doc(con, "1000000018", embed_done=-1)              # declined by the collection's choice
    _doc(con, "1000000017", in_scope=0)                 # not held in scope
    _doc(con, "1000000569")                             # P569, already asked by a search
    con.execute("INSERT INTO embed_queue(uid,priority,ts) VALUES('wikidata:1000000569',100,5)")

    read = [0]
    got = embed_first.queue(con, embed_first.uids_in_range(con, "wikidata", 1_000_000_000, 1_000_099_999, read),
                            now=7, window=2)
    assert (got.queued, got.already_queued, got.embedded, got.declined, got.not_in_scope) == (2, 1, 1, 1, 1)
    assert read[0] == 8, "the two items sorting inside the range are read, and skipped"
    queued = {r["uid"]: (r["priority"], r["ts"]) for r in con.execute("SELECT * FROM embed_queue")}
    assert queued == {"wikidata:1000000020": (100, 7), "wikidata:1000000570": (100, 7),
                      "wikidata:1000000569": (100, 5)}

    # the worker's own selection: the queue first, then the rowid order
    monkeypatch.setattr(licensing, "state_for", lambda col: licensing.NOT_REQUIRED)
    first = [r["uid"] for r in worker_embed._embed_candidates(con, {"embed_mode": "all"}, 4, c)]
    assert set(first[:3]) == set(queued) and first[3] == "wikidata:42"


def test_a_file_of_ids_and_what_is_not_held(isolated_config, tmp_path):
    c = _collection(tmp_path)
    con = db.connect(c)
    _doc(con, "1000000020")
    got = embed_first.queue(con, embed_first.uids_of(
        ["# properties", "1000000020", "", "wikidata:1000099998  # gone"], "wikidata"))
    assert got.queued == 1 and got.not_held == 1 and got.samples_not_held == ["wikidata:1000099998"]
    assert embed_first.queue(con, ["wikidata:1000000020"]).already_queued == 1
