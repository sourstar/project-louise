"""The Library's grow tick for ORIGIN-ONLY pictures (4c; 07 §7.8 `kinds`):
plain words, no size, saved through the file's one writer, and offered only
where the Codex marks the figures origin-only (RULE 2)."""
from __future__ import annotations

from types import SimpleNamespace

from app import collection_file, web as web_mod
from app.hold import codex as cx
from tests.hold.test_codex_document_instruction import _v11
from tests.hold.test_origin_only import _v15
from tests.test_web_collections import client  # noqa: F401  (the fixture)


def _louvre(kinds=("records", "vectors")):
    return SimpleNamespace(name="louvre", plugin="louvre", kinds=kinds, codex=cx.from_dict(_v15()))


def test_the_tick_says_in_plain_words_where_the_pictures_come_from_and_no_size():
    v = web_mod._figures_view(_louvre())
    assert v["label"] == "Pictures, fetched from the Louvre for this node only" and v["on"] is False
    assert "never shared" in v["line"] and "known as they arrive" in v["line"]
    assert web_mod._figures_view(_louvre(kinds=("records", "vectors", "figures")))["on"] is True
    carried = SimpleNamespace(name="met", plugin="met", kinds=("records",), codex=cx.from_dict(_v11()))
    assert web_mod._figures_view(carried) is None, "carried figures travel as members"


def test_ticking_writes_kinds_through_the_files_one_writer(client, monkeypatch):  # noqa: F811
    col = _louvre()
    monkeypatch.setattr(web_mod, "_collection_or_404", lambda name: col)
    written = []
    monkeypatch.setattr(collection_file, "set_values", lambda name, values: written.append((name, values)))
    r = client.post("/admin/library/louvre/grow/figures", json={"on": True})
    assert r.status_code == 200, r.text
    assert written[-1] == ("louvre", {"kinds": "records,vectors,figures"})
    col.kinds = ("records", "vectors", "figures")
    assert client.post("/admin/library/louvre/grow/figures", json={"on": False}).status_code == 200
    assert written[-1] == ("louvre", {"kinds": "records,vectors"})
    monkeypatch.setattr(web_mod, "_collection_or_404",
                        lambda name: SimpleNamespace(name="met", plugin="met", kinds=("records",),
                                                     codex=cx.from_dict(_v11())))
    assert client.post("/admin/library/met/grow/figures", json={"on": True}).status_code == 409
