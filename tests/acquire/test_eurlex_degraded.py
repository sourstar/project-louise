"""DEGRADED UNITS (the operator's rule, 2026-11-28: "keep the record, mark
it as degraded, mark the parts as missing and carry on. Upon future pollings
of the source those degraded records are checked if their records show an
update"). A unit still not whole after its one ask keeps its record, is
marked degraded with why, leaves the asked-first list, and is asked again
only when the origin shows a change. RAGE's mark since 2026-11-30
(app/rage/degraded.py: "Move the fucking eurlex code now as well")."""
from __future__ import annotations

import json
import os
from types import SimpleNamespace

from app.acquire import cellar, eurlex_dump
from app.acquire.spec import RemoteFile
from app.plugins.eurlex import rdf
from app.rage import degraded
from tests.acquire.test_eurlex_acquisition_review import _reform_corpus
from tests.acquire.test_eurlex_dump import FORMEX, serial  # noqa: F401

URL = "https://cellar.test"


def _ledger(corpus, entry):
    rec = json.loads((corpus / eurlex_dump.INCOMPLETE).read_text())
    rec["it"][FORMEX[0]] = entry
    (corpus / eurlex_dump.INCOMPLETE).write_text(json.dumps(rec))


def _one_ask(corpus, monkeypatch, state):
    monkeypatch.setattr(cellar, "fetch_unit_from_tree",
                        lambda *a, **k: cellar.Fetched(files={rdf.TREE_FILE: 1}, moved=1, tree_from="cellar"))
    monkeypatch.setattr(cellar.TreeUnits, "_bulk_of", lambda self, *a: (None, None))
    monkeypatch.setattr(eurlex_dump, "judge_unit", lambda *a: state)
    rel = cellar.rel_path("it", FORMEX[0])
    f = RemoteFile(rel_path=rel, mtime=None, remote=cellar.encode(FORMEX[0], "it"))
    cellar.TreeUnits().fetch(SimpleNamespace(url=URL), f, corpus / rel)


def test_each_why_is_marked_degraded_after_one_ask_and_leaves_the_list(tmp_path, serial, monkeypatch):  # noqa: F811
    for why in ("unreadable", "lacks 31972R1473.ita.fmx4.zip", "not its name: in each other's place: a, b"):
        corpus, unit = _reform_corpus(tmp_path / why[:6])
        _ledger(corpus, {"held": [0, 0, 0], "in_force": "true", "lacks": [], "reform": True, "tried": None})
        _one_ask(corpus, monkeypatch, {"whole": False, "why": why, "lacks": [], "origin_modified": "2026-11-20"})
        d = degraded.get(corpus / cellar.rel_path("it", FORMEX[0]))
        assert d["degraded"] and d["why"] == why and d["origin_modified"] == "2026-11-20" and d["at"]
        assert eurlex_dump.degraded(corpus) == [], "the dump's record writes no mark any more"
        assert eurlex_dump.incomplete_due(corpus, {"it"}) == [], "left the asked-first list"


def test_a_whole_unit_after_its_ask_is_not_degraded(tmp_path, serial, monkeypatch):  # noqa: F811
    corpus, unit = _reform_corpus(tmp_path)
    _one_ask(corpus, monkeypatch, {"whole": True, "why": None, "lacks": [], "origin_modified": "x"})
    assert degraded.get(corpus / cellar.rel_path("it", FORMEX[0])) is None


