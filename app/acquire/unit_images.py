"""THE PER-OBJECT UNIT'S IMAGES: images first, the JSON last — one loop for
every image collection whose unit is an object's JSON and the image files it
names (the Met, app/acquire/met.py; the Louvre, app/acquire/louvre.py). It is
the Met's own loop, moved here unchanged so both units run it (Architecture,
2026-12-11, the operator's choice A: "What the Met does for its images, the
Louvre does for its admitted pictures, through the same code").

`land` is called once the unit's JSON is STAGED beside its completion mark
and checked, and lands every image the caller names:

  * an image already held is not fetched again unless the unit is a
    REVISION (`revision=True`): then each is fetched again beside the held
    one (`<name>.staged`) and replaces it, since the origin replaces in place
    (invariant 11, "dropped where it replaces in place"); a held file the new
    JSON no longer names is removed;
  * every byte through the transport's `fetch_one`, which draws from the
    budget per chunk (invariant 5), each image's host through `endpoint_for`;
  * an image the origin answers 404 or 410 for is RAGE's degraded unit
    (app/rage/degraded.py): the unit is kept, marked with the images it
    lacks and the origin's token it was judged against (`origin_modified`),
    asked again only when that moves (a callable: the Met's token is a CSV
    row, read only where an image is missing); given whole, the mark is cleared. A
    held image now answered 404 is kept: never less than the origin gave;
  * WITHHELD parts (Architecture, 2026-12-11, Q1/Q4): `withheld`, the
    images the caller's written admitted rule does not let a node hold, are
    never fetched; `vet(path)`, where given, judges a landed image against
    that same written rule before it is kept, and a reason (a string) drops
    its bytes. Both go into RAGE's
    mark (`degraded.mark(withheld=…)`), `{part, url, why}`, which makes the
    record's `origin_gaps` "not-admitted" and does not make the unit
    degraded (the Louvre's pictures: its credit, a protected work, over the
    CGU's medium definition);
  * AN ANSWER THAT IS NO PICTURE (`vet` raises `Unreadable`: a WAF's or a
    maintenance page answered 200 once) is never withheld — withheld is the
    written rule's word alone (Architecture's review of #1329, B1): it is a
    LACK, `why` "unreadable" (09 §9.5), the unit degraded and the picture
    asked again with it, as a 404's;
  * the staged JSON replaces the completion mark LAST, so a unit is held
    whole or not at all (invariant 2), and a pass stopped between two images
    resumes there.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from app.rage import degraded

from .spec import Endpoint, RemoteFile, TransportError

#: the statuses that say the origin does not have the file
GONE_STATUSES = (404, 410)


def gone_status(e: BaseException) -> int | None:
    """The status of a fetch the origin answered "no such file" (404, 410),
    from the `httpx.HTTPStatusError` the transport raised it from; None for
    any other fault (a 5xx, a timeout: the engine's deferral)."""
    cause = e.__cause__
    if isinstance(cause, httpx.HTTPStatusError) and cause.response.status_code in GONE_STATUSES:
        return cause.response.status_code
    return None


class Unreadable(Exception):
    """`vet`'s answer for bytes that are no picture it reads: a lack, never a
    withheld part (module docstring)."""


@dataclass
class Landed:
    """What `land` did: the bytes it moved, and the images withheld
    (`{part, url, why}` each), the caller's and `vet`'s."""
    moved: int = 0
    withheld: list[dict] = field(default_factory=list)


def land(transport, mark: Path, staged: Path, images: list[tuple[str, str]], *,
         endpoint_for: Callable[[str], tuple[Endpoint, str]], revision: bool, origin: str,
         origin_modified: Callable[[], str | None], moved: int = 0, keep: frozenset[str] = frozenset(),
         withheld: list[dict] = (), vet: Callable[[Path], str | None] | None = None) -> Landed:
    """Every image of `images` (`(url, file name)`, in order) landed beside
    `mark`, then `staged` (the unit's checked JSON) put in its place (module
    docstring). `origin` names the origin in a degraded mark's words; `keep`,
    the unit's other files a revision must not remove; `moved`, the bytes the
    JSON already moved."""
    out = Landed(moved=moved, withheld=[dict(w) for w in withheld])
    unit = mark.parent
    lacks: list[dict] = []
    # what a stopped pass already landed and dropped (`vet`), kept withheld
    # rather than fetched again; a revision judges every image anew
    before = {} if revision else {d["part"]: d for d in (degraded.read(mark) or {}).get("withheld") or []}
    for url, name in images:
        target = unit / name
        if target.is_file() and not revision:   # landed by an earlier, stopped pass
            continue
        if name in before and before[name].get("url") == url:
            out.withheld.append(before[name])
            continue
        ep, path = endpoint_for(url)
        into = target.with_name(target.name + ".staged") if revision else target
        try:
            out.moved += transport.fetch_one(ep, RemoteFile(rel_path=name, remote=path), into, 0)
        except TransportError as e:
            status = gone_status(e)
            if status is None:
                raise                          # the origin's episode: deferred, as before
            into.unlink(missing_ok=True)
            if not target.is_file():           # a held image is kept: never less than it gave
                lacks.append({"part": name, "url": url, "status": status})
            continue
        try:
            why = vet(into) if vet is not None else None
        except Unreadable:
            into.unlink(missing_ok=True)
            if not target.is_file():           # a held image is kept: never less than it gave
                lacks.append({"part": name, "url": url, "why": "unreadable"})
            continue
        if why:
            into.unlink()                        # never kept: no hash recorded (Q1)
            if revision:
                target.unlink(missing_ok=True)   # the held one is the origin's older picture
            out.withheld.append({"part": name, "url": url, "why": why})
    if lacks:
        said = sorted({str(d["status"]) if "status" in d else "no picture" for d in lacks})
        degraded.mark(mark, why=f"{origin} answers {', '.join(said)} "
                                f"for {len(lacks)} image(s) its JSON names",
                      lacks=lacks, origin_modified=origin_modified(), withheld=out.withheld)
    elif out.withheld:
        degraded.mark(mark, why=f"{len(out.withheld)} image(s) its JSON names withheld by the "
                                f"collection's admitted rule", lacks=[], withheld=out.withheld)
    else:
        degraded.clear(mark)
    if revision:
        for _, name in images:
            if (unit / (name + ".staged")).is_file():
                os.replace(unit / (name + ".staged"), unit / name)
        named = {name for _, name in images} - {w["part"] for w in out.withheld}
        keep_all = named | {mark.name, staged.name, degraded.path_of(mark).name} | set(keep)
        for p in unit.iterdir():
            if p.is_file() and p.name not in keep_all:
                p.unlink()            # an image the origin no longer names: replaced in place
    os.replace(staged, mark)          # the completion mark, last
    return out
