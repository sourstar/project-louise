"""THE ROADS AND THE WAY (app/refs/roads.py, app/ask/route.py; docs/notes/client-interfaces.md §9)."""
from __future__ import annotations

import subprocess
import sys

import pytest

from app.ask import places, route
from app.refs import roads
from tests.test_places import munich
from tests.test_public_api import client  # noqa: F401 — the fixture

TOWN, FAR = (48.1373, 11.5755), (48.5, 11.0)


@pytest.fixture
def origin(mock_server, monkeypatch):
    monkeypatch.setattr(roads, "ORIGIN", mock_server.base_url)
    monkeypatch.setattr(roads, "LISTING", "listing")
    monkeypatch.setattr(roads, "SPARE", 0)
    monkeypatch.setattr(roads, "FEWEST", 2)
    for d in ("segments4", "profiles2"):
        (mock_server.root / d).mkdir()
    (mock_server.root / "profiles2/lookups.dat").write_text("---lookupversion:11\n")

    def offer(files: dict[str, bytes], day: str = "26-Dec-2026", said: dict[str, int] | None = None) -> None:
        for n, b in files.items():
            (mock_server.root / "segments4" / n).write_bytes(b)
        (mock_server.root / "listing").write_text(
            '<a href="../">../</a>\n<a href="diff/">diff/</a>      26-Dec-2026 03:15       -\n' + "".join(
                f'<a href="{n}">{n}</a>          {day} 01:03          {(said or {}).get(n, len(b))}\n' for n, b in files.items()))
    offer.server = mock_server
    return offer


WORLD = {"E5_N45.rd5": b"a" * 900, "W5_S10.rd5": b"b" * 500, "E10_N45.rd5": b"c" * 700}


def _quiet(_s: str) -> None:
    pass


def test_nothing_is_fetched_or_used_before_the_licence_is_acknowledged(origin, tmp_path):
    origin(WORLD)
    base = roads.base_of(tmp_path)
    with pytest.raises(roads.NotHeld, match="louise node roads ack"):
        roads.get(base)
    assert sorted(p.name for p in base.iterdir()) == ["TERMS.txt"]
    roads.acknowledge(base)
    got = roads.get(base, say=_quiet)
    assert (got["files"], got["bytes"], got["as_of"]) == (3, 2100, "2026-12-26")
    folder, _ = roads.held(base)
    assert {p.name: p.read_bytes() for p in (folder / "segments").iterdir()} == WORLD and (folder / "lookups.dat").is_file()
    (base / "ack.json").unlink()
    with pytest.raises(roads.NotHeld, match="not acknowledged"):
        roads.held(base)
    assert "louise" not in route.between(tmp_path, TOWN, FAR)["why"], "no folder and no command for a reader"


def test_a_stopped_download_goes_on_and_the_roads_before_answer_until_the_new_are_whole(origin, tmp_path, monkeypatch):
    base = roads.base_of(tmp_path)
    roads.acknowledge(base)
    origin(WORLD, "19-Dec-2026")
    roads.get(base, say=_quiet)
    new = {**WORLD, "E5_N45.rd5": b"n" * 950}
    origin(new)
    real, asked = roads.HttpsTransport.fetch_one, []

    def cut(self, endpoint, remote, dest, at):
        asked.append(str(remote))
        if sum("rd5" in a for a in asked) == 2 and cut.once:
            cut.once = False
            raise KeyboardInterrupt
        return real(self, endpoint, remote, dest, at)
    cut.once = True
    monkeypatch.setattr(roads.HttpsTransport, "fetch_one", cut)
    with pytest.raises(KeyboardInterrupt):
        roads.get(base, say=_quiet)
    assert roads.held(base)[0].name == "20261219"
    asked.clear()
    assert roads.get(base, say=_quiet)["build"] == "20261226"
    assert sum("rd5" in a for a in asked) == 2, "the one already here is not fetched again"
    assert [p.name for p in base.iterdir() if p.is_dir()] == ["20261226"]
    asked.clear()
    roads.get(base, say=_quiet)
    assert not any("rd5" in a for a in asked), "the same week's: nothing to fetch"


