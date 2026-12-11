"""Origin-only pictures are kept in the SHELVED and BOXED states (operator,
2026-12-11: "keep the images in the shelved and boxed states";
docs/notes/origin-only-content.md §3): shelving moves them with the folder,
boxing (`shelf.prune`) removes derived indexes only, and coming back finds
every picture and its ledger byte for byte, `figures_of` still "held"."""
from __future__ import annotations

import hashlib
from types import SimpleNamespace

from app import shelf
from app.hold import codex as cx
from app.rage import origin_figures as of
from tests.hold.test_origin_only import _v15
from tests.rage.test_origin_figures import JPEG, RECORD, Plugin
from tests.test_shelf import _indexed, shelvable  # noqa: F401
from tests.test_vector_place import node, rooted  # noqa: F401


def _tree(d):
    return {str(p.relative_to(d)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(d.rglob("*")) if p.is_file()}


def test_shelve_box_and_back_keep_every_picture_and_its_ledger(shelvable, monkeypatch):
    n = shelvable
    root = n.root
    of.record(root, "c", RECORD["extra"]["image"][0]["url"], JPEG, "image/jpeg", lastmod="2025-08-25", now=1)
    store = of.store_dir(root, "c")
    before = _tree(store)
    assert "ledger.sqlite" in before and len(before) >= 2
    col = SimpleNamespace(name="c", codex=cx.from_dict(_v15()))

    def kept():
        assert _tree(store) == before, "the pictures and the ledger, byte for byte"
        assert of.verify(root, "c") == (1, [])
        assert [f.state for f in of.figures_of(col, RECORD, root=root, plugin=Plugin())] == \
            ["held", "not-admitted", "not-fetched"]

    # no origin request in any of it
    from app.acquire.transport_https import HttpsTransport
    monkeypatch.setattr(HttpsTransport, "fetch_one",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("an origin request")))
    _indexed(n)                                 # a text index, marks and a Lance index to prune
    out = shelf.prune(root, "c")                # boxed: derived indexes only (07 §7.8)
    assert out["text"]["freed"] > 0 and sum(len(t["dropped"]) for t in out["lance"]) == 1
    kept()
    shelf.move(root, "c", shelf.ARCHIVE)        # ... and shelved
    assert shelf.where(root, "c") == shelf.ARCHIVE
    kept()
    shelf.move(root, "c", shelf.DATA)
    assert shelf.where(root, "c") == shelf.DATA
    kept()
