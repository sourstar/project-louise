"""tools/wikidata_previous_run.py: the rows the scan of 12-10 moved to the
next dump unhashed go back to the line their record was parsed from, and the
next scan (with 91b8479d) judges each by content."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.engines import collections as collections_mod, discovery
from app.store import db
from app.plugins.base import DiscoverState
from app.plugins.wikidata import pack
from app.plugins.wikidata.source import WikidataSource, split_locator
from tests.test_plugins_wikidata_source import a_dump, entity_lines
from tools import wikidata_previous_run as wpr


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    from app.store import derived
    monkeypatch.setattr(derived, "STAGE_FREE", 0.0)
    pack.reset_caches()
    yield
    pack.reset_caches()


def _edited(line: bytes) -> bytes:
    obj = json.loads(line)
    obj["labels"]["en"] = {"language": "en", "value": "edited between the dumps"}
    return json.dumps(obj).encode()


def _scan(src, corpus: Path, run: str, state_dir: Path) -> list:
    state_dir.mkdir(parents=True, exist_ok=True)
    return [r for r in src.discover(DiscoverState(corpus_root=corpus, state_dir=state_dir, snapshot=run))
            if r.scope == "document"]


def test_the_moved_rows_go_back_and_the_next_scan_finds_the_edited_entity(tmp_path, isolated_config):
    corpus = tmp_path / "corpus"
    lines = entity_lines()
    new = json.loads(lines[1])
    new["id"] = "Q999999"
    # the next dump: an entity new at its head (every index moves), Q3331 edited
    later = [json.dumps(new).encode(), *lines[:5], _edited(lines[5])]
    a, b = a_dump(corpus, "20261012", lines), a_dump(corpus, "20261123", later)
    col = collections_mod.Collection(
        name="wikidata", plugin="wikidata", profile=None, embed_mode_default=None, corpus_dir=corpus,
        manifest_path=tmp_path / "wikidata" / "state" / "manifest.db", fts_dir=tmp_path / "wikidata" / "fts",
        lance_dir=tmp_path / "wikidata" / "lancedb")
    state_dir = col.manifest_path.parent
    src = WikidataSource(languages=("en",))
    _scan(src, corpus, "20261012", tmp_path / "scratch-a")
    # THE NODE'S STATE: old-run unlinked the 20261012 dump, its pack stays
    a.unlink()
    refs_b = _scan(src, corpus, "20261123", state_dir)
    con = db.connect(col)
    # THE DEFECT'S STATE: every entity at the next dump's locator, no hash, parsed
    con.executemany("INSERT INTO documents(uid,source,native_id,path,rdf_done,updated_at) VALUES(?,?,?,?,1,0)",
                    [(f"wikidata:{r.native_id}", "wikidata", r.native_id, r.locator) for r in refs_b])
    con.commit()
    con.close()
    assert (state_dir / "wikidata_scan_cursor.json").is_file()

    dry = wpr.run(col, "20261012", apply=False, log=lambda m: None)
    assert dry["repointed"] == 5 and not dry["cursor_cleared"]
    out = wpr.run(col, "20261012", apply=True, log=lambda m: None, workers=3)
    assert out["repointed"] == 5 and out["cursor_cleared"] and not out["interrupted"]
    con = db.connect(col)
    paths = dict(con.execute("SELECT uid, path FROM documents").fetchall())
    assert split_locator(paths["wikidata:999999"])[0] == b, "new in the next dump: left"
    assert {split_locator(p)[0] for u, p in paths.items() if u != "wikidata:999999"} == {a}
    assert split_locator(paths["wikidata:3331"]) == (a, 5)
    again = wpr.run(col, "20261012", apply=True, log=lambda m: None)
    assert again["repointed"] == 0 and again["already"] == 5, "resumable: a re-run moves nothing"

    # the next scan, as the book makes it: the edited entity changed, the rest relocated
    refs = _scan(src, corpus, "20261123", state_dir)
    counts = {k: 0 for k in ("seen", "added", "changed", "missing", "container_errors", "relocated",
                             "resigned", "retired", "superseded", "withdrawn")}
    assert discovery._apply_batch(con, src, refs, counts, None, wait=True, withdraw=None, collection=None)
    assert counts["changed"] == 1 and counts["relocated"] == 4, counts
    row = con.execute("SELECT path, rdf_done, txt_hash FROM documents WHERE uid='wikidata:3331'").fetchone()
    assert split_locator(row[0]) == (b, 6) and row[1] == 0 and row[2]
    kept = con.execute("SELECT COUNT(*) FROM documents WHERE rdf_done=1 AND txt_hash IS NOT NULL").fetchone()[0]
    assert kept == 4, "the unchanged keep every mark, hashed now"
    con.close()


def test_an_entity_the_next_run_no_longer_holds_is_withdrawn(tmp_path):
    """06 §6.1's deletion signal, as wikipedia's: 29,459 entities 20261123 no
    longer lists stayed live rows on the 20261012 lines (2026-12-18). Read
    from the previous run's PACK, its dump file gone; an entity pruned in the
    previous run (the scholarly article) is never signalled."""
    corpus = tmp_path / "corpus"
    lines = entity_lines()          # Q42, Q5, Q33010486 (pruned), P31, Q2711, Q3331
    a = a_dump(corpus, "20261012", lines)
    a_dump(corpus, "20261123", [lines[0], lines[1], lines[2], lines[5]])     # P31 and Q2711 gone
    src = WikidataSource(languages=("en",))
    _scan(src, corpus, "20261012", tmp_path / "scratch-a")
    a.unlink()
    (tmp_path / "s").mkdir()
    refs = list(src.discover(DiscoverState(corpus_root=corpus, state_dir=tmp_path / "s", snapshot="20261123")))
    gone = sorted((r.native_id, r.extra.get("reason")) for r in refs if r.deleted)
    from app.plugins.wikidata import ids
    assert gone == sorted([("2711", "withdrawn"), (str(ids.PROPERTY_BASE + 31), "withdrawn")])
    g = next(r for r in refs if r.native_id == "2711")
    assert g.error.startswith("withdrawn: wikidata's run 20261123 no longer holds Q2711 (its run 20261012 did)")
    assert split_locator(g.locator) == (a, 4)
    assert [r.native_id for r in refs if not r.deleted] == ["42", "5", "3331"]


def test_a_first_run_signals_nothing(tmp_path):
    corpus = tmp_path / "corpus"
    a_dump(corpus, "20261123")
    (tmp_path / "s").mkdir()
    refs = list(WikidataSource(languages=("en",)).discover(
        DiscoverState(corpus_root=corpus, state_dir=tmp_path / "s", snapshot="20261123")))
    assert refs and not any(r.deleted for r in refs)


def test_the_id_bitmap():
    import numpy as np

    from app.plugins.wikidata import ids
    from app.rage.gone import IdBitmap
    b = IdBitmap((0, ids.PROPERTY_BASE))
    b.add(np.array([1, 9, 140_000_000, ids.PROPERTY_BASE + 31]))
    got = b.has(np.array([1, 2, 9, 140_000_000, 150_000_000, ids.PROPERTY_BASE + 31, ids.PROPERTY_BASE + 32]))
    assert got.tolist() == [True, False, True, True, False, True, False]


def test_a_null_pruned_reads_as_not_pruned(tmp_path, monkeypatch):
    import pyarrow as pa
    corpus = tmp_path / "corpus"
    lines = entity_lines()
    a_dump(corpus, "20261012", lines)
    a_dump(corpus, "20261123", [lines[0], lines[1], lines[2], lines[5]])
    src = WikidataSource(languages=("en",))
    _scan(src, corpus, "20261012", tmp_path / "scratch-a")
    real = pack.index_columns

    def nulled(path):
        t = real(path)
        i = t.schema.get_field_index("pruned")
        return t.set_column(i, "pruned", pa.array([None] * t.num_rows, pa.bool_()))
    monkeypatch.setattr(pack, "index_columns", nulled)
    (tmp_path / "s").mkdir()
    refs = list(src.discover(DiscoverState(corpus_root=corpus, state_dir=tmp_path / "s", snapshot="20261123")))
    assert sorted(r.native_id for r in refs if r.deleted) == sorted(["2711", "1000000031"])


def test_the_walk_says_where_it_is(tmp_path):
    corpus = tmp_path / "corpus"
    a_dump(corpus, "20261123")
    said: list[str] = []
    (tmp_path / "s").mkdir()
    list(WikidataSource(languages=("en",)).discover(
        DiscoverState(corpus_root=corpus, state_dir=tmp_path / "s", snapshot="20261123", say=said.append)))
    assert any(str(m).startswith("wikidata-20261123-all.json.bz2: chunk file 1 of ") for m in said), said


def _now_a_scholarly_article(line: bytes) -> bytes:
    obj = json.loads(line)
    obj.setdefault("claims", {})["P31"] = [{"mainsnak": {"snaktype": "value", "property": "P31", "datavalue": {
        "type": "wikibase-entityid", "value": {"entity-type": "item", "id": "Q13442814"}}},
        "type": "statement", "rank": "normal"}]
    return json.dumps(obj).encode()


def test_an_entity_the_next_run_prunes_is_withdrawn_naming_the_rule(tmp_path):
    """Operator, 2026-12-18, choice B ("add a new pruned reason"): the 799
    entities 20261012 held as records and 20261123 holds as scholarly
    articles (D1 prunes them) are deleted with 09 §9.4's reason `pruned`,
    the note naming the rule — not kept on the previous run's lines; the
    records build reads the reason back from the manifest's error."""
    from app.plugins.wikidata import source as wsource
    corpus = tmp_path / "corpus"
    lines = entity_lines()          # Q42, Q5, Q33010486 (pruned), P31, Q2711, Q3331
    a_dump(corpus, "20261012", lines)
    a_dump(corpus, "20261123", lines[:5] + [_now_a_scholarly_article(lines[5])])
    src = WikidataSource(languages=("en",))
    _scan(src, corpus, "20261012", tmp_path / "scratch-a")
    (tmp_path / "s").mkdir()
    refs = list(src.discover(DiscoverState(corpus_root=corpus, state_dir=tmp_path / "s", snapshot="20261123")))
    gone = [r for r in refs if r.deleted]
    assert [(r.native_id, r.extra["reason"], r.extra["pruned"]) for r in gone] == [
        ("3331", "pruned", wsource.PRUNING_RULE)]
    assert gone[0].error == ("pruned: wikidata's run 20261123 holds Q3331 under the pruning rule "
                             "D1 (scholarly articles: Q13442814) (its run 20261012 held it as a record)")
    assert "3331" not in [r.native_id for r in refs if not r.deleted]
    assert src.tombstone_reason(gone[0].error) == "pruned"
    assert src.tombstone_reason("withdrawn: wikidata's run 20261123 no longer holds Q2711 (...)") is None