def test_a_degraded_unit_is_asked_again_only_on_a_newer_date(tmp_path, serial, monkeypatch):  # noqa: F811
    corpus, unit = _reform_corpus(tmp_path)
    _one_ask(corpus, monkeypatch, {"whole": False, "why": "lacks x", "lacks": ["x"], "origin_modified": "y"})
    units = cellar.TreeUnits()
    monkeypatch.setattr(cellar.TreeUnits, "_reform", lambda self, *a: True)      # it still lacks its package
    asked = []
    monkeypatch.setattr(cellar, "fetch_unit_from_tree",
                        lambda *a, **k: asked.append(1) or cellar.Fetched(files={}, moved=1, tree_from="cellar"))
    rel = cellar.rel_path("it", FORMEX[0])
    from app.plugins.eurlex import from_tree
    from app.plugins.eurlex.source import LANGUAGES
    held = cellar._epoch(from_tree.notice(rdf.loads((corpus / rel).read_bytes()), LANGUAGES["it"],
                                          FORMEX[0]).modified)
    units.fetch(SimpleNamespace(url=URL), RemoteFile(rel_path=rel, mtime=held, remote=cellar.encode(FORMEX[0], "it")),
                corpus / rel)
    assert asked == [], "no change at the origin: not asked on a plain pass"
    units.fetch(SimpleNamespace(url=URL),
                RemoteFile(rel_path=rel, mtime=held + 1, remote=cellar.encode(FORMEX[0], "it")), corpus / rel)
    assert asked == [1], "the origin shows a change: asked again"
    assert degraded.get(corpus / rel)["why"] == "lacks x", "still not whole: still degraded"
    monkeypatch.setattr(eurlex_dump, "judge_unit", lambda *a: {"whole": True})
    units.fetch(SimpleNamespace(url=URL),
                RemoteFile(rel_path=rel, mtime=held + 2, remote=cellar.encode(FORMEX[0], "it")), corpus / rel)
    assert degraded.get(corpus / rel) is None, "given whole: the mark is cleared"


def test_a_mark_the_dump_record_holds_is_carried_into_rage_once(tmp_path, serial, monkeypatch):  # noqa: F811
    corpus, unit = _reform_corpus(tmp_path)
    _ledger(corpus, {"held": [0, 0, 0], "in_force": "true", "lacks": [], "tried": None,
                     "degraded": {"degraded": True, "why": "lacks y", "lacks": ["y"],
                                  "origin_modified": "2026-11-20", "at": "2026-11-29T00:00:00Z"}})
    dest = corpus / cellar.rel_path("it", FORMEX[0])
    cellar._degraded_into_rage(corpus)
    d = degraded.get(dest)
    assert d["why"] == "lacks y" and degraded.lacking(d) == {"y"} and d["origin_modified"] == "2026-11-20"
    degraded.clear(dest)
    degraded.mark(dest, why="newer", lacks=[])
    cellar._degraded_into_rage(corpus)
    assert degraded.get(dest)["why"] == "newer", "a unit RAGE already marks is left"


def test_a_history_slice_mark_is_carried_into_rage_too(tmp_path, serial, monkeypatch):  # noqa: F811
    corpus, unit = _reform_corpus(tmp_path)
    _ledger(corpus, {"held": [0, 0, 0], "in_force": "true", "lacks": [], "tried": None,
                     "degraded": {"degraded": True, "why": "lacks h", "lacks": ["h"],
                                  "origin_modified": "2026-11-20", "at": "2026-11-29T00:00:00Z"}})
    current = corpus / cellar.rel_path("it", FORMEX[0])
    hist = corpus / cellar.rel_path("it", FORMEX[0], history=True)
    hist.parent.mkdir(parents=True, exist_ok=True)
    os.replace(current, hist)                       # held in the history slice only
    cellar._degraded_into_rage(corpus)
    assert degraded.get(hist)["why"] == "lacks h" and degraded.get(current) is None


def test_the_mark_is_hidden_so_it_is_never_taken_for_a_part(tmp_path):
    from app.plugins.eurlex.source import unit_files
    tree = tmp_path / "tree.json"
    tree.write_text("{}")
    degraded.mark(tree, why="w", lacks=[])
    assert [e.name for e in unit_files(tmp_path)] == ["tree.json"]


