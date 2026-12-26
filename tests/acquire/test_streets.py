"""THE STREET MAP (app/refs/streets.py, app/ask/streets.py; docs/notes/client-interfaces.md §9)."""
from __future__ import annotations

import gzip
import json
import math
import struct
import subprocess
import sys

import pytest

from app.acquire import transport_https
from app.acquire.spec import TransportError
from app.ask import streets as asked
from app.refs import streets
from tests.test_public_api import client  # noqa: F401 — the fixture

HERE = (48.1373, 11.5755)


def _v(n: int) -> bytes:
    out = b""
    while n > 127:
        out, n = out + bytes([n & 127 | 128]), n >> 7
    return out + bytes([n])


def _msg(*fields: tuple[int, int | bytes]) -> bytes:
    return b"".join(_v(f << 3) + _v(v) if isinstance(v, int) else _v(f << 3 | 2) + _v(len(v)) + v for f, v in fields)


def _shape(kind: int, *lines) -> bytes:
    out, x, y = [], 0, 0
    for line in lines:
        ring = kind == streets.AREA
        for i, (a, b) in enumerate(line):
            if i < 2:
                out.append(1 << 3 | 1 if not i else (len(line) - 1) << 3 | 2)
            out += [(d << 1) ^ (d >> 31) for d in (a - x, b - y)]
            x, y = a, b
        out += [15] if ring else []
    return b"".join(map(_v, out))


def tile(**layers) -> bytes:
    """`layer=[(type, {key: text}, line, line, …)]`, in 4096ths of the tile."""
    out = b""
    for name, features in layers.items():
        keys, values, made = [], [], []
        for kind, said, *lines in features:
            tags = b""
            for k, v in said.items():
                keys.append(k)
                values.append(v)
                tags += _v(len(keys) - 1) + _v(len(values) - 1)
            made.append((2, _msg((2, tags), (3, kind), (4, _shape(kind, *lines)))))
        out += _msg((3, _msg((1, name.encode()), *made, *((3, k.encode()) for k in keys), *((4, _msg((1, v.encode()))) for v in values), (5, 4096), (15, 2))))
    return out


def _directory(entries) -> bytes:
    out, last, end = _v(len(entries)), 0, None
    for n, *_ in entries:
        out, last = out + _v(n - last), n
    out += b"".join(_v(r) for _, r, _, _ in entries) + b"".join(_v(x) for _, _, x, _ in entries)
    for _, _, length, offset in entries:
        out, end = out + _v(0 if offset == end else offset + 1), offset + length
    return gzip.compress(out)


def archive(tiles: dict[tuple[int, int, int], bytes], leaf: int = 2, high: int = 15) -> bytes:
    """A PMTiles 3 archive: the same tile twice is held once, and directories of `leaf` entries under the root."""
    data, where, entries = b"", {}, []
    for n, t in sorted((streets.tile_id(*k), t) for k, t in tiles.items()):
        if t not in where:
            packed = gzip.compress(t)
            where[t] = (len(packed), len(data))
            data += packed
        if entries and entries[-1][0] + entries[-1][1] == n and tuple(entries[-1][2:]) == where[t]:
            entries[-1][1] += 1
        else:
            entries.append([n, 1, *where[t]])
    leaves, root = b"", []
    for i in range(0, len(entries), leaf):
        d = _directory(entries[i:i + leaf])
        root.append([entries[i][0], 0, len(d), len(leaves)])
        leaves += d
    r, meta = _directory(root), gzip.compress(json.dumps({"planetiler:osm:osmosisreplicationtime": "2026-12-26T04:00:00Z"}).encode())
    at = 16_384
    head = b"PMTiles\x03" + struct.pack("<11Q", 127, len(r), at + len(data), len(meta), at + len(data) + len(meta), len(leaves), at, len(data), 0, 0, 0)
    head += bytes([1, 2, 2, 1, 0, high]) + bytes(25)
    return (head + r).ljust(at, b"\0") + data + meta + leaves


def _at(z: int) -> tuple[int, int, int]:
    lat, lon = HERE
    return z, int((lon + 180) / 360 * 2 ** z), int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * 2 ** z)


MAIN, SMALL = {"kind": "major_road", "name": "Ring", "ref": "B 2;B 11"}, {"kind": "minor_road", "kind_detail": "residential", "name": "Weinstraße"}
SQUARE = [(100, 100), (3000, 100), (3000, 3000), (100, 3000)]
TOWN = tile(roads=[(2, MAIN, [(0, 2048), (4096, 2048)]), (2, SMALL, [(2048, 0), (2048, 4096)], [(10, 10), (900, 900)]),
                   (2, {"kind": "minor_road", "kind_detail": "service"}, [(0, 0), (4096, 4096)]), (2, {"kind": "path"}, [(0, 0), (4096, 4096)]),
                   (2, {"kind": "rail"}, [(0, 0), (4096, 4096)])],
            water=[(3, {"kind": "water"}, SQUARE, [(1000, 1000), (1000, 2000), (2000, 2000)]), (2, {"kind": "river"}, [(0, 4000), (4096, 4000)]), (3, {"kind": "fountain"}, SQUARE)],
            buildings=[(3, {"kind": "building"}, SQUARE)])
