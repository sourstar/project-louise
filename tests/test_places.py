"""WHAT IS AROUND A POSITION (app/ask/places.py, app/hold/place_index.py;
docs/notes/client-interfaces.md §9)."""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.ask import places
from app.engines import collections as collections_mod
from app.hold import collection as col, place_index
from app.pack import records as pack_records
from app.plugins.wikidata.source import index_place
from app.store import config
from tests.test_public_api import client  # noqa: F401 — the fixture

REPO = Path(__file__).resolve().parents[1]


def _st(value: dict, rank: str = "normal", **more) -> dict:
    return {"rank": rank, "mainsnak": {"snaktype": "value", "datavalue": {"value": value}}, **more}


def entity(q: str, lat, lon, links: int = 1, inside: str | None = None, **labels) -> dict:
    claims = {"P625": [_st({"latitude": lat, "longitude": lon, "globe": "http://www.wikidata.org/entity/Q2"})]}
    if inside:
        claims["P131"] = [_st({"id": inside})]
    return {"id": q, "claims": claims, "sitelinks": {f"w{i}": {} for i in range(links)},
            "labels": {k: {"language": k, "value": v} for k, v in labels.items()}}


MUNICH = [entity("Q1726", 48.1372, 11.5755, 0, None, en="Munich", de="München"),
          entity("Q1", 48.5, 11.0, 90, None, en="Munich", de="München"),
          entity("Q2", 48.6, 11.0, 20, "Q1", en="Altstadt"),
          entity("Q3", 48.1373, 11.5755, 40, "Q2", en="Marienplatz"),
          entity("Q4", 48.1386, 11.5731, 60, "Q2", en="Munich Frauenkirche", de="Frauenkirche"),
          entity("Q5", 48.14, 11.58, 5, "Q2") | {"claims": {}}]


def _part(path, entities) -> str:
    pack_records.write_shard(path, [{"uid": f"wikidata:{e['id'][1:]}", "native_id": int(e["id"][1:]), "lang": "mul",
                                     "title": e["id"], "extra": e} for e in entities], frame_records=2)
    return str(path)


def held(monkeypatch, tmp_path, *names: str, entities=MUNICH, root: str = "r1"):
    """Collections of wikidata's plugin held under a root of their own, each with one part."""
    louise = tmp_path / "held"
    monkeypatch.setenv("LOUISE_ROOT", str(louise))
    monkeypatch.setattr(config, "CACHE_DIR", str(tmp_path / "fast"))
    cs = [SimpleNamespace(name=n, plugin="wikidata") for n in names]
    monkeypatch.setattr(collections_mod, "load_all", lambda: [*cs, SimpleNamespace(name="books", plugin="gutenberg")])
    snaps = {}
    for n in names:
        tree = col.shard_dir_of(louise / "collections", n)
        (tree / "records").mkdir(parents=True, exist_ok=True)
        _part(tree / f"records/{root}.jsonl.zst", entities)
        snaps[tree] = SimpleNamespace(snapshot_id="2026-11", shards=(SimpleNamespace(path=f"records/{root}.jsonl.zst", root=root),))
    return louise / "collections", snaps, cs


def munich(monkeypatch, tmp_path, entities=MUNICH) -> None:
    """A node that knows Munich (tests/test_phone.py asks it)."""
    with monkeypatch.context() as m:
        root, snaps, cs = held(m, tmp_path, "wikidata", entities=entities)
        place_index.maintain(root, snaps.get, log=lambda _: None)
        index = place_index.held(next(iter(snaps)))
    monkeypatch.setattr(places, "_collections", lambda: cs)
    monkeypatch.setattr(place_index, "held", lambda tree: index)


# ---- what an entity says of its place ----------------------------------------------------

