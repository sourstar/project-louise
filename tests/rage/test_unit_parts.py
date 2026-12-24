"""RAGE'S HELD UNIT, UNCHANGED (app/rage/unit_parts.py; operator, 2026-12-24:
"If the image size is not changed, the image is not changed. Ence if the
json does not change, then the image does not change"). A held line of the
Met or the Louvre is taken where the unit's JSON hashes to its
`origin_hash`, each image it names is held at the recorded size and its
degraded mark says the same: no image is read. The Met's update asked for
this twice on 2026-12-24 and the records build refused it."""
from __future__ import annotations

import builtins
import json
import os
import shutil
from pathlib import Path

import pytest

from app.plugins.base import DiscoverState
from app.plugins.louvre import SOURCE as LOUVRE
from app.plugins.met import SOURCE as MET
from app.rage import degraded, unit_parts

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _held(source, root: Path, native_id: str) -> tuple[Path, dict]:
    """The unit's own file and the line a parse builds from it (the keys the
    rule reads: `origin_hash`, `figures` as 09 §9.5 writes them, `origin_gaps`)."""
    refs = {r.native_id: r for r in source.discover(DiscoverState(corpus_root=root))}
    ref = refs[native_id]
    doc = source.parse(source.fetch(ref))
    line = {"origin_hash": doc.raw_hash, "figures": [f.as_record() for f in doc.figures],
            "origin_gaps": list(doc.origin_gaps or [])}
    return Path(ref.locator), line


@pytest.fixture
def met(tmp_path):
    root = tmp_path / "met"
    shutil.copytree(FIXTURES / "met" / "corpus", root)
    unit, line = _held(MET, root, "436535")
    assert len(line["figures"]) >= 2, "a unit with several images"
    return unit, line


def _no_image_read(monkeypatch, unit: Path) -> list[str]:
    """Every file of the unit opened, its JSON aside, is recorded."""
    opened: list[str] = []
    real_open = builtins.open

    def spy(file, *a, **k):
        p = Path(os.fspath(file)) if isinstance(file, (str, os.PathLike)) else None
        if p is not None and p.parent == unit.parent and p != unit and not p.name.startswith("."):
            opened.append(p.name)
        return real_open(file, *a, **k)
    monkeypatch.setattr(builtins, "open", spy)
    return opened


def test_an_unchanged_unit_is_taken_with_its_plates_and_no_image_is_read(met, monkeypatch):
    unit, line = met
    opened = _no_image_read(monkeypatch, unit)
    got = MET.held_unit(unit, line)
    assert got.moved is None, got.moved
    assert opened == [], "no image opened"
    assert sorted(got.plates) == sorted({f["hash"] for f in line["figures"]}), "each plate once"
    for h, href in got.plates.items():
        assert (unit.parent / href).is_file()


def test_an_image_of_the_same_size_is_the_same_image(met):
    """The operator's amendment of the content-identity rule (2026-12-07) for
    a unit's parts: with the JSON unchanged, a part is judged by its size."""
    unit, line = met
    seq0 = line["figures"][0]["seq"]
    name = dict(enumerate(n for _u, n in __import__("app.acquire.met", fromlist=["x"]).image_names(
        json.loads(unit.read_bytes()))))[seq0]
    p = unit.parent / name
    data = p.read_bytes()
    p.write_bytes(bytes(b ^ 0xFF for b in data))
    assert MET.held_unit(unit, line).moved is None


def test_a_changed_json_moves_the_unit(met):
    unit, line = met
    unit.write_bytes(unit.read_bytes() + b" ")
    assert "object.json changed" in MET.held_unit(unit, line).moved


def test_an_image_of_another_size_moves_the_unit(met):
    unit, line = met
    from app.acquire import met as acquire_met
    names = [n for _u, n in acquire_met.image_names(json.loads(unit.read_bytes()))]
    p = unit.parent / names[line["figures"][-1]["seq"]]
    p.write_bytes(p.read_bytes() + b"x")
    assert f"its part {p.name} is" in MET.held_unit(unit, line).moved


def test_an_image_gone_moves_the_unit(met):
    unit, line = met
    from app.acquire import met as acquire_met
    names = [n for _u, n in acquire_met.image_names(json.loads(unit.read_bytes()))]
    p = unit.parent / names[line["figures"][0]["seq"]]
    p.unlink()
    assert f"its part {p.name} is not held" == MET.held_unit(unit, line).moved


def test_a_degraded_mark_that_changed_moves_the_unit_and_an_unchanged_one_does_not(met):
    """degraded.py's rule asks a degraded unit again only when the origin
    shows a change, and `clear`s it when given whole: a mark written or
    cleared since the line was built moves the unit, so only that unit is
    parsed again."""
    unit, line = met
    degraded.mark(unit, why="an image 404", lacks=[{"part": "nothing-held.jpg", "status": 404}])
    assert MET.held_unit(unit, line).moved == "its degraded mark changed since it was built"
    built = {**line, "origin_gaps": degraded.gaps(degraded.read(unit))}
    assert MET.held_unit(unit, built).moved is None, "the mark the line was built with"
    degraded.clear(unit)
    assert MET.held_unit(unit, built).moved == "its degraded mark changed since it was built"


def test_a_figure_never_carried_is_not_judged(met):
    unit, line = met
    gone = line["figures"][0]
    line = {**line, "figures": [{**gone, "carried": False}] + line["figures"][1:]}
    from app.acquire import met as acquire_met
    names = [n for _u, n in acquire_met.image_names(json.loads(unit.read_bytes()))]
    (unit.parent / names[gone["seq"]]).unlink()
    got = MET.held_unit(unit, line)
    assert got.moved is None and gone["hash"] not in got.plates


def test_the_louvre_judges_its_units_by_the_same_rule(tmp_path):
    from app.plugins.base import DocRef
    from tests.test_louvre_plugin import _unit
    from app.acquire import louvre as al
    judged = 0
    for f in sorted((FIXTURES / "louvre").glob("cl*.json")):
        unit = _unit(tmp_path, f.stem)
        ref = DocRef(source_id="louvre", native_id=al.native_id_of(f.stem), locator=str(unit), mtime=0,
                     size=unit.stat().st_size)
        doc = LOUVRE.parse(LOUVRE.fetch(ref))
        line = {"origin_hash": doc.raw_hash, "figures": [x.as_record() for x in doc.figures],
                "origin_gaps": list(doc.origin_gaps or [])}
        got = LOUVRE.held_unit(unit, line)
        assert got.moved is None, (f.stem, got.moved)
        assert sorted(got.plates) == sorted({x["hash"] for x in line["figures"]}), "each plate once"
        if line["figures"]:
            unit.write_bytes(unit.read_bytes() + b" ")
            assert "changed" in LOUVRE.held_unit(unit, line).moved
            judged += 1
    assert judged, "a fixture unit holds a picture"
