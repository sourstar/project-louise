"""THE ROADS A ROUTE IS FOUND ON (docs/notes/client-interfaces.md §9; operator,
2026-12-26: "yes, build the route to a destination with BRouter"): the road
network of the whole world, held by the node, so that nobody else is told
where a reader goes.

THE ORIGIN FORM, and why: BRouter's own segments, made from OpenStreetMap every
week, 1,142 files of 5 by 5 degrees, ~10 GB. Not OpenStreetMap's planet file:
the segments would have to be cut here, a day of work for the same roads. Not a
region: which one says where the reader is, and a journey leaves it. With them
`lookups.dat`, the words the segments are written in: the program's own copy is
older, and refuses them.

REFERENCE DATA (06 §6.5), as the street map is (app/refs/streets.py): the
ODbL's terms, acknowledged before the first byte. BRouter checks each block's
checksum as it reads it.

    <base>/TERMS.txt, ack.json      the licence and its acknowledgement
    <base>/<day>/segments/*.rd5     the roads; <base>/<day>/lookups.dat
    <base>/<day>/built.json         what is held, written last: whole once it is there
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from app.acquire.spec import Endpoint, RemoteFile, Transport
from app.acquire.transport_https import HttpsTransport
from app.engines import licensing
from app.refs import streets
from app.refs.streets import BUILT, CREDIT, NotHeld  # noqa: F401 — the same map's, the same words

SOURCE_ID = "roads"
ORIGIN = "https://brouter.de/brouter"
LISTING = "segments4/"
#: left free on the disk after the download
SPARE = 20_000_000_000
#: fewer than these is not the world: a listing cut short, or an origin that changed
FEWEST = 1_000
_ROW = re.compile(r'<a href="([EW]\d{1,3}_[NS]\d{1,2}\.rd5)">[^<]*</a>\s+(\d{2}-[A-Z][a-z]{2}-\d{4} \d{2}:\d{2})\s+(\d+)')


def base_of(louise_root: Path) -> Path:
    """`<LOUISE_ROOT>/roads`: a link to a larger disk is as good."""
    return Path(louise_root) / SOURCE_ID


def lay_terms(base: Path) -> Path:
    return streets.lay_terms(base)


def acknowledge(base: Path) -> dict:
    lay_terms(base)
    return licensing.make_ref_ack(Path(base))


def held(base: Path) -> tuple[Path, dict[str, Any]]:
    """The newest roads held whole and what they are, once their terms are acknowledged; else NotHeld says why."""
    found = sorted(p.parent for p in Path(base).glob(f"*/{BUILT}"))
    if not found:
        raise NotHeld("This node holds no roads to find a route on (louise node roads get).")
    if (why := licensing.ref_held_back(Path(base), SOURCE_ID)) is not None:
        raise NotHeld(why)
    return found[-1], json.loads((found[-1] / BUILT).read_text(encoding="utf-8"))


def _listing(base: Path, transport: HttpsTransport) -> dict[str, tuple[str, int]]:
    """Each segment offered: the day and hour it was made, its bytes."""
    page = Path(base) / "listing.html"
    transport.fetch_one(Endpoint(Transport.HTTPS, ORIGIN), RemoteFile(LISTING), page, 0)
    out = {name: (datetime.strptime(at, "%d-%b-%Y %H:%M").strftime("%Y%m%d%H%M"), int(size))
           for name, at, size in _ROW.findall(page.read_text(encoding="utf-8", errors="replace"))}
    if len(out) < FEWEST:
        raise NotHeld(f"BRouter's listing names {len(out)} road files where the world has over {FEWEST}: nothing is fetched")
    return out


def get(base: Path, *, say: Callable[[str], None] = print, transport: HttpsTransport | None = None) -> dict[str, Any]:
    """The newest roads into `base`, then the ones before them removed. Resumed where it stopped."""
    base = Path(base)
    lay_terms(base)
    if (why := licensing.ref_held_back(base, SOURCE_ID)) is not None:
        raise NotHeld(why)
    transport = transport or HttpsTransport()
    with open(base / ".lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise NotHeld("the roads are being fetched already") from None
        offered = _listing(base, transport)
        day = max(at for at, _ in offered.values())[:8]
        to = base / day
        if not (to / BUILT).is_file():
            for _ in range(3):                                        # made anew while it was fetched: what moved is fetched again
                _segments(to, offered, transport, say)
                transport.fetch_one(Endpoint(Transport.HTTPS, ORIGIN), RemoteFile("profiles2/lookups.dat"), to / "lookups.dat", 0)
                now = _listing(base, transport)
                if now == offered:
                    break
                offered = now
            else:
                raise NotHeld("the roads changed at their origin while they were fetched, three times: run it again later")
            built = {"build": day, "files": len(offered), "bytes": sum(s for _, s in offered.values()),
                     "as_of": f"{day[:4]}-{day[4:6]}-{day[6:]}", "origin": f"{ORIGIN}/segments4/"}
            tmp = to / f".{BUILT}"
            tmp.write_text(json.dumps(built), encoding="utf-8")
            os.replace(tmp, to / BUILT)
        for old in base.iterdir():
            if old.is_dir() and old.name.isdigit() and old.name != day:
                shutil.rmtree(old, ignore_errors=True)
        return json.loads((to / BUILT).read_text(encoding="utf-8"))


def _segments(to: Path, offered: dict[str, tuple[str, int]], transport: HttpsTransport, say: Callable[[str], None]) -> None:
    """Every segment offered. `made.json`: the hour each one here was made at; one made anew is fetched anew."""
    seg = to / "segments"
    seg.mkdir(parents=True, exist_ok=True)
    marks = to / "made.json"
    made: dict[str, str] = json.loads(marks.read_text(encoding="utf-8")) if marks.is_file() else {}

    def here(name: str) -> bool:
        f = seg / name
        return made.get(name) == offered[name][0] and f.is_file() and f.stat().st_size == offered[name][1]
    todo = sorted(n for n in offered if not here(n))
    total, need = sum(s for _, s in offered.values()), sum(offered[n][1] for n in todo)
    if need and (free := shutil.disk_usage(to).free) < need + SPARE:
        raise NotHeld(f"the roads need {(need + SPARE) / 1e9:.0f} GB free at {to.parent} ({SPARE / 1e9:.0f} of them left free), "
                      f"and {free / 1e9:.0f} are: {to.parent} may be a link to a larger disk")
    say(f"[roads] {to.name}: {total / 1e9:.1f} GB in {len(offered)} files, {(total - need) / 1e9:.1f} of them here")
    spoke = time.monotonic()
    for name in todo:
        f = seg / name
        got = transport.fetch_one(Endpoint(Transport.HTTPS, ORIGIN), RemoteFile(f"segments4/{name}"), f, 0)
        if got != offered[name][1]:
            f.unlink(missing_ok=True)                                 # made anew since the listing: the next one names it
            made.pop(name, None)
            continue
        made[name] = offered[name][0]
        need -= got
        tmp = marks.with_suffix(".tmp")
        tmp.write_text(json.dumps(made), encoding="utf-8")
        os.replace(tmp, marks)
        if time.monotonic() - spoke >= 60:
            spoke = time.monotonic()
            say(f"[roads] {to.name}: {(total - need) / 1e9:.1f} of {total / 1e9:.1f} GB")
    for f in seg.glob("*.rd5"):
        if f.name not in offered:
            f.unlink()
