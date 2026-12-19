"""WIKIDATA PARSER 4: `keys` SORTED BY BYTES (09 §9.5; the operator's "B",
2026-12-12; docs/notes/collection-fields.md D1).

Parser 3 wrote an entity's own id first, then its P31/P279 targets in
statement order, against 09 §9.5's "sorted by bytes". `keys` is outside
`content_hash` (09 §9.5: `[title, sections]`), so the fix moves no
records_root, no chunk and no vector: the re-creation at parser 4 takes
parser 3's lines with their `keys` rewritten in their bytes
(`hold records carry`, app/hold/line_carry.py), its vectors carried and
reconciled from that proof. Here: the carry equals a build by the book part
for part, line for line and snapshot byte for byte, and so does the build's
own `--records-from` route; nothing but `keys` moves; and a build at the
current parser stops on a line whose keys are not sorted, while a kept
older parser still builds the lines it always wrote (an update of the live
collection before its re-creation)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from app.engines import collections as collections_mod
from app.surfaces import louise
from app.hold import carry as carry_mod
from app.hold import collection as col
from app.hold import line_carry
from app.hold import records as rec
from app.hold import snapshot as sn
from app.pack import build as pack_build
from app.pack import records as pack_records
from app.plugins.wikidata import source as wsrc
from tests.hold import wikidata_runs as wr

SID, RUN = wr.SID, wr.RUN


@pytest.fixture(autouse=True)
def _tokenizer():
    from app.plugins.wikidata import chunker
    wr.register_tokenizer()
    yield
    chunker._tokenizers.pop(wr.TOKENIZER, None)


def _lines(root: Path, name: str, snap) -> dict[str, bytes]:
    out = {}
    tree = root / name / "shard"
    for s in snap.shards:
        idx = pack_records.read_index(tree / s.path)
        for k in range(len(idx.frames)):
            for line in pack_records.read_frame(tree / s.path, idx, k):
                out[json.loads(line)["uid"]] = line
    return out


def _sorted(keys: list[str]) -> bool:
    return keys == sorted(keys, key=lambda k: k.encode("utf-8"))


@pytest.fixture
def node(data_dir, config_dir, isolated_config, tmp_path, capsys):
    """wikidata at parser 3, pinned to its run, built and frozen as 2026-10,
    as the node holds it; `wikidata.next`, the same Codex at parser 4,
    created and empty."""
    root, corpus, w3 = wr.live(data_dir, config_dir, run=RUN, parser=3)
    assert louise.main(wr.create_args(root, wr.whole_recipe(root, tmp_path))) == 0
    capsys.readouterr()
    w4 = col.read(root, "wikidata.next")
    assert (w3.parser.version, w4.parser.version) == (3, 4)
    return root, corpus, w3, w4


def test_the_registry_writes_4_and_keeps_3_and_2():
    reg = collections_mod.PLUGIN_REGISTRY["wikidata"]
    assert reg.PARSER_VERSION == 4 and reg.keys_sorted
    v3, v2 = collections_mod.plugin_at(reg, 3), collections_mod.plugin_at(reg, 2)
    assert (v3.PARSER_VERSION, v3.keys_sorted) == (3, False) and (v2.PARSER_VERSION, v2.keys_sorted) == (2, False)
    # what each takes of an older parser's line: 4 sorts, the kept ones take it as written
    keys = ["wikidata:Q3331", "wikidata:Q2354973"]
    assert reg.carried_keys(keys, 3) == reg.carried_keys(keys, 2) == sorted(keys)
    assert v3.carried_keys(keys, 3) == v3.carried_keys(keys, 2) == keys and v2.carried_keys(keys, 3) is None
    assert reg.carried_keys(keys, 1) is None, "a version it does not carry from is parsed again"


def test_the_space_does_not_move(node):
    _root, _corpus, w3, w4 = node
    assert w3.collection_id != w4.collection_id and w3.space_id == w4.space_id


def test_the_carry_is_a_build_by_the_book_line_for_line_part_for_part(node, monkeypatch):
    root, corpus, _w3, _w4 = node
    old = sn.load(root / "wikidata" / "shard" / "snapshots" / f"{SID}.json")
    old_lines = _lines(root, "wikidata", old)
    unsorted = {u for u, b in old_lines.items() if not _sorted(json.loads(b)["keys"])}
    assert unsorted, "parser 3 wrote some keys out of order: the fixture is the case"
    assert len(unsorted) < len(old_lines), "and some in order: a line not moved is taken as it is"
    # BY THE BOOK: parser 4 parses every entity of the same corpus
    rec.build(root, "wikidata.next", corpus_dir=corpus, snapshot_id=SID, records_per_shard=2, log=lambda *_: None)
    book = sn.create(root, "wikidata.next", snapshot_id=SID, log=lambda *_: None)
    tree = root / "wikidata.next" / "shard"
    book_parts = {s.path: (tree / s.path).read_bytes() for s in book.shards}
    book_raw = (tree / "snapshots" / f"{SID}.json").read_bytes()
    book_lines = _lines(root, "wikidata.next", book)

    def wipe() -> None:
        shutil.rmtree(tree / "records")
        shutil.rmtree(tree / "snapshots")
        shutil.rmtree(root / "wikidata.next" / "state" / "build")
    wipe()
    parsed: list = []
    # THE BUILD'S OWN ROUTE, `records build --records-from`: parser 3's lines
    # taken with their keys sorted (`carried_keys`), none parsed
    with monkeypatch.context() as m:
        m.setattr(pack_build, "_record_of", lambda *a: parsed.append(a) or pytest.fail("parsed"))
        rec.build(root, "wikidata.next", corpus_dir=corpus, snapshot_id=SID, records_per_shard=2,
                  records_from="wikidata", log=lambda *_: None)
    built = sn.create(root, "wikidata.next", snapshot_id=SID, log=lambda *_: None)
    assert {s.path: (tree / s.path).read_bytes() for s in built.shards} == book_parts and not parsed
    wipe()
    with monkeypatch.context() as m:
        m.setattr(pack_build, "_record_of", lambda *a: parsed.append(a) or pytest.fail("parsed"))
        got = line_carry.carry(root, "wikidata.next", "wikidata", log=lambda *_: None)
    assert got.records == len(old_lines) and got.rewritten == len(unsorted) and not parsed
    mine = sn.load(tree / "snapshots" / f"{SID}.json")
    assert {s.path: (tree / s.path).read_bytes() for s in mine.shards} == book_parts, "part for part"
    assert _lines(root, "wikidata.next", mine) == book_lines, "line for line"
    assert (tree / "snapshots" / f"{SID}.json").read_bytes() == book_raw, "the snapshot, byte for byte"
    assert mine.origin_run == RUN
    # NOTHING BUT `keys` MOVED: every hash, root and count is parser 3's
    assert [(s.records_root, s.records, s.chunks, s.chunks_root) for s in mine.shards] == \
        [(s.records_root, s.records, s.chunks, s.chunks_root) for s in old.shards]
    for u, line in old_lines.items():
        a, b = json.loads(line), json.loads(book_lines[u])
        assert {k: v for k, v in a.items() if k != "keys"} == {k: v for k, v in b.items() if k != "keys"}
        assert b["keys"] == sorted(a["keys"], key=lambda k: k.encode("utf-8"))
        assert (line == book_lines[u]) == (u not in unsorted), "a line in order is taken byte for byte"
    q3331 = next(json.loads(b) for b in book_lines.values() if json.loads(b)["native_id"] == "3331")
    assert q3331["keys"] == ["wikidata:Q2354973", "wikidata:Q3331"]
    assert json.loads(old_lines[q3331["uid"]])["keys"] == ["wikidata:Q3331", "wikidata:Q2354973"]


def test_the_vectors_are_reconciled_from_the_carrys_proof(node, monkeypatch):
    root, _corpus, w3, w4 = node
    carry_mod.carry(root, "wikidata", "wikidata.next", rebuilt=True, apply=True, log=lambda *_: None)
    line_carry.carry(root, "wikidata.next", "wikidata", log=lambda *_: None)
    monkeypatch.setattr(carry_mod, "_content_table", lambda *a: pytest.fail("both snapshots read again"))
    got = carry_mod.reconcile(root, "wikidata", "wikidata.next", log=lambda *_: None)
    assert got["by"] == "line-carry" and got["reset"] == 0 and got["kept"] == got["records_after"]
    assert line_carry.proven(root, "wikidata", "wikidata.next", w3, w4) is not None


def test_the_dry_run_says_keys_and_writes_nothing(node):
    root, _corpus, _w3, _w4 = node
    said: list[str] = []
    got = line_carry.carry(root, "wikidata.next", "wikidata", dry_run=True, log=said.append)
    assert got.carried == 0 and got.snapshot["from"] == SID
    assert any("`keys`" in s for s in said), said
    assert not (root / "wikidata.next" / "state" / "build").exists()


def test_a_build_at_the_current_parser_stops_on_keys_out_of_order(node, monkeypatch):
    """The writer's guard: the parser the image writes never gives a line
    whose keys are not sorted — the build stops naming 09 §9.5, nothing is
    skipped quietly. A kept older parser (3, the live collection's update
    before its re-creation) builds the lines it always wrote."""
    root, corpus, _w3, _w4 = node
    monkeypatch.setattr(wsrc.WikidataSource, "keys_sorted", False)
    with pytest.raises(pack_build.BuildError, match=r"not sorted by bytes \(09 §9\.5\)"):
        rec.build(root, "wikidata.next", corpus_dir=corpus, snapshot_id=SID, records_per_shard=2,
                  log=lambda *_: None)
    monkeypatch.undo()
    v3 = collections_mod.plugin_at(collections_mod.PLUGIN_REGISTRY["wikidata"], 3)
    pack_build._refuse_unsorted_keys(v3, "wikidata:x", ["wikidata:Q3331", "wikidata:Q2354973"])
    # a plugin out of the registry (a test double) is held to the rule
    other = type("Other", (), {"source_id": "nowhere", "PARSER_VERSION": 1})()
    with pytest.raises(pack_records.ShardFormatError, match="not sorted"):
        pack_build._refuse_unsorted_keys(other, "x:1", ["b", "a"])


def test_a_line_is_rewritten_in_its_bytes_as_canonical_line_writes_it():
    """The byte rewrite against the decode-and-encode it stands for, on
    lines whose strings hold quotes, escapes, `,"sections":` and non-ASCII;
    and one whose earlier member holds a `"sections"` key of its own, which
    takes the slower road to the same bytes."""
    v4 = collections_mod.PLUGIN_REGISTRY["wikidata"]
    tricky = {"uid": "wikidata:1000000003331", "native_id": "1000000003331", "lang": "mul",
              "title": 'A "quoted" ,"sections": title ,"keys":["z"]', "creators": [], "date": None,
              "subjects": ["Ş", ',"keys":["a"],"sections":'],
              "keys": ["wikidata:Q3331", "wikidata:Q2354973", "wikidata:Q1é"],
              "sections": [["", 'body \\ "q"   ,"keys":["fake"]']],
              "extra": {"claims": ',"sections":[],"keys":[]'},
              "origin": "wikidatawiki/entities/20261012/wikidata-20261012-all.json.bz2#Q3331",
              "content_hash": "c" * 32, "origin_hash": "d" * 32}
    want_keys = sorted(tricky["keys"], key=lambda k: k.encode("utf-8"))
    line = pack_records.canonical_line(tricky)
    origin = lambda o, n: v4.carried_origin(o, n, 3)
    keys = lambda k: v4.carried_keys(k, 3)
    assert line_carry._keys_span(line.rstrip(b"\n")) is not None, "the fast road"
    new, u, ch, moved = line_carry.rewrite_line(line, origin, keys)
    assert new + b"\n" == pack_records.canonical_line({**tricky, "keys": want_keys})
    assert (u, ch, moved) == (tricky["uid"], "c" * 32, True)
    # keys already in order: nothing moves, the bytes are the line's
    same = pack_records.canonical_line({**tricky, "keys": want_keys})
    assert line_carry.rewrite_line(same, origin, keys) == (same.rstrip(b"\n"), tricky["uid"], "c" * 32, False)
    # a `"sections"` member inside `creators`, before `keys`: the slower road
    nested = {**tricky, "creators": [{"name": "x", "sections": ["y"]}]}
    nl = pack_records.canonical_line(nested)
    assert line_carry._keys_span(nl.rstrip(b"\n")) is None
    new2, _u, _ch, moved2 = line_carry.rewrite_line(nl, origin, keys)
    assert new2 + b"\n" == pack_records.canonical_line({**nested, "keys": want_keys}) and moved2
    # a line out of the fixed shape: the slower road, the same bytes
    odd = {**tricky, "origin_hash": None}
    new3, *_ = line_carry.rewrite_line(pack_records.canonical_line(odd), origin, keys)
    assert new3 + b"\n" == pack_records.canonical_line({**odd, "keys": want_keys})
