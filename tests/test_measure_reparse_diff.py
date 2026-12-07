"""tools/measure/reparse_diff.py: the fields a held line and its re-parse differ in."""
from tools.measure.reparse_diff import diff


def test_it_names_the_fields_that_differ_and_the_first_entry():
    held = {"uid": "e:1", "title": "A", "sections": [["h", "x"], ["h2", "y"]], "extra": {"a": 1, "b": 2}}
    now = {"uid": "e:1", "title": "A", "sections": [["h", "x"], ["h2", "z"]], "extra": {"a": 1, "b": 3},
           "figures": []}
    out = "\n".join(diff(held, now))
    assert "sections: lengths 2 / 2; first difference at [1]" in out
    assert "extra.b" in out and "figures" in out and "title" not in out


def test_identical_lines_differ_in_nothing():
    assert diff({"a": 1}, {"a": 1}) == []
