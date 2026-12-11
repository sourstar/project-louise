"""RAGE's mark naming WITHHELD parts (app/rage/degraded.py; Architecture,
2026-12-11, the louvre rework's Q4): a part the collection's admitted rule
does not let a node hold is said in the record ("not-admitted") and makes no
unit degraded — nothing asks it again, nothing counts it as held back."""
from __future__ import annotations

from app.rage import ask_again, degraded


def _unit(tmp_path, name="a"):
    p = tmp_path / name / "object.json"
    p.parent.mkdir(parents=True)
    p.write_text("{}")
    return p


def test_a_withheld_only_mark_is_not_degraded_and_says_not_admitted(tmp_path):
    u = _unit(tmp_path)
    degraded.mark(u, why="w", lacks=[], withheld=[{"part": "b.jpg", "url": "https://x/b.jpg", "why": "credit"}])
    assert degraded.get(u) is None and not degraded.is_degraded(u)
    m = degraded.read(u)
    assert m["degraded"] is False and m["withheld"] == [{"part": "b.jpg", "url": "https://x/b.jpg", "why": "credit"}]
    assert degraded.gaps(m) == [{"part": "b.jpg", "why": "not-admitted"}]
    assert ask_again.degraded_among(tmp_path, ["a/object.json"]) == set(), "never asked again for it"


def test_lacks_and_withheld_in_one_mark_sorted_by_part_bytes(tmp_path):
    u = _unit(tmp_path)
    degraded.mark(u, why="w", lacks=[{"part": "c.jpg", "status": 404}], origin_modified="7",
                  withheld=[{"part": "a.jpg", "url": None, "why": "over"}])
    assert degraded.is_degraded(u) and degraded.lacking(degraded.get(u)) == {"c.jpg"}
    assert degraded.gaps(degraded.read(u)) == [{"part": "a.jpg", "why": "not-admitted"},
                                               {"part": "c.jpg", "why": "absent"}]
    assert ask_again.degraded_among(tmp_path, ["a/object.json"]) == {"a/object.json"}


def test_a_mark_with_neither_is_degraded_as_before(tmp_path):
    """EUR-Lex marks a unit not whole with no part named: degraded, unchanged."""
    u = _unit(tmp_path)
    degraded.mark(u, why="unreadable", lacks=[])
    assert degraded.get(u)["degraded"] is True and "withheld" not in degraded.get(u)