def test_a_place_is_the_best_ranked_one_on_earth_with_an_article():
    e = entity("Q9", "48.1", "11.5", 3, "Q1", en="A", mul="A", de="A", fr="B")
    assert index_place(e) == ("wikidata:Q9", 48.1, 11.5, 3, {"en": "A", "fr": "B", "mul": "A"}, ["wikidata:Q1"])
    old = _st({"id": "Q7"}, qualifiers={"P582": [{}]})
    e["claims"]["P131"].insert(0, old)
    e["claims"]["P625"].append(_st({"latitude": 1, "longitude": 2}, "preferred"))
    e["claims"]["P625"].append(_st({"latitude": 3, "longitude": 4}, "deprecated"))
    assert index_place(e)[1:3] == (1.0, 2.0) and index_place(e)[5] == ["wikidata:Q1"]
    moon = entity("Q8", 1, 2, 3, en="Crater")
    moon["claims"]["P625"][0]["mainsnak"]["datavalue"]["value"]["globe"] = "http://www.wikidata.org/entity/Q405"
    nowhere = entity("Q8", 1, 2, 3, en="X")
    nowhere["claims"]["P625"][0]["mainsnak"] = {"snaktype": "somevalue"}
    for none in (moon, nowhere, entity("Q8", 1, 2, 0, en="X"), entity("Q8", 1, 2, 3), entity("Q8", 91, 2, 3, en="X"), {}):
        assert index_place(none) is None


# ---- the index --------------------------------------------------------------------------------

def test_sisters_have_one_index_and_a_new_snapshot_s_takes_the_old_one_s_place(monkeypatch, tmp_path):
    root, snaps, _ = held(monkeypatch, tmp_path, "wikidata", "wikidata-nemo")
    built = []
    real = place_index.build
    monkeypatch.setattr(place_index, "build", lambda *a, **kw: built.append(1) or real(*a, **kw))
    a, b = snaps
    place_index.maintain(root, snaps.get, log=lambda m: None)
    place_index.maintain(root, snaps.get, log=lambda m: None)
    assert len(built) == 1 and place_index.held(a) == place_index.held(b) != None  # noqa: E711
    old = place_index.held(a)
    _, new, _ = held(monkeypatch, tmp_path, "wikidata", "wikidata-nemo", root="r2")
    place_index.maintain(root, new.get, stop=iter([False, True, True]).__next__, log=lambda m: None)
    assert place_index.held(a) == old, "the old one answers until the new one is whole"
    place_index.maintain(root, new.get, log=lambda m: None)
    place_index.maintain(root, new.get, log=lambda m: None)
    assert place_index.held(a) == place_index.held(b) != old and not old.exists()


def test_switched_off_none_is_built_and_a_shelved_collection_keeps_its_own(monkeypatch, tmp_path):
    from app.store import platform_config
    assert platform_config.PlatformConfig().build_place_index is False
    root, snaps, cs = held(monkeypatch, tmp_path, "wikidata", "wikidata-old")
    a, b = snaps
    assert place_index.maintain(root, snaps.get, building=False) == [] and place_index.held(a) is None
    place_index.maintain(root, snaps.get, log=lambda m: None)
    kept = place_index.held(b)
    # one is shelved (load_all gives it no more), the other goes on to a new snapshot
    _, new, _ = held(monkeypatch, tmp_path, "wikidata", root="r2")
    for _ in range(2):
        place_index.maintain(root, new.get, log=lambda m: None)
    assert place_index.held(a) != kept and place_index.held(b) == kept and kept.is_file()


def test_a_failed_build_is_said_once_and_a_part_still_coming_waited_for(monkeypatch, tmp_path):
    root, snaps, _ = held(monkeypatch, tmp_path, "wikidata")
    (tree, snap), said, failed = next(iter(snaps.items())), [], {}
    part = tree / snap.shards[0].path
    data = part.read_bytes()
    part.unlink()
    assert place_index.maintain(root, snaps.get, log=said.append, failed=failed) == [] and said == []
    part.write_bytes(b"not a part")
    for _ in range(2):
        place_index.maintain(root, snaps.get, log=said.append, failed=failed)
    assert len(said) == 1 and "could not be built" in said[0] and place_index.held(tree) is None
    part.write_bytes(data)
    got = place_index.maintain(root, snaps.get, log=said.append, isolated=True)
    assert got and place_index.held(tree) is not None, "in a process of its own"


