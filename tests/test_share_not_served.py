"""The Library card says why a shared collection is not served (the
operator, 2026-12-17: the Library card and the Network card disagreed)."""
from __future__ import annotations

from types import SimpleNamespace

from app.hold import copy_state
from app.surfaces import web
from app.node import collection_card
from app.share import seeder


def _c(share=True):
    return SimpleNamespace(name="met", share=share, codex=SimpleNamespace(privacy="public"))


def _patch(monkeypatch, *, state="in-use", reasons=(), refusal=None, snapshot=object()):
    monkeypatch.setattr(collection_card, "_share_refused", lambda c: None)
    monkeypatch.setattr(copy_state, "of", lambda c: SimpleNamespace(in_use=state == "in-use", state=state,
                                                                  reasons=tuple(reasons)))
    monkeypatch.setattr(seeder, "refusal", lambda c: refusal)
    # the cached reader: this line is asked for every card of the Library
    # (tests/test_ask_one_search.py holds web.py to it)
    monkeypatch.setattr(seeder, "cached_snapshot", lambda d: snapshot)


def test_served_or_not_shared_says_nothing(monkeypatch):
    _patch(monkeypatch)
    assert collection_card._share_not_served(_c()) is None
    _patch(monkeypatch, state="quarantine", reasons=("its run failed",))
    assert collection_card._share_not_served(_c(share=False)) is None


def test_each_reason_it_is_not_served(monkeypatch):
    _patch(monkeypatch, state="quarantine", reasons=("its run failed",))
    assert collection_card._share_not_served(_c()) == "not served: this copy is in quarantine (its run failed)"
    _patch(monkeypatch, refusal="its terms are not acknowledged on this peer (04 §4.4)")
    assert collection_card._share_not_served(_c()) == "not served: its terms are not acknowledged on this peer (04 §4.4)"
    _patch(monkeypatch, snapshot=None)
    assert collection_card._share_not_served(_c()) == "not served yet: it holds no snapshot to serve"