EMPTY = tile(earth=[(3, {"kind": "earth"}, SQUARE)])


def world() -> dict:
    z, x, y = _at(14)
    around = {(z, x + i, y + j): EMPTY for i in range(-3, 4) for j in range(-3, 4)}
    return {(0, 0, 0): EMPTY, **{_at(k): TOWN for k in (11, 12, 13)}, **around, (z, x, y): TOWN, _at(15): b"\x1a\x00" + bytes(200)}


@pytest.fixture
def origin(mock_server, monkeypatch):
    monkeypatch.setattr(streets, "BUILDS", mock_server.base_url)
    monkeypatch.setattr(streets, "TILES", mock_server.base_url)
    monkeypatch.setattr(streets, "SPARE", 0)

    def offer(*builds: str, version: str = "4.15.2", data: bytes | None = None) -> bytes:
        data = data or archive(world())
        (mock_server.root / "builds.json").write_text(json.dumps([{"key": "20230918.pmtiles", "version": "3.0.0"}] + [{"key": f"{b}.pmtiles", "version": version} for b in builds]))
        for b in builds:
            (mock_server.root / f"{b}.pmtiles").write_bytes(data)
        return data
    offer.server = mock_server
    return offer


def test_a_tile_has_the_number_the_specification_gives_it():
    assert [streets.tile_id(*t) for t in ((0, 0, 0), (1, 0, 0), (1, 0, 1), (1, 1, 1), (1, 1, 0), (2, 0, 0), (12, 3423, 1763))] == [0, 1, 2, 3, 4, 5, 19078479]


def test_nothing_is_fetched_or_shown_before_the_licence_is_acknowledged(origin, tmp_path):
    origin("20261226")
    base = streets.base_of(tmp_path)
    with pytest.raises(streets.NotHeld, match="louise node streets ack"):
        streets.get(base)
    assert sorted(p.name for p in base.iterdir()) == ["TERMS.txt"]
    streets.acknowledge(base)
    streets.get(base, say=lambda s: None)
    assert streets.held(base).tile(*_at(14)) == TOWN
    (base / "ack.json").unlink()
    with pytest.raises(streets.NotHeld, match="not acknowledged"):
        streets.held(base)
    assert asked.around(tmp_path, *HERE, 500)["why"] == "This node holds no street map yet.", "no folder and no command for a reader"


def test_the_levels_a_car_needs_are_the_first_bytes_and_every_tile_of_them_is_read(origin, tmp_path):
    data = origin("20261225", "20261226")
    base = streets.base_of(tmp_path)
    streets.acknowledge(base)
    got = streets.get(base, say=lambda s: None)
    assert (got["build"], got["level"], got["as_of"]) == ("20261226", 14, "2026-12-26T04:00:00Z")
    held = (base / "20261226" / "tiles").read_bytes()
    assert data.startswith(held) and len(held) < streets.header(data[:16_384]).metadata[0], "a part, from the first byte"
    m = streets.held(base)
    for key, t in world().items():
        if key[0] < 15:
            assert m.tile(*key) == t, key
    z, x, y = _at(14)
    assert m.tile(z, x + 9, y) is None and m.tile(10, 1, 1) is None
    with pytest.raises(ValueError, match="level 15"):
        m.tile(15, 0, 0)


def test_a_stopped_download_goes_on_where_it_was_and_the_map_before_answers_meanwhile(origin, tmp_path, monkeypatch):
    base = streets.base_of(tmp_path)
    streets.acknowledge(base)
    origin("20261220")
    streets.get(base, say=lambda s: None)
    data = origin("20261221")
    real, ranges = transport_https._stream_range, []

    def stream(url, headers, f, start, end, **kw):
        ranges.append((start, end))
        if f.name.endswith("tiles.part") and start:
            raise TransportError("cut")
        return real(url, headers, f, start, end, **kw)
    monkeypatch.setattr(transport_https, "_stream_range", stream)
    monkeypatch.setattr(transport_https, "RANGE_STEP", 16_500)
    with pytest.raises(TransportError):
        streets.get(base, say=lambda s: None)
    assert streets.held(base).about["build"] == "20261220"
    origin("20261222")                                      # a newer one: the one begun is still offered, and finished
    (origin.server.root / "builds.json").write_text(json.dumps([{"key": f"{b}.pmtiles", "version": "4.15.2"} for b in ("20261221", "20261222")]))
    monkeypatch.setattr(transport_https, "_stream_range", lambda *a, **kw: ranges.append(a[3:5]) or real(*a, **kw))
    ranges.clear()
    assert streets.get(base, say=lambda s: None)["build"] == "20261221"
    assert ranges[0][0] == 16_500, "nothing read twice"
    assert data.startswith((base / "20261221" / "tiles").read_bytes())
    assert [p.name for p in base.iterdir() if p.is_dir()] == ["20261221"], "the one before is removed"


