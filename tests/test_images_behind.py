"""THE IMAGES LEFT BEHIND on the card (docs/notes/images-follow-text.md F3;
operator, 2026-12-24: "I want that a scanning finds all the images left
behind"): the documents the corpus holds that no snapshot lists yet, from
the cached snapshot and the cached counts, never a part read."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.hold import update_state
from app.node import collection_card as card
from app.share import seeder


@pytest.fixture
def louvre(monkeypatch, tmp_path):
    from app.engines import collections as collections_mod
    monkeypatch.setattr(collections_mod, "louise_root", lambda: tmp_path)
    (tmp_path / "collections" / "louvre" / "state").mkdir(parents=True)
    monkeypatch.setattr(seeder, "cached_snapshot",
                        lambda d: SimpleNamespace(snapshot_id="2026-11", records=15_244))
    monkeypatch.setattr(card, "_document_counts_dated",
                        lambda c: ({"in_scope": 500_693}, 30.0, frozenset()))
    from app.hold import update as update_mod
    monkeypatch.setattr(update_mod, "not_updated", lambda codex: None)
    monkeypatch.setattr(update_mod, "live", lambda codex: True)
    return SimpleNamespace(name="louvre", codex=SimpleNamespace(), root=tmp_path / "collections")


def test_the_documents_no_snapshot_lists_are_said_with_when_their_images_come(louvre):
    got = card._images_behind(louvre)
    assert got["behind"] == 485_449 and got["snapshot"] == "2026-11" and got["corpus_docs"] == 500_693
    assert got["behind_line"].startswith("485,449 documents are not in a snapshot yet")
    assert "the next night's snapshot" in got["behind_line"]


def test_a_count_the_last_build_saw_is_not_behind(louvre):
    update_state.write(louvre.root, "louvre", {"chain": "live", "step": "done", "steps": {
        "snapshot": {"counts": {"corpus_docs": 500_693}}}})
    assert card._images_behind(louvre)["behind"] == 0


def test_no_snapshot_or_no_count_says_nothing(louvre, monkeypatch):
    monkeypatch.setattr(seeder, "cached_snapshot", lambda d: None)
    assert card._images_behind(louvre) == {}
