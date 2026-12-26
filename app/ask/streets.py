"""THE STREETS AROUND A POSITION (docs/notes/client-interfaces.md §9), for a
map a client draws: from the node's own street map (app/refs/streets.py).
Nobody else is asked, and the position is neither kept nor logged here.

In metres east and north of the position, whole ones, a line a flat list
`[e, n, e, n, …]`: a client turns and scales them, and moves them as the
reader moves, asking again only near the edge."""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from app.refs import streets

EQUATOR_M = 40_075_016.7
#: which level is drawn, by how far is asked for: every small street is on level 14 alone
LEVELS = ((2_000, 14), (4_000, 13), (8_000, 12), (math.inf, 11))
#: a level up while more tiles than this would be read: near the poles they are small
TILES = 25
#: past it the small streets are left out: thousands, and a grey ground on a map
SMALL_M = 4_000
#: finer than this part of the way asked for is not seen on a map
FINE = 1 / 600
#: on a street: this near its line
ON_M = 15.0


def _called(texts: dict[str, str]) -> str | None:
    """As the signs along it say: a motorway by its number, another by its
    name, or by its number where it has none (a road between two towns)."""
    number = (texts.get("ref") or "").split(";")[0].strip()
    name = (texts.get("name") or "").strip()
    return ((number or name) if texts.get("kind") == "highway" else (name or number)) or None


def _road(kind: int, texts: dict[str, str]) -> tuple[str, str | None] | None:
    if kind != streets.LINE:
        return None
    what = texts.get("kind")
    if what in ("highway", "major_road"):
        return "main", _called(texts)
    # a driveway, an aisle of a car park: not a street
    if what != "minor_road" or texts.get("kind_detail") in ("service", "driveway", "raceway"):
        return None
    return "streets", _called(texts)


def _water(kind: int, texts: dict[str, str]) -> tuple[str, None] | None:
    if kind == streets.AREA:
        return ("water", None) if texts.get("kind") not in ("swimming_pool", "fountain") else None
    return ("rivers", None) if kind == streets.LINE and texts.get("kind") in ("river", "canal") else None


def _thin(line: list[tuple[float, float]], fine: float) -> list[int]:
    """Without the points that would not be seen; whole metres."""
    out: list[int] = []
    at = (math.inf, math.inf)
    for i, (e, n) in enumerate(line):
        if i and i < len(line) - 1 and math.hypot(e - at[0], n - at[1]) < fine:
            continue
        at = (e, n)
        out += (round(e), round(n))
    return out


def around(louise_root: Path, lat: float, lon: float, radius_m: float) -> dict[str, Any]:
    """`main`, `streets`, `rivers`: lines; `water`: areas, each its rings
    (a ring inside a ring is land). `names`: of `main` and of `streets`, which
    of its lines each name is of. `why`, in words, where there is no map."""
    out: dict[str, Any] = {"radius_m": round(radius_m), "main": [], "streets": [], "rivers": [], "water": [],
                           "names": {"main": {}, "streets": {}}, "credit": streets.CREDIT}
    try:
        held = streets.held(streets.base_of(louise_root))
    except streets.NotHeld:
        # the reason in full, with its folder and its command, is the operator's: `louise node streets show`
        return {**out, "why": "This node holds no street map yet."}
    lat = max(-85.0, min(85.0, lat))                                  # the map's own edge
    metres = EQUATOR_M * math.cos(math.radians(lat))                  # the world's width, here
    cx, cy = (lon + 180) / 360, (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2
    far, fine = radius_m / metres, radius_m * FINE
    level = next(z for r, z in LEVELS if radius_m <= r)
    while True:
        n = 1 << level
        xs, ys = range(math.floor((cx - far) * n), math.floor((cx + far) * n) + 1), range(max(0, math.floor((cy - far) * n)), min(n - 1, math.floor((cy + far) * n)) + 1)
        if len(xs) * len(ys) <= TILES or not level:
            break
        level -= 1
    for x in xs:
        for y in ys:
            tile = held.tile(level, x % n, y)                         # over the 180th meridian
            for (kind, name), lines in streets.features(tile, {"roads": _road, "water": _water}) if tile else ():
                if kind == "streets" and radius_m > SMALL_M:
                    continue
                placed = [[(((x + px) / n - cx) * metres, (cy - (y + py) / n) * metres) for px, py in line] for line in lines]
                seen = [t for line in placed if len(line) > 1 and _near(line, radius_m, 2 * fine) and len(t := _thin(line, fine)) > 2]
                if kind == "water":
                    out["water"] += [seen] if seen else []
                else:
                    if name and seen:
                        out["names"][kind].setdefault(name, []).extend(range(len(out[kind]), len(out[kind]) + len(seen)))
                    out[kind] += seen
    return {**out, "as_of": held.about["as_of"]}


def on(louise_root: Path, lat: float, lon: float, heading: float) -> str | None:
    """The name of the street at a point that goes this way: None where none
    is known, or another as near is called otherwise (a wrong name is worse)."""
    got = around(louise_root, lat, lon, ON_M * 3)
    best: dict[str, float] = {}
    for kind, names in got["names"].items():
        for name, which in names.items():
            for line in (got[kind][i] for i in which):
                for e, n, e2, n2 in zip(line[::2], line[1::2], line[2::2], line[3::2]):
                    de, dn = e2 - e, n2 - n
                    if not (de or dn) or abs((math.degrees(math.atan2(de, dn)) - heading + 90) % 180 - 90) > 30:
                        continue
                    t = max(0.0, min(1.0, -(e * de + n * dn) / (de * de + dn * dn)))
                    best[name] = min(best.get(name, math.inf), math.hypot(e + t * de, n + t * dn))
    near = sorted((d, name) for name, d in best.items() if d <= ON_M)
    return near[0][1] if near and (len(near) == 1 or near[1][0] - near[0][0] > ON_M / 3) else None


def _near(line: list[tuple[float, float]], radius: float, small: float) -> bool:
    """In the square asked for, and large enough to be seen."""
    es, ns = [p[0] for p in line], [p[1] for p in line]
    w, e, s, n = min(es), max(es), min(ns), max(ns)
    return e >= -radius and w <= radius and n >= -radius and s <= radius and max(e - w, n - s) >= small