def test_the_parse_says_files_hold_another_act_s_bytes():
    from app.plugins.eurlex import source as src
    assert "files-not-their-names" in src.ISSUES
    assert src._not_their_names({"x.txt": b"plain"}, FORMEX[0]) == [], "no Formex wrapper: nothing to judge"


def test_a_degraded_unit_is_asked_when_one_asks_the_origin_again(tmp_path, serial, monkeypatch):  # noqa: F811
    """ASK THE ORIGIN AGAIN (operator, 2026-12-10; app/rage/ask_again.py): the
    pass that asks again what was held back names the unit, and Cellar does not
    answer it from disk though the origin shows no change."""
    from app.rage import ask_again
    corpus, unit = _reform_corpus(tmp_path)
    _one_ask(corpus, monkeypatch, {"whole": False, "why": "lacks x", "lacks": ["x"], "origin_modified": "y"})
    monkeypatch.setattr(cellar.TreeUnits, "_reform", lambda self, *a: True)
    asked = []
    monkeypatch.setattr(cellar, "fetch_unit_from_tree",
                        lambda *a, **k: asked.append(1) or cellar.Fetched(files={}, moved=1, tree_from="cellar"))
    monkeypatch.setattr(eurlex_dump, "judge_unit", lambda *a: {"whole": True})
    rel = cellar.rel_path("it", FORMEX[0])
    from app.plugins.eurlex import from_tree
    from app.plugins.eurlex.source import LANGUAGES
    held = cellar._epoch(from_tree.notice(rdf.loads((corpus / rel).read_bytes()), LANGUAGES["it"],
                                          FORMEX[0]).modified)
    f = RemoteFile(rel_path=rel, mtime=held, remote=cellar.encode(FORMEX[0], "it"))
    cellar.TreeUnits().fetch(SimpleNamespace(url=URL), f, corpus / rel)
    assert asked == [], "a plain pass: not asked"
    ask_again.begin(corpus, [rel])
    try:
        cellar.TreeUnits().fetch(SimpleNamespace(url=URL), f, corpus / rel)
    finally:
        ask_again.end(corpus)
    assert asked == [1], "asked again: fetched though the origin shows no change"
    assert degraded.get(corpus / rel) is None, "given whole: the mark is cleared"


def test_cellar_carries_its_older_marks_and_builds_the_degraded_unit_s_dump_first(tmp_path, serial, monkeypatch):  # noqa: F811
    """Review of 44a0ec9c, B2: a pass that asks the origin again looks the
    degraded units up after Cellar carried its older record into RAGE's marks
    (`carry_degraded`), and hands them to `prepare`, whose newer Data Dump is
    built for their language before Cellar is asked (bulk first)."""
    from app.acquire import datadump
    corpus, unit = _reform_corpus(tmp_path)
    rel = cellar.rel_path("it", FORMEX[0])
    monkeypatch.setattr(eurlex_dump, "degraded",
                        lambda c: [{"lang": "it", "celex": FORMEX[0], "why": "lacks x", "lacks": ["x"]}])
    collection = SimpleNamespace(corpus_dir=corpus, name="eurlex")
    assert degraded.get(corpus / rel) is None
    cellar.TreeUnits().carry_degraded(collection)
    assert degraded.get(corpus / rel) is not None, "the older record's unit carries RAGE's mark"

    built: list[list[str]] = []
    monkeypatch.setattr(datadump, "dumps", lambda: SimpleNamespace(base=tmp_path / "dumps"))
    monkeypatch.setattr(eurlex_dump, "build_newer", lambda base, c, langs, **k: built.append(list(langs)) or {})
    monkeypatch.setattr(cellar.TreeUnits, "_prepare_bulk_held", lambda self, *a, **k: None)
    f = RemoteFile(rel_path=rel, mtime=None, remote=cellar.encode(FORMEX[0], "it"))
    cellar.TreeUnits().prepare([f], [f], collection, SimpleNamespace(url=URL))
    assert built == [["it"]], "the degraded unit's language: its newer dump built before Cellar is asked"
