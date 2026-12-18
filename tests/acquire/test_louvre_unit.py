"""The Louvre's unit on the Met's template (app/acquire/louvre.py, the shared
loop app/acquire/unit_images.py; Architecture, 2026-12-11, A1 and Q1–Q4):
the admitted pictures landed before the JSON, a picture not admitted never
asked, one over the medium size dropped, both withheld in RAGE's mark (not
degraded), a 404 the unit's degraded "absent", a notice asked again with the
same bytes keeping its pictures, a changed one revised in place."""
from __future__ import annotations

import io
import json
from pathlib import Path

import httpx
import pytest

from app.acquire import louvre as al
from app.acquire.spec import Endpoint, RemoteFile, Transport, TransportError
from app.rage import degraded

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "louvre"
EP = Endpoint(transport=Transport.HTTPS, url=al.SITE)
ARK = "cl010062370"


def _jpeg(side: int = 8, colour: int = 0) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (side, side), (colour, 0, 0)).save(buf, "JPEG")
    return buf.getvalue()


class _Origin:
    """The Louvre as the unit meets it: the notice, each picture, a status."""

    def __init__(self, notice: bytes, pictures: dict[str, bytes | int] | None = None):
        self.notice, self.pictures, self.asked = notice, dict(pictures or {}), []

    def fetch_one(self, endpoint, remote, dest, resume_from):
        self.asked.append(remote.remote)
        a = self.notice if remote.remote.endswith(".json") else self.pictures.get(remote.remote, _jpeg())
        if isinstance(a, int):
            req = httpx.Request("GET", f"{endpoint.url}/{remote.remote}")
            raise TransportError(str(a)) from httpx.HTTPStatusError(
                "gone", request=req, response=httpx.Response(a, request=req))
        Path(dest).write_bytes(a)
        return len(a)


def _path(url: str) -> str:
    return url.removeprefix(al.SITE + "/")


def _obj() -> dict:
    return json.loads((FIX / f"{ARK}.json").read_bytes())


def _fetch(origin, tmp_path, mtime=100):
    rel = al.unit_path(ARK)
    al.LouvreUnits(origin).fetch(EP, RemoteFile(rel_path=rel, mtime=mtime), tmp_path / rel)
    return tmp_path / rel


def test_every_picture_of_the_louvres_host_is_held_whatever_its_credit(tmp_path):
    """For local use, every picture (operator, 2026-12-17): the credit and the
    work's copyright withhold nothing; the figures stay origin-only."""
    obj = _obj()
    obj["image"][1]["copyright"] = "© 2020 Musée du Louvre / © Adagp, Paris"
    obj["image"][0]["copyright"] = "© GrandPalaisRmn (Musée d’Orsay) / X"
    origin = _Origin(json.dumps(obj).encode())
    mark = _fetch(origin, tmp_path)
    pics = al.picture_names(obj)
    assert all(p.admitted for p in pics)
    assert all((mark.parent / p.name).exists() for p in pics)
    assert degraded.read(mark) is None or not degraded.read(mark).get("withheld")


def test_a_picture_the_old_rule_withheld_is_asked_again(tmp_path):
    obj = _obj()
    notice = json.dumps(obj).encode()
    mark = _fetch(_Origin(notice), tmp_path)
    first = al.picture_names(obj)[0]
    (mark.parent / first.name).unlink()
    degraded.mark(mark, why="1 image(s) its JSON names withheld by the collection's admitted rule", lacks=[],
                  withheld=[{"part": first.name, "url": first.url, "why": al.RULE_WITHHELD[0]}])
    again = _Origin(notice)
    al.LouvreUnits(again)._unit(EP, ARK, mark, corpus=tmp_path, lastmod=100)
    assert _path(first.url) in again.asked, "withheld by the credit before: asked again"
    assert (mark.parent / first.name).exists()
    assert degraded.get(mark) is None and not (degraded.read(mark) or {}).get("withheld")


def test_a_picture_over_the_medium_size_is_dropped_and_withheld(tmp_path):
    obj = _obj()
    big = _path(al.picture_names(obj)[0].url)
    origin = _Origin(json.dumps(obj).encode(), {big: _jpeg(side=al.MAX_SIDE + 1)})
    mark = _fetch(origin, tmp_path)
    first = al.picture_names(obj)[0]
    assert not (mark.parent / first.name).exists(), "its bytes are not kept"
    (w,) = degraded.read(mark)["withheld"]
    assert w["part"] == first.name and "medium size" in w["why"] and set(w) == {"part", "url", "why"}
    # a stopped pass resumed: the withheld picture is not asked again
    origin.asked.clear()
    al.LouvreUnits(origin)._unit(EP, ARK, mark, corpus=tmp_path, lastmod=100)
    assert big not in origin.asked