def test_files_made_anew_while_they_are_fetched_are_fetched_again_and_a_short_listing_is_refused(origin, tmp_path, monkeypatch):
    base = roads.base_of(tmp_path)
    roads.acknowledge(base)
    origin(WORLD, said={"E5_N45.rd5": 899})                          # the listing is of before, the file of after
    real, listed = roads._listing, []

    def listing(b, t):
        if listed:
            origin(WORLD)
        listed.append(1)
        return real(b, t)
    monkeypatch.setattr(roads, "_listing", listing)
    assert roads.get(base, say=_quiet)["bytes"] == 2100 and len(listed) == 3
    monkeypatch.setattr(roads, "_listing", real)
    monkeypatch.setattr(roads, "FEWEST", 1000)
    with pytest.raises(roads.NotHeld, match="nothing is fetched"):
        roads.get(base, say=_quiet)
    assert roads.held(base)[1]["files"] == 3
    monkeypatch.setattr(roads, "FEWEST", 2)
    monkeypatch.setattr(roads, "SPARE", 10 ** 18)
    origin({**WORLD, "E5_N45.rd5": b"x"}, "27-Dec-2026")
    with pytest.raises(roads.NotHeld, match="a link to a larger disk"):
        roads.get(base, say=_quiet)


# ---- the way: BRouter's own answers, written by a program that stands for it

SAYS = """#!/bin/sh
for last; do :; done
echo "$last" >> "$ASKED"
IFS=_; set -- $last
case "$last" in
  *_-40.000000_*) echo "datafile E30_S40.rd5 not found";;
  *_60.*) exec sleep 60;;
  *_61.*) echo "java.lang.OutOfMemoryError: Java heap space";;
  *_62.*) echo "what is this";;
  *_11.000000_48.500000_*) echo "target island detected for section 0";;
  *) cat <<X
<!-- \$transport-mode\$car\$ -->
<!-- \$turn-instruction-start\$
     \$turn\$     C;     1; 11.300000; 48.300000;   151; 6(-75)6\$
     \$turn\$  RNDB2;     1; 11.300000; 48.300000;   151; 6(-75)6\$
     \$turn\$    KL;     1; 11.300000; 48.300000;   151; 6(-75)6\$
     \$turn\$    TL;     2; 13.000000; 47.800000;   151; 6(-75)6\$
<!-- track-length = 149216 filtered ascend = 727 plain-ascend = -85 cost=167898 energy=24.9kwh time=1h 38m 16s -->
   <trkpt lon="$1" lat="$2"><ele>511.0</ele></trkpt>
   <trkpt lon="11.30" lat="48.30"><ele>511.0</ele></trkpt>
   <trkpt lon="$3" lat="$4"><ele>511.0</ele></trkpt>
X
esac
"""


@pytest.fixture
def way(origin, tmp_path, monkeypatch):
    base = roads.base_of(tmp_path)
    roads.acknowledge(base)
    origin(WORLD)
    roads.get(base, say=_quiet)
    program = tmp_path / "program"
    program.mkdir()
    (program / route.PROFILE).write_text("# a car\nassign turnInstructionMode          = 1     # its own\n")
    java = program / "java"
    java.write_text(SAYS)
    java.chmod(0o755)
    monkeypatch.setattr(route, "PROGRAM", program)
    monkeypatch.setattr(route, "JAVA", str(java))
    monkeypatch.setenv("ASKED", str(tmp_path / "asked"))
    return tmp_path


def test_the_way_is_a_line_its_length_and_its_time(way):
    got = route.between(way, TOWN, (47.8095, 13.055))
    assert (got["length_m"], got["seconds"], got["as_of"], got["credit"]) == (149216, 5896, "2026-12-26", "© OpenStreetMap")
    assert got["line"] == [[48.1373, 11.5755], [48.3, 11.3], [47.8095, 13.055]]
    assert (way / "asked").read_text() == "11.575500_48.137300_13.055000_47.809500_car-fast_0\n"


def test_an_end_no_car_reaches_is_taken_from_the_nearest_road_around_it(way):
    got = route.between(way, TOWN, FAR)
    assert 90 < places.distance_m(*got["line"][-1], *FAR) < 110
    assert len((way / "asked").read_text().splitlines()) == 2


@pytest.mark.parametrize("lat, why", [(-40.0, route.NO_WAY), (60.5, route.TOO_FAR), (61.5, route.TOO_FAR), (62.5, "no answer")])
def test_no_way_is_said_in_words_and_never_waited_for_without_end(way, monkeypatch, lat, why):
    monkeypatch.setattr(route, "BOUND_S", 2.0)
    got = route.between(way, TOWN, (lat, 30.0))
    assert got["line"] == [] and why in got["why"]


def test_two_at_once_and_a_third_is_told_so_and_a_node_without_the_program_too(way, monkeypatch):
    monkeypatch.setattr(route, "TURN_S", 0.01)
    with route._turns, route._turns:
        assert route.between(way, TOWN, FAR)["why"] == route.BUSY
    monkeypatch.setattr(route, "JAVA", "no-such-program")
    assert route.between(way, TOWN, FAR)["why"] == route.NO_PROGRAM


