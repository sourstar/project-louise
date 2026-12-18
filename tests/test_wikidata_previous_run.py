"""tools/wikidata_previous_run.py: the rows the scan of 12-10 moved to the
next dump unhashed go back to the line their record was parsed from, and the
next scan (with 91b8479d) judges each by content."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import collections as collections_mod, db, discovery
from app.plugins.base import DiscoverState
from app.plugins.wikidata import pack
from app.plugins.wikidata.source import WikidataSource, split_locator
from tests.test_plugins_wikidata_source import a_dump, entity_lines
from tools import wikidata_previous_run as wpr


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    from app import derived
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