def test_a_stopped_build_reads_no_part_twice(monkeypatch, tmp_path):
    parts = [(f"r{i}", _part(tmp_path / f"{i}.jsonl.zst", [e])) for i, e in enumerate(MUNICH[1:5])]
    read, real = [], place_index.index_part
    monkeypatch.setattr(place_index, "index_part", lambda *a: read.append(a[0]) or real(*a))
    dest = tmp_path / "index"
    got = place_index.build(parts, "wikidata", dest, stop=iter([False, True]).__next__)
    assert "stopped" in got and len(read) == 2 and not (dest / place_index.FILE).exists()
    got = place_index.build(parts, "wikidata", dest)
    assert len(read) == len(set(read)) == 4 and (got["places"], got["parts"], got["read_now"]) == (4, 4, 2)
    assert got["peak_mib"] > 0 and not (dest / "parts").exists()
    # the same bytes as one that was never stopped
    place_index.build(parts, "wikidata", tmp_path / "whole")
    assert (dest / place_index.FILE).read_bytes() == (tmp_path / "whole" / place_index.FILE).read_bytes()


def test_the_index_the_tool_builds_is_the_one_the_worker_finds(monkeypatch, tmp_path, capsys):
    from app.share import seeder
    from tools.measure import place_index_build
    root, snaps, _ = held(monkeypatch, tmp_path, "wikidata")
    monkeypatch.setattr(seeder, "cached_snapshot", snaps.get)
    assert place_index_build.main("wikidata") == 0 and '"places": 4' in capsys.readouterr().out
    monkeypatch.setattr(place_index, "build", lambda *a, **kw: pytest.fail("built again"))
    assert place_index.held(next(iter(snaps))) is not None, "it answers with no worker"
    place_index.maintain(root, snaps.get, log=lambda m: None)
    assert place_index_build.main("nothing") == 1


def test_no_process_of_a_build_goes_past_its_bound():
    """The kernel's own limit, inherited by the pool's children: a MemoryError
    that fails the build, never the container's memory cap."""
    code = ("import subprocess, sys; from app.hold import place_index as p; p.DATA_LIMIT = 300 << 20; p.bounded()\n"
            "child = 'try:\\n bytearray(400 << 20)\\nexcept MemoryError: print(\"refused\")'\n"
            "print(subprocess.run([sys.executable, '-c', child], capture_output=True, text=True).stdout)")
    run = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert run.stdout.strip() == "refused", run.stderr
    assert (place_index.READERS + 1) * place_index.DATA_LIMIT <= 4 << 30


def test_the_worker_s_own_build_has_room_for_what_the_worker_imports(tmp_path):
    """A child of the worker imports the worker, 1.3 GB as the kernel counts
    it: more than the whole bound, which is for the build's own (the node,
    2026-12-26). As the worker starts it: its module the main one, several
    parts, so the pool's children too."""
    parts = [(f"r{i}", _part(tmp_path / f"{i}.jsonl.zst", [e])) for i, e in enumerate(MUNICH[1:5])]
    main = tmp_path / "as_the_worker.py"
    main.write_text("import mmap, app.node.worker\nfrom pathlib import Path\nfrom app.hold import place_index\n"
                    # however little the worker's libraries reserve where this runs
                    "reserved = mmap.mmap(-1, place_index.DATA_LIMIT, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)\n"
                    f"if __name__ == '__main__':\n    print(place_index.build_isolated({parts!r}, 'wikidata', Path({str(tmp_path / 'index')!r})))\n")
    run = subprocess.run([sys.executable, str(main)], capture_output=True, text=True, timeout=120, cwd=REPO,
                         env={**os.environ, "PYTHONPATH": str(REPO)})
    assert "'places': 4" in run.stdout, run.stderr[-2000:]


def test_the_look_is_the_r_tree_s_and_the_key_s(monkeypatch, tmp_path):
    munich(monkeypatch, tmp_path)
    p = place_index.held(tmp_path)
    con = sqlite3.connect(p)
    plan = lambda sql, *a: " / ".join(r[3] for r in con.execute("EXPLAIN QUERY PLAN " + sql, a))  # noqa: E731
    look = plan(places._AROUND, 1, 2, 3, 4)
    assert "VIRTUAL TABLE INDEX" in look and "SCAN p" not in look and "TEMP B-TREE" not in look
    assert "USING INDEX places_key" in plan("SELECT names, inside FROM places WHERE key = ?", "x")


