"""THE WAY TO A PLACE (docs/notes/client-interfaces.md §9; operator,
2026-12-26: "yes, build the route to a destination with BRouter"): the line a
car drives from where the reader is to a place they named, its length and its
time. No turn is announced: it is drawn, and the guide tells what lies along it.

BRouter (Arndt Brenschede, MIT, pinned in the Dockerfile) finds it, on the
roads the node holds (app/refs/roads.py): one bounded process a question, its
memory given back after. Its server would hold ~300 MB for a question a day.
The place is found by name in the node's own index of places
(app/hold/place_index.py). Nobody else is asked, and neither end is kept or
logged here.
"""
from __future__ import annotations

import math
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from app.ask import places
from app.refs import roads

#: put in the image by the Dockerfile
PROGRAM = Path("/usr/share/louise/brouter")
JAR, PROFILE = "brouter.jar", "car-fast.brf"
JAVA = str(PROGRAM / "java/bin/java")
HEAP = "256M"
#: the whole question's bound, every try in it
BOUND_S = 100.0
#: at once, and how long one more waits for its turn
AT_ONCE = 2
TURN_S = 15.0
_turns = threading.BoundedSemaphore(AT_ONCE)
#: where a car reaches no road at the point itself (a cathedral's square, a
#: park): the points looked at around it, metres and how many, near first
AROUND = ((100.0, 4), (300.0, 8), (1000.0, 8))
#: the line's points left out where it bends less than this
FINE_M = 8.0

NO_WAY = "No road leads there from where you are."
TOO_FAR = "That is too far for this node to work out in time."
BUSY = "This node is already working out other routes. Try again in a moment."
NO_PROGRAM = "This node has no program to find a route with."

_POINT = re.compile(r'<trkpt lon="(-?[\d.]+)" lat="(-?[\d.]+)"')
_SUMS = re.compile(r"track-length = (\d+) .*? time=((?:\d+h )?(?:\d+m )?(?:\d+s)?)")


class NoWay(RuntimeError):
    """In words."""


def _seconds(said: str) -> int:
    return sum(int(n) * {"h": 3600, "m": 60, "s": 1}[u] for n, u in re.findall(r"(\d+)([hms])", said))


def _asked(folder: Path, profiles: Path, a: tuple[float, float], b: tuple[float, float], until: float) -> str:
    """BRouter's own answer. The ends are `(lat, lon)`."""
    left = until - time.monotonic()
    if left < 1:
        raise NoWay(TOO_FAR)
    q = "_".join(f"{x:.6f}" for x in (a[1], a[0], b[1], b[0])) + f"_{Path(PROFILE).stem}_0"
    try:
        r = subprocess.run([JAVA, f"-Xmx{HEAP}", f"-DmaxRunningTime={max(1, int(left) - 1)}", f"-DprofileBaseDir={profiles}",
                            "-cp", str(PROGRAM / JAR), "btools.server.BRouter", str(folder / "segments"), q],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=left, check=False)
    except subprocess.TimeoutExpired:
        raise NoWay(TOO_FAR) from None
    except OSError:
        raise NoWay(NO_PROGRAM) from None
    return r.stdout


def _ring(at: tuple[float, float], radius: float, n: int) -> list[tuple[float, float]]:
    up = math.degrees(radius / places.EARTH_M)
    wide = up / max(0.01, math.cos(math.radians(at[0])))
    return [(max(-89.9, min(89.9, at[0] + up * math.cos(2 * math.pi * k / n))),
             (at[1] + wide * math.sin(2 * math.pi * k / n) + 540) % 360 - 180) for k in range(n)]


def _near(at: tuple[float, float]) -> list[tuple[float, float]]:
    return [at, *(p for radius, n in AROUND for p in _ring(at, radius, n))]


