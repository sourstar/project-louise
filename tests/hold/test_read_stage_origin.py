"""THE READ STAGE over ORIGIN-ONLY pictures (docs/notes/origin-only-content.md
§6; Architecture's D2 and D3, 2026-12-11): her source's admitted pictures
are walked, held or not fetched yet; one not fetched waits, and is tried
again only when ITS row lands in the picture ledger (a rowid cursor, by URL);
a picture never admitted is never walked."""
from __future__ import annotations

import hashlib

from app.hold import codex as cx
from app.hold import read_run, read_stage
from app.rage import origin_figures as of
from tests.hold.test_origin_only import _v15
from tests.hold.test_read_stage import NAME, _figs, _gate, _producer, _readings, _turn, stage  # noqa: F401

URL = "https://collections.louvre.fr/media/{}.JPG"


class _Louvre:
    corpus_provider = "Musée du Louvre"

    def origin_figures(self, rec):
        return [of.OriginFigure(seq=i, url=im["url"], credit=im["credit"],
                                admitted="ADAGP" not in im["credit"], role="image")
                for i, im in enumerate(rec["extra"]["image"])]


def _origin(stage, monkeypatch):
    from app import collections as collections_mod
    louvre = cx.from_dict(_v15())
    monkeypatch.setitem(collections_mod.PLUGIN_REGISTRY, louvre.plugin, _Louvre())
    her = stage["codex"]
    monkeypatch.setattr(read_run.col, "read", lambda root, name: her if name == NAME else louvre)
    return louvre


def _records(stage, names):
    stage["src"].parts[1] = [
        {"uid": f"louvre:{n}", "content_hash": "e" * 32, "figures": [],
         "extra": {"image": [{"url": URL.format(n), "credit": "© ADAGP, Paris" if n == "adagp"
                              else "© Musée du Louvre"}]}} for n in names]


def _land(stage, name, data):
    of.record(stage["root"], "met", URL.format(name), data, "image/jpeg")


def test_a_picture_not_fetched_waits_and_only_its_own_landing_tries_it_again(stage, monkeypatch):
    _origin(stage, monkeypatch)
    f = _figs(4)
    _records(stage, ["a", "b", "c", "adagp"])
    _land(stage, "a", f[0])
    _gate(stage)
    p = _producer(stage)
    r = _turn(p)
    assert r.asked == 1 and len(_readings(stage)) == 1, "the held picture is read"
    prog = read_run.progress(stage["root"], NAME)
    assert sorted(e["url"] for e in prog["waiting_list"]) == [URL.format("b"), URL.format("c")], \
        "the ADAGP picture is never walked: it will never be held"
    r = _turn(p)
    assert r.asked == 0 and "waits for 2 pictures not fetched yet from Musée du Louvre" in r.idle

    tried = []
    real = read_stage.ReadProducer.prepare
    monkeypatch.setattr(read_stage.ReadProducer, "prepare",
                        lambda self, unit: tried.append(unit.url) or real(self, unit))
    of.record(stage["root"], "met", "https://collections.louvre.fr/media/other.JPG", f[3], "image/jpeg")
    assert _turn(p).asked == 0 and tried == [], "another picture's landing tries none"
    _land(stage, "b", f[1])
    r = _turn(p)
    assert r.asked == 1 and tried == [URL.format("b")], "exactly its waiting figure"
    reading = sorted(x.name for x in _readings(stage))
    assert len(reading) == 2
    _land(stage, "c", f[2])
    _turn(p)
    assert len(_readings(stage)) == 3
    r = _turn(p)
    assert r.idle == "read met 2026-12 whole"


def test_a_rowid_reused_after_a_removal_tries_every_waiting_picture_once(stage, monkeypatch):
    _origin(stage, monkeypatch)
    f = _figs(2)
    _records(stage, ["a", "b"])
    _gate(stage)
    p = _producer(stage)
    _turn(p)
    _turn(p)
    p._progress()["ledger_rowid"] = 10 ** 6           # the cursor past the ledger's newest row
    _land(stage, "a", f[0])
    r = _turn(p)
    assert r.asked == 1, "the newest rowid below the cursor: every waiting picture tried by its row"
    assert p._progress()["ledger_rowid"] < 10 ** 6, "and the cursor starts again from the ledger"


def test_the_hand_read_run_reads_the_fetched_pictures_verified(stage, monkeypatch):
    _origin(stage, monkeypatch)
    f = _figs(2)
    _records(stage, ["a", "b"])
    _land(stage, "a", f[0])
    got = list(read_run.source_figures(stage["root"], "met", "2026-12"))
    assert [g.figure_sha256 for g in got] == [hashlib.sha256(f[0]).hexdigest()], "not fetched: not the hand run's"
    assert got[0].load() == f[0]


def test_her_card_says_nothing_she_makes_is_shared(stage):
    """D5: the Library card's share box is "not shareable", and says why."""
    import dataclasses
    from types import SimpleNamespace
    from app import web
    her = dataclasses.replace(stage["codex"], privacy="never-share")
    why = web._share_refused(SimpleNamespace(codex=her))
    assert "fetched from the origin" in why and "never shared" in why
    assert web._share_refused(SimpleNamespace(codex=stage["codex"])) is None or \
        "fetched from the origin" not in web._share_refused(SimpleNamespace(codex=stage["codex"]))