# ---- the answer ----------------------------------------------------------------------------------

def test_what_is_around_is_named_measured_and_sided(monkeypatch, tmp_path):
    munich(monkeypatch, tmp_path)
    got = places.around(tmp_path, 48.1373, 11.5755, heading=0, accuracy=5, lang="de-DE")
    assert [(p["key"], p["name"], p["side"]) for p in got["places"]] == [
        ("wikidata:Q3", "Marienplatz", None), ("wikidata:Q4", "Frauenkirche", "to the left")]
    assert got["places"][1]["distance_m"] == 230 and got["inside"] == ["Altstadt", "München"]
    assert got["said"] == ("I am at Marienplatz, Altstadt, München. Around me, the nearest and best known first: Marienplatz (0 m); "
                           "Frauenkirche (230 m, to the left).")
    assert places.place_of(got["said"]) == "Marienplatz, Altstadt" and places.place_of("I am in love.") is None
    assert places.around(tmp_path, 48.1383, 11.5755)["said"].startswith("I am near Marienplatz, Altstadt, Munich. ")
    assert [p["names"] for p in got["places"]] == [["Marienplatz"], ["Frauenkirche", "Munich Frauenkirche"]]
    assert len(places.around(tmp_path, 48.1373, 11.5755, limit=1)["places"]) == 1
    assert places._names({f"l{i}": f"N{i % 20}" for i in range(39)} | {"x": "N7"})[0] == "N7"
    assert places.around(tmp_path, 48.1373, 11.5755, heading=300)["places"][1]["side"] == "ahead"
    assert places.around(tmp_path, 48.1373, 11.5755, heading=300, accuracy=400)["places"][1]["side"] is None
    assert places.around(tmp_path, 48.1373, 11.5755)["places"][1]["name"] == "Munich Frauenkirche"
    assert "30 km" in places.around(tmp_path, 0, 0)["why"]


@pytest.mark.parametrize("lat, lon, lat2, lon2, d, b", [
    (0, 179.99, 0, -179.99, 2224, 90), (0, -179.99, 0, 179.99, 2224, 270), (89.99, 0, 89.99, 180, 2224, 0), (48, 11, 48.01, 11, 1112, 0)])
def test_the_meridian_and_the_pole_are_places_like_others(lat, lon, lat2, lon2, d, b):
    assert round(places.distance_m(lat, lon, lat2, lon2)) == d and round(places.bearing(lat, lon, lat2, lon2)) == b
    assert any(s <= lat2 <= n and w <= lon2 <= e for s, n, w, e in places._boxes(lat, lon, 3000))


def test_the_route(client, monkeypatch, tmp_path):  # noqa: F811
    at = {"latitude": 48.1373, "longitude": 11.5755, "heading": 0, "accuracy": 5, "lang": "de"}
    h = {"X-Louise-Client": "test"}
    none = client.post("/api/ask/places", json=at, headers=h)
    assert none.status_code == 200 and none.json()["said"] is None and none.json()["why"] == places.NONE
    munich(monkeypatch, tmp_path)
    assert client.post("/api/ask/places", json=at, headers=h).json()["inside"] == ["Altstadt", "München"]
    assert client.post("/api/ask/places", json={**at, "lang": "en-DE-u-fw-mon-mu-celsius"}, headers=h).status_code == 200, "a phone's own"
    assert client.post("/api/ask/places", json={**at, "latitude": 91}, headers=h).status_code == 422


@pytest.mark.parametrize("name, keys", [
    ("Frauenkirche", ["Q4"]), ("frauenkirche", ["Q4"]), ("the Marienplatz", ["Q3"]), ("Munich", ["Q1"]), ("MÜNCHEN", ["Q1"]), ("Munchen", ["Q1"]),
    ("Marienplatz in München", ["Q3"]), ("Marienplatz, Munich", ["Q3"]), ("die Frauenkirche von München", ["Q4"]),
    ("Marienplatz in Altstadt", ["Q3"]), ("Marienplatz in Atlantis", []), ("Atlantis", []), ("  ", []), ("Marien", [])])
