"""The sisters' migration, one step (app/hold/sisters_migrate.py): a dry run
states the bytes freed; `apply` runs only on the operator's yes to that very
number (CLAUDE.md RULE 1), taking each collection's write lock first."""
import pytest

from app.hold import chunk_text, part_store, sisters_migrate


@pytest.fixture
def fake(monkeypatch):
    calls = []

    def b1(root, names, *, dry_run=True, log=print, **kw):
        calls.append(("b1", tuple(names), dry_run))
        return {"freed": 100, "apart": [], "dry_run": dry_run}

    def survey(root):
        return {"writers": {"alpha": "k"}, "own": ["solo"],
                "readers": {"beta": {"freed_bytes": 40, "peak_extra_bytes": 7}}}

    def b2(root, name, *, dry_run=True, log=print, **kw):
        calls.append(("b2", name, dry_run))
        return {"collection": name}
    monkeypatch.setattr(part_store, "migrate", b1)
    monkeypatch.setattr(chunk_text, "survey", survey)
    monkeypatch.setattr(chunk_text, "migrate", b2)
    monkeypatch.setattr(sisters_migrate, "_held_names", lambda root: ["alpha", "beta", "solo"])
    return calls


def test_the_dry_run_states_the_bytes_and_writes_nothing(tmp_path, fake):
    p = sisters_migrate.plan(tmp_path)
    assert (p["b1_freed_bytes"], p["b2_freed_bytes"], p["freed_bytes"], p["peak_extra_bytes"]) == (100, 40, 140, 7)
    assert all(not c[-1] or c[0] == "b1" and c[-1] is True for c in fake)
    assert not any(c[-1] is False for c in fake)


def test_apply_refuses_another_number_and_changes_nothing(tmp_path, fake):
    locked = []
    with pytest.raises(sisters_migrate.Refused):
        sisters_migrate.apply(tmp_path, confirm_bytes=139, lock=locked.append)
    assert not locked and not any(c[-1] is False for c in fake)


def test_apply_with_the_yes_locks_every_collection_then_migrates(tmp_path, fake):
    locked = []
    out = sisters_migrate.apply(tmp_path, confirm_bytes=140, lock=locked.append, log=lambda m: None)
    assert locked == ["alpha", "beta", "solo"]
    assert ("b1", ("alpha", "beta", "solo"), False) in fake and ("b2", "beta", False) in fake
    assert set(out["b2"]) == {"beta"}
