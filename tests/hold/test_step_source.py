"""A step-sister's source after the source is re-created (2026-12-17: the
Met re-created, met-described's card lost her figures row and her read stage
its source — both resolved `step_of.collection_id` alone)."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.hold import carry, collection as col
from app.hold.codex import CodexError

OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64
HER = SimpleNamespace(step_of={"collection_id": OLD})


def _held(monkeypatch, pairs):
    monkeypatch.setattr(col, "_held", lambda root: [(n, SimpleNamespace(collection_id=c)) for n, c in pairs])

    def name_of(root, ref):
        for n, c in pairs:
            if c == ref:
                return n
        raise CodexError(f"{ref} not held")
    monkeypatch.setattr(col, "name_of", name_of)


def _carried(root, name, from_id, rebuilt=False):
    state = root / name / "state"
    state.mkdir(parents=True)
    (state / carry.MARKER).write_text(json.dumps({"done": True, "from": from_id,
                                                  **({"rebuilt": ["records"]} if rebuilt else {})}))


def test_the_source_held_under_its_id(tmp_path, monkeypatch):
    _held(monkeypatch, [("met", OLD), ("met-described", "sha256:" + "c" * 64)])
    assert col.step_source(tmp_path, HER) == "met"


def test_a_re_created_source_is_found_by_its_records_carry(tmp_path, monkeypatch):
    _held(monkeypatch, [("met", NEW)])
    _carried(tmp_path, "met", OLD)
    assert col.step_source(tmp_path, HER) == "met"


def test_the_old_one_wins_while_it_is_still_held(tmp_path, monkeypatch):
    _held(monkeypatch, [("met", OLD), ("met.next", NEW)])
    _carried(tmp_path, "met.next", OLD)
    assert col.step_source(tmp_path, HER) == "met"


@pytest.mark.parametrize("rebuilt", [True, False])
def test_new_records_or_nothing_held_is_no_source(tmp_path, monkeypatch, rebuilt):
    _held(monkeypatch, [("met", NEW)])
    if rebuilt:
        _carried(tmp_path, "met", OLD, rebuilt=True)
    with pytest.raises(CodexError, match="held here under no name"):
        col.step_source(tmp_path, HER)