def test_a_place_is_found_by_the_name_a_person_says(monkeypatch, tmp_path, name, keys):
    munich(monkeypatch, tmp_path)
    got = places.called(tmp_path, name, 48.2, 11.6, lang="de")
    assert [p["key"].removeprefix("wikidata:") for p in got["places"]] == keys
    assert keys or "known to this node" in got["why"]


def test_of_one_name_the_likely_one_comes_first_and_the_others_are_given(monkeypatch, tmp_path):
    many = [entity(f"Q{i + 1}", 48.0 + i, 11.0, links, None, en="Neustadt") for i, links in enumerate((3, 3, 200, 3, 3, 3, 3))]
    munich(monkeypatch, tmp_path, many)
    got = [p["key"] for p in places.called(tmp_path, "Neustadt", 48.0, 11.0)["places"]]
    assert got[:2] == ["wikidata:Q3", "wikidata:Q1"] and len(got) == 1 + places.OTHERS


def test_an_index_from_before_the_names_finds_none_and_does_not_fail(monkeypatch, tmp_path):
    munich(monkeypatch, tmp_path)
    p = place_index.held(None)
    with sqlite3.connect(p) as con:
        con.execute("DROP TABLE called")
    con.close()
    assert places.called(tmp_path, "Marienplatz", 48.2, 11.6)["places"] == []


def test_the_worker_builds_one_only_where_the_file_says_so(monkeypatch, tmp_path):
    """The keeper thread itself, one round: the switch is read at each."""
    from app.engines import collections
    from app.hold import annotations_stream, cascade_keeper, claim_index
    from app.node import worker_maintain, worker_shared
    from app.store import platform_config
    monkeypatch.setattr(platform_config, "platform_path", lambda: tmp_path / "platform.toml")
    for mod, name in ((annotations_stream, "sweep"), (cascade_keeper, "keep_round"), (claim_index, "maintain")):
        monkeypatch.setattr(mod, name, lambda *a, **kw: None)
    monkeypatch.setattr(collections, "louise_root", lambda: tmp_path)
    monkeypatch.setattr(worker_maintain, "_maintenance_allowed", lambda: True)
    monkeypatch.setattr(worker_shared, "_lower_own_priority", lambda n: None)
    asked = []
    for text in ("", "[node]\nbuild_place_index = true\n"):
        (tmp_path / "platform.toml").write_text(text, encoding="utf-8")
        monkeypatch.setattr(worker_shared, "_stop", stop := threading.Event())
        monkeypatch.setattr(place_index, "maintain", lambda *a, **kw: (asked.append(kw["building"]), stop.set()))
        worker_maintain._claim_index_keeper()
    assert asked == [False, True]
    (tmp_path / "platform.toml").write_text('[node]\nbuild_place_index = "yes"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="true or false"):
        platform_config.load()


def test_the_keys_are_sorted_in_a_small_cache(tmp_path, monkeypatch):
    """The node, 2026-12-26: 4,027 parts read, then a MemoryError. SQLite sorts
    in twice its cache, beside the pages it holds, under DATA_LIMIT."""
    said: list[str] = []
    real = sqlite3.connect

    def connect(*a, **kw):
        con = real(*a, **kw)
        con.set_trace_callback(said.append)
        return con
    monkeypatch.setattr(place_index.sqlite3, "connect", connect)
    place_index.build([("r", _part(tmp_path / "p.jsonl.zst", MUNICH))], "wikidata", tmp_path / "index")
    before = said[:next(i for i, s in enumerate(said) if s.startswith("CREATE INDEX places_key"))]
    assert [s for s in before if "cache_size" in s][-1] == f"PRAGMA cache_size=-{place_index.SORT_KIB}"
    assert (place_index.WRITE_KIB + 2 * place_index.SORT_KIB) * 1024 < place_index.DATA_LIMIT / 2
