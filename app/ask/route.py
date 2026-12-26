"""THE WAY TO A PLACE (docs/notes/client-interfaces.md §9; operator,
2026-12-26: "yes, build the route to a destination with BRouter"): the line a
car drives from where the reader is to a place they named, its length and its
time, and the turns along it (operator, the same day: "add turn directions to
the route"): where, which way, and into which street, by the node's own street
map (app/ask/streets.py): BRouter's roads carry no names.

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

from app.ask import places, streets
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


#: BRouter's own words for a turn (its VoiceHint; "comment-style", mode 4 of its
#: profile) and ours. Not among them: `C`, straight on, which nobody needs told
_TURN = re.compile(r"\$turn\$\s*([A-Z]+)(\d*);\s*(\d+);")
_KINDS = {"TL": "left", "TSLL": "slightly_left", "TSHL": "sharply_left", "TR": "right", "TSLR": "slightly_right", "TSHR": "sharply_right",
          "KL": "keep_left", "KR": "keep_right", "TU": "back", "TLU": "back", "TRU": "back", "RNDB": "roundabout", "RNLB": "roundabout"}
_MODE = re.compile(r"^(assign turnInstructionMode\s*=\s*)\d+", re.M)
#: the street turned into is read this far past the turn, clear of the crossing
PAST_M = 40.0
#: a turn's name is not worth waiting longer for, all of them together
NAMES_S = 5.0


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
        (profiles / PROFILE).write_text(_MODE.sub(r"\g<1>4", (PROGRAM / PROFILE).read_text(encoding="utf-8")), encoding="utf-8")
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


def thinned(line: list[tuple[float, float]], fine: float = FINE_M, always: tuple[int, ...] = ()) -> list[int]:
    """The points it needs, by their place in it: without those that lie on the
    line without them (Douglas and Peucker, 1973). `always`: kept."""
    if len(line) < 3:
        return list(range(len(line)))
    keep = {0, len(line) - 1, *always}
    ends = sorted(keep)
    todo = list(zip(ends, ends[1:]))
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
    return sorted(keep)


def _past(line: list[tuple[float, float]], k: int) -> tuple[float, float, float]:
    """`PAST_M` along the line from its point `k`: where, and which way it goes there."""
    left, m = PAST_M, math.radians(places.EARTH_M)
    lat, lon, way = *line[k], 0.0
    for (a, b), (c, d) in zip(line[k:], line[k + 1:]):
        e, n = (d - b) * math.cos(math.radians(a)) * m, (c - a) * m
        long = math.hypot(e, n)
        if not long:
            continue
        t = min(1.0, left / long)
        lat, lon, way = a + t * (c - a), b + t * (d - b), math.degrees(math.atan2(e, n)) % 360
        left -= long
        if left <= 0:
            break
    return lat, lon, way


def _turns_of(louise_root: Path, said: str, line: list[tuple[float, float]]) -> list[dict[str, Any]]:
    """`at`: the point of the line; `kind`; `exit` of a roundabout; `name` of the street turned into, where it is known."""
    out: list[dict[str, Any]] = []
    until = time.monotonic() + NAMES_S
    for word, number, at in _TURN.findall(said):
        k = int(at)
        if word not in _KINDS or not 0 < k < len(line) - 1:
            continue
        name = streets.on(louise_root, *_past(line, k)) if _KINDS[word] != "roundabout" and time.monotonic() < until else None
        out.append({"at": k, "kind": _KINDS[word], **({"exit": int(number)} if number else {}), **({"name": name} if name else {})})
    return out


def between(louise_root: Path, a: tuple[float, float], b: tuple[float, float]) -> dict[str, Any]:
    """`line` (`[lat, lon]` each), `turns` (`at`, the place in the line of each), `length_m`, `seconds`; `why` in words where there is none."""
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
    turns = _turns_of(louise_root, said, line)
    kept = thinned(line, always=tuple(t["at"] for t in turns))
    place = {k: i for i, k in enumerate(kept)}
    return {"line": [[round(line[k][0], 5), round(line[k][1], 5)] for k in kept], "turns": [{**t, "at": place[t["at"]]} for t in turns], "length_m": int(sums[1]), "seconds": _seconds(sums[2]),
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