def test_a_picture_the_louvre_does_not_serve_is_the_units_degraded_absent(tmp_path):
    obj = _obj()
    gone = al.picture_names(obj)[2]
    mark = _fetch(_Origin(json.dumps(obj).encode(), {_path(gone.url): 404}), tmp_path, mtime=4321)
    m = degraded.get(mark)
    assert m is not None and m["origin_modified"] == "4321", "judged against the notice's ask_by"
    assert degraded.gaps(m) == [{"part": gone.name, "why": "absent"}]
    assert mark.is_file(), "the unit kept"


def test_a_notice_asked_again_with_the_same_bytes_keeps_its_pictures(tmp_path):
    notice = (FIX / f"{ARK}.json").read_bytes()
    mark = _fetch(_Origin(notice), tmp_path)
    first = al.picture_names(_obj())[0]
    held = (mark.parent / first.name).read_bytes()
    (mark.parent / al.picture_names(_obj())[3].name).unlink()          # one lost since
    again = _Origin(notice, {_path(first.url): _jpeg(colour=200)})
    al.LouvreUnits(again)._unit(EP, ARK, mark, corpus=tmp_path, lastmod=200)
    assert [r for r in again.asked if not r.endswith(".json")] == [_path(al.picture_names(_obj())[3].url)], \
        "only the picture not held"
    assert (mark.parent / first.name).read_bytes() == held


def test_a_changed_notice_is_revised_in_place(tmp_path):
    obj = _obj()
    mark = _fetch(_Origin(json.dumps(obj).encode()), tmp_path)
    first = al.picture_names(obj)[0]
    obj["image"] = obj["image"][:1]
    obj["image"][0]["copyright"] = "© GrandPalaisRmn (Musée d’Orsay) / X"     # held all the same, for local use
    al.LouvreUnits(_Origin(json.dumps(obj).encode()))._unit(EP, ARK, mark, corpus=tmp_path, lastmod=300)
    kept = {f.name for f in mark.parent.iterdir()}
    assert {first.name, "2-" + first.name} <= kept, "the pictures still named are held"
    assert not {p.name for p in al.picture_names(_obj())[2:]} & kept, "those no longer named are removed"


def test_a_notice_answered_with_another_ark_lands_nothing(tmp_path):
    origin = _Origin((FIX / "cl010000780.json").read_bytes())
    with pytest.raises(TransportError, match="another object"):
        _fetch(origin, tmp_path)
    assert origin.asked == [al.remote_of(ARK)], "no picture asked"


def test_a_transient_bad_page_never_withholds_an_admitted_picture(tmp_path):
    """Architecture's review of #1329, B1 (its probe, adopted)."""
    obj = _obj()
    first = [p for p in al.picture_names(obj) if p.admitted][0]
    _fetch(_Origin(json.dumps(obj).encode(), {_path(first.url): b"<html>busy</html>"}), tmp_path)
    origin2 = _Origin(json.dumps(obj).encode(), {_path(first.url): _jpeg()})
    mark = _fetch(origin2, tmp_path, mtime=200)
    assert _path(first.url) in origin2.asked and (mark.parent / first.name).is_file()
    assert degraded.read(mark) is None, "given whole: the mark cleared"


def test_a_still_bad_answer_is_an_unreadable_lack_never_withheld(tmp_path):
    obj = _obj()
    first = [p for p in al.picture_names(obj) if p.admitted][0]
    mark = _fetch(_Origin(json.dumps(obj).encode(), {_path(first.url): b"<html>busy</html>"}), tmp_path)
    m = degraded.read(mark)
    assert degraded.is_degraded(mark) and degraded.lacking(m) == {first.name}
    assert first.name not in degraded.withheld(m), "withheld is the written rule's word alone"
    assert degraded.gaps(m) == [{"part": first.name, "why": "unreadable"}]
    assert not (mark.parent / first.name).exists()


def test_the_parse_reads_the_mark_alone_not_the_rule(tmp_path):
    """Architecture's nit on #1329: a picture held under an earlier rule is a
    figure until a re-fetch withholds it — the rule is the acquisition's."""
    from app.plugins.base import DocRef
    from app.plugins.louvre import source as ls
    obj = _obj()
    mark = _fetch(_Origin(json.dumps(obj).encode()), tmp_path)
    obj["image"][0]["copyright"] = "© GrandPalaisRmn (Musée d’Orsay) / X"   # the rule tightened, not re-fetched
    mark.write_bytes(json.dumps(obj).encode())
    src = ls.LouvreSource()
    doc = src.parse(src.fetch(DocRef(source_id="louvre", native_id=al.native_id_of(ARK), locator=str(mark), mtime=0, size=1)))
    assert [f.seq for f in doc.figures][:2] == [0, 1] and doc.origin_gaps == []
