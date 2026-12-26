"""WHAT IS AROUND A POSITION (docs/notes/client-interfaces.md §9; operator,
2026-12-26: "use the GPS position in questions"): the places of the held
collections whose records say where they are (app/hold/place_index.py), near
first and well known first, each with its distance and — where the reader's
heading is known — on which side it is. And the same in one sentence,
`said`, which a client puts before the question as an earlier turn: the
step that already makes a follow-up stand alone (app/ask/condense.py) then
turns "what happened here?" into a question that can be searched.

Nothing is asked of anyone else (no geocoder), and the position is neither
kept nor logged here.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

EARTH_M = 6_371_008.8
#: looked at in turn, until one holds enough: a town square, then a countryside
RADII_M = (500.0, 2_000.0, 8_000.0, 30_000.0)
LIMIT = 8
#: a place's names given beside the one shown: what a source may call it
NAMES = 12
#: a radius is enough once it holds this many
ENOUGH = 8
#: how far off a side can still be said: past this the phone's error decides it
SIDE_ACCURACY_M = 100.0
#: what is this near is where the reader stands: it has no side
HERE_M = 15.0
SIDES = ("ahead", "to the right", "behind", "to the left")
NONE = "No collection on this node says where its records are, or its places are still being indexed."


def distance_m(lat: float, lon: float, lat2: float, lon2: float) -> float:
    """The great circle (haversine)."""
    a, b = math.radians(lat), math.radians(lat2)
    h = math.sin((b - a) / 2) ** 2 + math.cos(a) * math.cos(b) * math.sin(math.radians(lon2 - lon) / 2) ** 2
    return 2 * EARTH_M * math.asin(min(1.0, math.sqrt(h)))


def bearing(lat: float, lon: float, lat2: float, lon2: float) -> float:
    a, b, d = math.radians(lat), math.radians(lat2), math.radians(lon2 - lon)
    return math.degrees(math.atan2(math.sin(d) * math.cos(b),
                                   math.cos(a) * math.sin(b) - math.sin(a) * math.cos(b) * math.cos(d))) % 360


def _boxes(lat: float, lon: float, radius_m: float) -> list[tuple[float, float, float, float]]:
    """The box around the circle, in two where it crosses the 180th meridian."""
    dlat = math.degrees(radius_m / EARTH_M)
    south, north = max(-90.0, lat - dlat), min(90.0, lat + dlat)
    cos = math.cos(math.radians(max(abs(south), abs(north))))
    dlon = 180.0 if cos < 1e-6 else min(180.0, dlat / cos)
    west, east = lon - dlon, lon + dlon
    if dlon >= 180.0:
        return [(south, north, -180.0, 180.0)]
    if west < -180.0:
        return [(south, north, west + 360.0, 180.0), (south, north, -180.0, east)]
    if east > 180.0:
        return [(south, north, west, 180.0), (south, north, -180.0, east - 360.0)]
    return [(south, north, west, east)]


_AROUND = ("SELECT p.key, p.lat, p.lon, p.links, p.names, p.inside FROM around a JOIN places p ON p.id = a.id "
           "WHERE a.lat1 >= ? AND a.lat0 <= ? AND a.lon1 >= ? AND a.lon0 <= ?")


def name_in(names: dict[str, str], lang: str | None) -> str:
    """The name in the reader's language, else the international one, else
    English, else the first there is."""
    for k in (lang, (lang or "").split("-")[0], "en", "mul"):
        if k and names.get(k):
            return names[k]
    return next(iter(names.values()))


def _names(names: dict[str, str]) -> list[str]:
    """The names a source may use, those of most languages first."""
    many: dict[str, int] = {}
    for n in names.values():
        many[n] = many.get(n, 0) + 1
    return sorted(many, key=lambda n: (-many[n], n))[:NAMES]


def _inside(con: sqlite3.Connection, keys: list[str], lang: str | None, depth: int = 4) -> list[str]:
    """What a place lies in, outward: each step the first of what the record states."""
    out: list[str] = []
    seen: set[str] = set()
    while keys and len(seen) < depth and keys[0] not in seen:
        seen.add(keys[0])
        row = con.execute("SELECT names, inside FROM places WHERE key = ?", (keys[0],)).fetchone()
        if row is None:
            break
        name = name_in(json.loads(row[0]), lang)
        if name not in out:
            out.append(name)
        keys = json.loads(row[1])
    return out


def _of(path: Path, lat: float, lon: float, enough: int) -> list[tuple[float, tuple]]:
    with closing(sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)) as con:
        found: list[tuple[float, tuple]] = []
        for radius in RADII_M:
            rows = [r for box in _boxes(lat, lon, radius) for r in con.execute(_AROUND, box)]
            found = [(d, r) for r in rows if (d := distance_m(lat, lon, r[1], r[2])) <= radius]
            if len(found) >= enough:
                break
        return found


def _rounded(m: float) -> int:
    """No finer than a phone knows: 10 m, then 100 m past a kilometre."""
    return int(round(m, -1)) if m < 1000 else int(round(m, -2))


def _collections() -> list:
    """Those this reader may be given (07 §7.8): never a hidden, a deposit or a withheld one."""
    from app.ask import query_service
    return query_service.resolve_collections(None)


def _indexes(root: Path) -> dict[Path, str]:
    """Each index of places held, and a collection it is of: sisters hold the same records, one is asked."""
    from app.hold import collection as col, place_index
    out: dict[Path, str] = {}
    for c in _collections():
        if place_index.of(c.plugin):
            p = place_index.held(col.shard_dir_of(root, c.name))
            if p is not None:
                out.setdefault(p, c.name)
    return out


def around(root: Path, lat: float, lon: float, *, heading: float | None = None, accuracy: float | None = None,
           lang: str | None = None, limit: int = LIMIT) -> dict[str, Any]:
    """From the collections held under `root`: `{places, inside, said}`; `why` in words where there is nothing to give."""
    indexes = _indexes(root)
    if not indexes:
        return {"places": [], "inside": [], "said": None, "why": NONE}
    found = [(d, r, p) for p in indexes for d, r in _of(p, lat, lon, max(ENOUGH, limit))]
    if not found:
        return {"places": [], "inside": [], "said": None,
                "why": f"No place is known within {RADII_M[-1] / 1000:.0f} km."}
    # near first and well known first: a cathedral at 200 m comes before a
    # fountain at 60 m. An order of places, not of a search's results
    found.sort(key=lambda f: (-math.log2(2 + f[1][3]) / (100.0 + f[0]), f[1][0]))
    sided = heading is not None and (accuracy is None or accuracy <= SIDE_ACCURACY_M)
    places = []
    for d, (key, plat, plon, _links, names, _in), p in found[:limit]:
        toward = bearing(lat, lon, plat, plon)
        called = json.loads(names)
        places.append({"key": key, "collection": indexes[p], "name": name_in(called, lang), "names": _names(called),
                       "latitude": plat, "longitude": plon, "distance_m": _rounded(d), "bearing": round(toward),
                       "side": SIDES[int(((toward - heading) % 360 + 45) // 90) % 4] if sided and d > HERE_M else None})
    d, nearest, p = min(found, key=lambda f: (f[0], f[1][0]))
    with closing(sqlite3.connect(f"file:{p}?mode=ro&immutable=1", uri=True)) as con:
        inside = _inside(con, json.loads(nearest[5]), lang)
    return {"places": places, "inside": inside, "said": said(places[:LIMIT], inside, name_in(json.loads(nearest[4]), lang), d)}


_SAID = re.compile(r"I am (?:at|near|in) (.+?)\. Around me, the nearest and best known first: ", re.S)


def place_of(turn: str) -> str | None:
    """Where `said` puts the reader, in short ("Hallstatt, Gmunden"); None where `turn` is not its words."""
    m = _SAID.match(turn)
    return ", ".join(m[1].split(", ")[:2]) if m else None


#: this near, the reader is at a place rather than near it
AT_M = 50.0


def said(places: list[dict[str, Any]], inside: list[str], nearest: str, distance: float) -> str:
    """`nearest` is named first, as where the reader is: "here" is it, and not
    the province it lies in (operator's phone, 2026-12-26: "I am in" a province,
    540 m from a village)."""
    def far(p: dict[str, Any]) -> str:
        m = p["distance_m"]
        return ", ".join(x for x in (f"{m} m" if m < 1000 else f"{m / 1000:.1f} km", p["side"]) if x)
    near = "; ".join(f"{p['name']} ({far(p)})" for p in places)
    here = f"I am {'at' if distance <= AT_M else 'near'} {nearest}" + "".join(f", {i}" for i in inside if i != nearest)
    return f"{here}. Around me, the nearest and best known first: {near}."


# ---- a place by its name

#: the other places of the name that are given
OTHERS = 4
#: how far off a place is still as likely as one here: past it, a nearer or a better known one is meant
USUAL_M = 100_000.0
#: "the church in Hallstatt": how far from the second the first may be, where its record does not say it lies in it
IN_IT_M = 30_000.0
#: places of one name looked at
SAME = 5_000


def _by_name(con: sqlite3.Connection, name: str) -> list[tuple]:
    """The places called just this, as `_AROUND` gives them."""
    from app.hold import place_index
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'called'").fetchone():
        return []                                # an index of before the names: the new one is being built
    rows = con.execute("SELECT p.key, p.lat, p.lon, p.links, p.names, p.inside FROM called c JOIN places p ON p.id = c.id "
                       "WHERE c.name = ? LIMIT ?", (place_index.name_key(name), SAME)).fetchall()
    return [r for r in rows if name in {place_index.folded(n) for n in json.loads(r[4]).values()}]


def _meant(con: sqlite3.Connection, name: str) -> list[tuple]:
    """The places a person means by `name`: called so; or one in
    another ("Frauenkirche in Munich", "Colmar, France"), with a word between
    them or none, in any language; or without its first word ("the Louvre")."""
    from app.hold import place_index
    words = place_index.folded(name).split()[:12]
    if not words:
        return []
    if found := _by_name(con, " ".join(words)):
        return found
    for i in range(len(words) - 1, 0, -1):
        for skip in (1, 0):
            first, second = words[:i], words[i + skip:]
            if not second or not (wide := _by_name(con, " ".join(second))):
                continue
            held = {r[0] for r in wide}
            for w in (first, first[1:]):
                found = [r for r in _by_name(con, " ".join(w)) if _lies_in(con, r, held)
                         or any(distance_m(r[1], r[2], x[1], x[2]) <= IN_IT_M for x in wide[:50])] if w else []
                if found:
                    return found
    return _by_name(con, " ".join(words[1:])) if len(words) > 1 else []


def _lies_in(con: sqlite3.Connection, row: tuple, held: set[str], depth: int = 6) -> bool:
    keys = json.loads(row[5])
    for _ in range(depth):
        if not keys:
            return False
        if held & set(keys):
            return True
        up = con.execute("SELECT inside FROM places WHERE key = ?", (keys[0],)).fetchone()
        keys = json.loads(up[0]) if up else []
    return False


def called(root: Path, name: str, lat: float, lon: float, *, lang: str | None = None) -> dict[str, Any]:
    """The places a person at a position may mean by `name`, the likeliest first: near, and well known."""
    indexes = _indexes(root)
    if not indexes:
        return {"places": [], "why": NONE}
    out: list[tuple[float, dict[str, Any]]] = []
    for p in indexes:
        with closing(sqlite3.connect(f"file:{p}?mode=ro&immutable=1", uri=True)) as con:
            rows = [(math.log2(2 + r[3]) - math.log2(1 + d / USUAL_M), d, r) for r in _meant(con, name)
                    if (d := distance_m(lat, lon, r[1], r[2])) is not None]
            rows.sort(key=lambda x: (-x[0], x[2][0]))
            for score, d, r in rows[:OTHERS + 1]:
                names = json.loads(r[4])
                out.append((score, {"key": r[0], "name": name_in(names, lang), "names": _names(names), "latitude": r[1], "longitude": r[2],
                                    "distance_m": _rounded(d), "inside": _inside(con, json.loads(r[5]), lang)}))
    if not out:
        return {"places": [], "why": f"No place called \u201c{name}\u201d is known to this node."}
    out.sort(key=lambda x: (-x[0], x[1]["key"]))
    return {"places": [p for _, p in out[:OTHERS + 1]]}