def test_a_straight_line_needs_two_points_and_a_bend_stays():
    line = [(48.0, 11.0 + i / 1000) for i in range(100)]
    assert route.thinned(line) == [0, 99] and route.thinned(line, always=(40,)) == [0, 40, 99], "a turn stays"
    bent = [*line, *((48.0 + i / 1000, 11.099) for i in range(1, 100))]
    assert 99 in route.thinned(bent) and len(route.thinned(bent)) < 8


def test_the_turns_are_told_with_the_street_they_lead_into(way, monkeypatch):
    asked = []
    monkeypatch.setattr(route.streets, "on", lambda root, lat, lon, heading: asked.append((lat, lon, heading)) or "Sonnenstraße")
    got = route.between(way, TOWN, (47.8095, 13.055))
    # straight on is not told, nor what stands at the end
    assert got["turns"] == [{"at": 1, "kind": "roundabout", "exit": 2}, {"at": 1, "kind": "keep_left", "name": "Sonnenstraße"}]
    (lat, lon, heading), = asked
    assert abs(places.distance_m(48.3, 11.3, lat, lon) - route.PAST_M) < 1 and 105 < heading < 120
    monkeypatch.setattr(route, "NAMES_S", -1.0)
    assert "name" not in route.between(way, TOWN, (47.8095, 13.055))["turns"][1], "a name is not waited for"


def test_a_street_is_named_where_it_goes_that_way_and_no_other_is_as_near(monkeypatch, tmp_path):
    from app.ask import streets
    ground = {"main": [[-40, 0, 40, 0]], "streets": [[0, -40, 0, 40], [-40, 3, 40, 3]], "names": {"main": {"A": [0]}, "streets": {"B": [0]}}}
    monkeypatch.setattr(streets, "around", lambda *a: ground)
    assert [streets.on(tmp_path, 48, 11, h) for h in (90, 270, 0, 45)] == ["A", "A", "B", None]
    ground["names"]["streets"]["C"] = [1]
    assert streets.on(tmp_path, 48, 11, 90) is None, "two as near"


def test_the_answer_is_for_a_named_reader_and_neither_end_is_in_a_log(client, isolated_config, monkeypatch, way, tmp_path, caplog):  # noqa: F811
    from app.store import config
    (tmp_path / "m").mkdir()
    munich(monkeypatch, tmp_path / "m")
    monkeypatch.setattr(config, "louise_root", lambda: way)
    at = {"latitude": 48.2, "longitude": 11.6, "lang": "de-DE"}
    got = client.post("/api/ask/route", json={**at, "to": "Frauenkirche"}).json()
    assert got["to"]["name"] == "Frauenkirche" and got["to"]["inside"] == ["Altstadt", "München"] and got["length_m"] == 149216
    assert got["line"][-1] == [48.1386, 11.5731] and got["others"] == []
    assert client.post("/api/ask/route", json={**at, "to_latitude": 47.8, "to_longitude": 13.0}).json()["line"][-1] == [47.8, 13.0]
    none = client.post("/api/ask/route", json={**at, "to": "Atlantis"}).json()
    assert none["line"] == [] and none["to"] is None and "Atlantis" in none["why"]
    for wrong in ({}, {"to": "x", "to_latitude": 1, "to_longitude": 1}, {"to_latitude": 1}, {"to": ""}):
        assert client.post("/api/ask/route", json={**at, **wrong}).status_code == 422
    assert "48.2" not in caplog.text and "Frauenkirche" not in caplog.text


def test_the_command_says_what_is_there_and_what_to_do():
    got = subprocess.run([sys.executable, "-m", "app.surfaces.louise", "node", "roads", "show"], capture_output=True, text=True, timeout=60)
    assert got.returncode == 2 and "louise node roads get" in got.stderr


def test_the_image_has_the_program_the_way_is_found_with():
    from pathlib import Path
    said = (Path(__file__).parents[2] / "Dockerfile").read_text(encoding="utf-8")
    stage = said.split(" AS brouter\n")[1].split("\nFROM ")[0]
    for needed in (f"/build/brouter/{route.JAR}", f"/build/brouter/{route.PROFILE}", "--output /build/brouter/java", "sha256sum -c"):
        assert needed in stage
    assert said.count(f"COPY --from=brouter /build/brouter {route.PROGRAM}\n") == 2, "the node's image and the tests'"
    assert route.JAVA == f"{route.PROGRAM}/java/bin/java"
