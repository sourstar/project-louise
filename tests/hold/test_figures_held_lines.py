"""HELD LINES WITH FIGURES TAKEN FROM THE COLLECTION'S OWN SHARD (RULE 1;
RAGE's held unit, app/rage/unit_parts.py; operator, 2026-12-24: "This
problem has already been solved in the past without reloading").

The Met's live update asked the records build for its own held lines twice
on 2026-12-24 and was refused ("records with figures are not reused from
held parts"): no snapshot since 2026-11.01. A plugin that judges a held
unit's parts (`held_unit`) now has its own lines taken, their plates named
for each part's container, which is carried from the SHARD; a unit it says
moved is parsed. The plugin here is Gutenberg's, given a `held_unit` that
parses to name its plates (the plumbing is the build's, the rule RAGE's)."""
from __future__ import annotations

import pytest

from app.hold import collection as col
from app.hold import records as rec
from app.pack import build as pack_build
from app.pack import records as pack_records
from app.rage.unit_parts import HeldUnit
from tests.hold.test_figures_carry import (_build, _containers, _counting, _freeze,  # noqa: F401
                                           corpus, made)


def _lines(root) -> list[dict]:
    shard = root / "plates" / "shard"
    out = []
    for p in sorted(shard.rglob("*.jsonl.zst")):
        out.extend(pack_records.iter_records(p))
    return sorted(out, key=lambda r: r["uid"])


@pytest.fixture
def judging(monkeypatch):
    """Gutenberg's plugin given `held_unit`: `moved` decides, the plates are
    the parse's (each figure's digest and its href)."""
    from app.plugins.gutenberg.source import GutenbergSource
    calls: list[str] = []
    moved: dict[str, str] = {}

    def held_unit(self, path, line):
        calls.append(line["uid"])
        if line["uid"] in moved:
            return HeldUnit(moved[line["uid"]])
        from app.plugins.base import DocRef
        doc = self.parse(self.fetch(DocRef(source_id=self.source_id, native_id=str(line["native_id"]),
                                           locator=str(path), mtime=0, size=0)))
        return HeldUnit(None, {f.sha256: f.href for f in doc.figures if f.carried})
    for cls in {type(c) for c in (GutenbergSource(),)} | set(GutenbergSource.__subclasses__()):
        monkeypatch.setattr(cls, "held_unit", held_unit, raising=False)
    return calls, moved


def test_its_own_held_lines_are_taken_and_each_container_carried(made, corpus, monkeypatch, judging):
    calls, _ = judging
    root = made
    _build(root, corpus)
    _freeze(root, "2026-09")
    before, containers = _lines(root), _containers(root)
    parsed: list[str] = []
    real = pack_build._record_of
    monkeypatch.setattr(pack_build, "_record_of",
                        lambda c, p, row: (parsed.append(row["uid"]), real(c, p, row))[1])
    writes = _counting(monkeypatch)
    said: list[str] = []
    again = _build(root, corpus, said, records_from="plates")
    assert not again.interrupted and again.records == 2
    assert sorted(calls) == [r["uid"] for r in before], "each held unit judged"
    assert parsed == [], "none parsed"
    assert writes == {"write_frames": 0, "write_figures": 0}, "no container written"
    assert sum("container carried" in m for m in said) == 2, said
    assert _lines(root) == before, "the same record lines, byte for byte"
    assert _containers(root) == containers


def test_a_unit_rage_says_moved_is_parsed_and_the_rest_taken(made, corpus, monkeypatch, judging):
    _, moved = judging
    root = made
    _build(root, corpus)
    _freeze(root, "2026-09")
    before = _lines(root)
    moved[before[0]["uid"]] = "its part plate1.jpg is 1 bytes, 2 when built"
    parsed: list[str] = []
    real = pack_build._record_of
    monkeypatch.setattr(pack_build, "_record_of",
                        lambda c, p, row: (parsed.append(row["uid"]), real(c, p, row))[1])
    again = _build(root, corpus, records_from="plates")
    assert not again.interrupted
    assert parsed == [before[0]["uid"]], "only the moved unit"
    assert _lines(root) == before, "a parse of an unchanged origin writes the same line"


def test_without_the_rule_its_held_lines_with_figures_are_still_refused(made, corpus):
    root = made
    _build(root, corpus)
    _freeze(root, "2026-09")
    with pytest.raises(pack_build.BuildError, match="its plugin judges a held unit's parts"):
        _build(root, corpus, records_from="plates")
