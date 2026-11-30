"""app/rage/degraded.py: RAGE's degraded unit (operator, 2026-11-28: "keep
the record, mark it as degraded, mark the parts as missing and carry on";
2026-11-30: "Move it into RAGE now")."""
from app.rage import degraded


def test_marked_read_due_only_on_an_origin_change_and_cleared(tmp_path):
    unit = tmp_path / "u" / "object.json"
    unit.parent.mkdir()
    unit.write_text("{}")
    assert degraded.get(unit) is None and not degraded.due(None, "x")
    e = degraded.mark(unit, why="404", lacks=[{"part": "b.jpg", "status": 404}, {"part": "a.jpg"}],
                      origin_modified="r1")
    assert degraded.get(unit) == e and e["degraded"] is True
    assert [d["part"] for d in e["lacks"]] == ["a.jpg", "b.jpg"]
    assert degraded.lacking(e) == {"a.jpg", "b.jpg"}
    assert degraded.gaps(e) == [{"part": "a.jpg", "why": "absent"}, {"part": "b.jpg", "why": "absent"}]
    assert not degraded.due(e, "r1") and not degraded.due(e, None)
    assert degraded.due(e, "r2")
    assert degraded.path_of(unit).parent == unit.parent, "beside the unit: its signature moves"
    degraded.clear(unit)
    assert degraded.get(unit) is None and degraded.gaps(None) == []


def test_the_gaps_are_the_records_own_form(tmp_path):
    from app.pack import records
    unit = tmp_path / "x"
    e = degraded.mark(unit, why="w", lacks=[{"part": "é.png"}, {"part": "z.png"}])
    assert records.origin_gaps(degraded.gaps(e)) == degraded.gaps(e)