def test_a_map_it_cannot_read_or_has_no_room_for_is_refused_in_words(origin, tmp_path, monkeypatch):
    base = streets.base_of(tmp_path)
    streets.acknowledge(base)
    origin("20261226", version="5.0.0")
    with pytest.raises(streets.NotHeld, match="version 4"):
        streets.get(base)
    origin("20261226", data=b"PMTiles\x02" + bytes(20_000))
    with pytest.raises(streets.NotHeld, match="not PMTiles version 3"):
        streets.get(base)
    for p in (base / "20261226").iterdir():
        p.unlink()
    origin("20261226")
    monkeypatch.setattr(streets, "SPARE", 10 ** 18)
    with pytest.raises(streets.NotHeld, match="link to a larger disk"):
        streets.get(base)
    assert not list(base.glob("*/tiles*"))


@pytest.fixture
def town(origin, tmp_path):
    origin("20261226")
    streets.acknowledge(streets.base_of(tmp_path))
    streets.get(streets.base_of(tmp_path), say=lambda s: None)
    return tmp_path


def test_the_streets_lie_where_they_are_in_metres(town):
    got = asked.around(town, *HERE, 2000)
    assert (got["credit"], got["as_of"], "why" in got) == ("© OpenStreetMap", "2026-12-26T04:00:00Z", False)
    z, x, y = _at(14)
    wide = asked.EQUATOR_M * math.cos(math.radians(HERE[0])) / 2 ** z
    west, south = [(x + 0 - (HERE[1] + 180) / 360 * 2 ** z) * wide, None]
    top = ((1 - math.asinh(math.tan(math.radians(HERE[0]))) / math.pi) / 2 * 2 ** z - y) * wide
    assert got["main"] == [[round(west), round(top - wide / 2), round(west + wide), round(top - wide / 2)]]
    assert len(got["streets"]) == 2, "no driveway, path or railway"
    assert got["names"] == {"main": {"Ring": [0]}, "streets": {"Weinstraße": [0, 1]}}, "which lines each name is of"
    assert len(got["rivers"]) == 1
    assert [len(a) for a in got["water"]] == [2], "a lake and its island; no fountain"
    assert got["water"][0][0][:2] == got["water"][0][0][-2:], "a ring is closed"
    assert all(isinstance(n, int) for line in got["main"] + got["streets"] for n in line)


@pytest.mark.parametrize("said, called", [
    ({"kind": "highway", "ref": "A 96;E 54", "name": "Tunnel"}, "A 96"), ({"kind": "highway", "name": "Ring"}, "Ring"),
    ({"kind": "major_road", "ref": "B 2"}, "B 2"), ({"kind": "major_road", "ref": "B 2", "name": "Ring"}, "Ring"), ({"kind": "major_road"}, None)])
def test_a_street_is_called_as_its_signs_call_it(said, called):
    assert asked._road(streets.LINE, said) == ("main", called)


def test_far_around_the_small_streets_are_left_out_and_nothing_outside_is_given(town):
    assert asked.around(town, *HERE, 5000)["streets"] == [] != asked.around(town, *HERE, 5000)["main"]
    assert not any(asked.around(town, 10.0, 10.0, 1000)[k] for k in ("main", "streets", "rivers", "water"))
    for lat, lon in ((90, 0), (-90, 180), (0, 180), (89, -180)):
        assert "why" not in asked.around(town, lat, lon, 20_000)


def test_over_the_180th_meridian_the_streets_go_on(origin, tmp_path):
    z = 14
    origin("20261226", data=archive({(z, 0, 8192): TOWN, (z, 2 ** z - 1, 8192): TOWN, (15, 5, 5): b"\x1a\x00"}))
    streets.acknowledge(streets.base_of(tmp_path))
    streets.get(streets.base_of(tmp_path), say=lambda s: None)
    lines = asked.around(tmp_path, -0.005, 179.9999, 2000)["main"]
    assert len(lines) == 2 and min(l[0] for l in lines) < -2000 < 0 < max(l[2] for l in lines) < 2600


def test_the_answer_is_for_a_named_reader_and_the_position_is_in_no_log(client, isolated_config, monkeypatch, town, caplog):  # noqa: F811
    from app.store import config
    monkeypatch.setattr(config, "louise_root", lambda: town)
    body = {"latitude": HERE[0], "longitude": HERE[1], "radius_m": 1000}
    r = client.post("/api/ask/streets", json=body)
    assert r.status_code == 200 and r.json()["main"]
    assert client.post("/api/ask/streets", json={**body, "radius_m": 1e9}).status_code == 422
    assert "48.13" not in caplog.text


def test_the_command_says_what_is_there_and_what_to_do():
    run = lambda *a: subprocess.run([sys.executable, "-m", "app.surfaces.louise", "node", "streets", *a], capture_output=True, text=True, timeout=60)  # noqa: E731
    got = run("show")
    assert got.returncode == 2 and "louise node streets get" in got.stderr
