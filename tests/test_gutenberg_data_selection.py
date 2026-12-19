"""gutenberg-data's book selection (app/ask/gutenberg_data.py): the rule of
docs/notes/wiki-gutenberg-amendments.md ("Which books", 2026-11-08; the
first wave, 2026-11-30), on the record's own subjects, class and language."""
from __future__ import annotations

import pytest

from app.ask import gutenberg_data as gd


def rec(lcsh=(), lcc=(), lang="en"):
    return {"lang": lang, "extra": {"subjects_by_scheme": {"LCSH": list(lcsh), "LCC": list(lcc)}}}


@pytest.mark.parametrize("record, selected", [
    # OUT: fiction, PZ, poetry, drama
    (rec(["Boys -- Fiction"], ["PS"]), False),
    (rec(["Science fiction"]), False),
    (rec(["Sea stories"]), False),
    (rec(["Short stories, American"]), False),
    (rec(["Adventure stories"], ["PZ"]), False),
    (rec(["English poetry"]), False),
    (rec(["American drama"]), False),
    (rec(["Greek poetry -- Translations into English"]), False),
    # IN whatever else
    (rec(["Lincoln, Abraham, 1809-1865 -- Biography"]), True),
    (rec(["Women -- Correspondence"]), True),
    (rec(["World War, 1914-1918 -- Personal narratives, French"]), True),
    (rec([], ["CT"]), True),
    (rec(["Soldiers -- Poetry", "Soldiers -- Diaries"]), True),          # both: IN
    # writing about literature is non-fiction
    (rec(["Poetry -- History and criticism"]), True),
    (rec(["Drama -- Technique"]), True),
    (rec(["English fiction -- Bibliography"]), True),
    # the rest: non-fiction
    (rec(["Botany -- Europe"], ["QK"]), True),
    (rec([]), True),
])
def test_the_rule(record, selected):
    assert gd.select(record).selected is selected, gd.select(record).why


def test_the_first_wave_is_english_and_chinese_and_no_older_stage():
    assert gd.select(rec(["Botany"], lang="zh")).selected
    assert not gd.select(rec(["Botany"], lang="fr")).selected
    v = gd.select(rec(["Chaucer"], lang="enm"))
    assert not v.selected and "Middle English" in v.why


def test_a_record_without_schemes_sorts_its_subjects_by_the_class_shape():
    assert not gd.select({"lang": "en", "subjects": ["Sea stories", "PZ"]}).selected
    assert gd.select({"lang": "en", "subjects": ["Sea -- Biography", "PZ"]}).selected


def test_every_verdict_says_why():
    assert all(gd.select(r).why for r in (rec(), rec(["Fiction"]), rec(lang="de")))


def test_the_count_tool_reads_the_current_snapshot_s_parts(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from app.hold import collection as col
    from app.pack import records as pack_records
    from app.share import seeder as seeding
    from tools.measure import gutenberg_data_selection as tool
    (tmp_path / "p1.jsonl").write_text("x", encoding="utf-8")
    rows = [rec(["Sea -- Biography"]), rec(["Sea stories"]), {**rec(["Botany"]), "lang": "zh"}]
    monkeypatch.setattr(col, "shard_dir_of", lambda root, name: tmp_path)
    monkeypatch.setattr(seeding, "current_snapshot", lambda tree: SimpleNamespace(
        snapshot_id="s1", shards=[SimpleNamespace(path="p1.jsonl"), SimpleNamespace(path="gone.jsonl")]))
    monkeypatch.setattr(pack_records, "iter_fields", lambda path, fields: iter(rows))
    got = tool.count(tmp_path, "gutenberg")
    assert got["records"] == 3 and got["selected"] == 2
    assert got["selected_by_language"] == {"en": 1, "zh": 1}
    assert {(r["selected"], r["why"]) for r in got["by_reason"]} >= {(False, "subject")}


def test_the_tools_default_root_is_the_cli_s(tmp_path, monkeypatch):
    """München, 2026-12-01: the tools defaulted to /data/louise, and the node's
    collections are under <LOUISE_ROOT>/collections (/data/collections)."""
    from tools.measure import gutenberg_data_selection as tool
    seen = []
    monkeypatch.setenv("LOUISE_ROOT", str(tmp_path))
    monkeypatch.setattr(tool, "count", lambda root, name: seen.append(root) or {})
    tool.main(["gutenberg"])
    assert seen == [tmp_path / "collections"]