def _found(folder: Path, a: tuple[float, float], b: tuple[float, float]) -> str:
    until = time.monotonic() + BOUND_S
    starts, ends = _near(a), _near(b)
    with tempfile.TemporaryDirectory(prefix="louise-route-") as tmp:
        profiles = Path(tmp)                          # the roads' own words beside the car's profile, as BRouter wants them
        (profiles / "lookups.dat").symlink_to((folder / "lookups.dat").resolve())
        (profiles / PROFILE).symlink_to((PROGRAM / PROFILE).resolve())
        i = j = 0
        while i < len(starts) and j < len(ends):
            said = _asked(folder, profiles, starts[i], ends[j], until)
            if "<trkpt" in said:
                return said
            if "start island" in said or "from-position not mapped" in said:
                i += 1
            elif "target island" in said or "to-position not mapped" in said:
                j += 1
            elif "timeout" in said or "OutOfMemory" in said or "killed" in said:
                raise NoWay(TOO_FAR)
            elif "not found" in said or "no track" in said:         # "datafile E30_S40.rd5 not found": the sea
                raise NoWay(NO_WAY)
            else:
                raise NoWay("The program that finds the route gave no answer it could be read by.")
        raise NoWay(NO_WAY)


def thinned(line: list[tuple[float, float]], fine: float = FINE_M) -> list[tuple[float, float]]:
    """Without the points that lie on the line without them (Douglas and Peucker, 1973)."""
    if len(line) < 3:
        return line
    keep = {0, len(line) - 1}
    todo = [(0, len(line) - 1)]
    m = math.radians(places.EARTH_M)
    while todo:
        i, j = todo.pop()
        if j - i < 2:
            continue
        (la, lo), (lb, lp) = line[i], line[j]
        cos = math.cos(math.radians(la))
        ex, ey = (lp - lo) * cos * m, (lb - la) * m
        long = math.hypot(ex, ey)
        far, at = 0.0, i
        for k in range(i + 1, j):
            x, y = (line[k][1] - lo) * cos * m, (line[k][0] - la) * m
            along = max(0.0, min(1.0, (x * ex + y * ey) / long ** 2)) if long else 0.0
            d = math.hypot(x - along * ex, y - along * ey)
            if d > far:
                far, at = d, k
        if far > fine:
            keep.add(at)
            todo += [(i, at), (at, j)]
    return [line[k] for k in sorted(keep)]


def between(louise_root: Path, a: tuple[float, float], b: tuple[float, float]) -> dict[str, Any]:
    """`line` (`[lat, lon]` each), `length_m`, `seconds`; `why` in words where there is none."""
    try:
        folder, about = roads.held(roads.base_of(louise_root))
        if not _turns.acquire(timeout=TURN_S):
            raise NoWay(BUSY)
        try:
            said = _found(folder, a, b)
        finally:
            _turns.release()
        sums = _SUMS.search(said)
        line = [(float(lat), float(lon)) for lon, lat in _POINT.findall(said)]
        if sums is None or len(line) < 2:
            raise NoWay("You are there already.")
    except roads.NotHeld:                        # the command and the folder are `louise node roads show`'s to say
        return {"line": [], "why": "This node holds no roads yet to find a route on."}
    except NoWay as e:
        return {"line": [], "why": str(e)}
    return {"line": [[round(x, 5), round(y, 5)] for x, y in thinned(line)], "length_m": int(sums[1]), "seconds": _seconds(sums[2]),
            "credit": roads.CREDIT, "as_of": about["as_of"]}


def to(louise_root: Path, collections_root: Path, lat: float, lon: float, *, name: str | None = None,
       at: tuple[float, float] | None = None, lang: str | None = None) -> dict[str, Any]:
    """The way to the place called `name`, or to `at`. `to`: the place taken; `others`: what else is called so."""
    if at is not None:
        return between(louise_root, (lat, lon), at)
    found = places.called(collections_root, name or "", lat, lon, lang=lang)
    if not found["places"]:
        return {"line": [], "to": None, "others": [], "why": found["why"]}
    first, *others = found["places"]
    return {**between(louise_root, (lat, lon), (first["latitude"], first["longitude"])), "to": first, "others": others}
