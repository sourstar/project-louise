"""RAGE'S HELD UNIT, UNCHANGED: when a record line already built is taken
again, for every collection whose unit is one file and the parts beside it
(operator, 2026-12-24, verbatim: "If the image size is not changed, the
image is not changed. Ence if the json does not change, then the image does
not change. Just try downloading again the inages whose download failed in
the past, but also for this there is already a rule"; "Architecture has to
fucking find the rule already set, and fucking make it an architectural
level rule").

A unit of this shape (the Met, the Louvre: a JSON and its images, 09 §9.5's
figures) is UNCHANGED since its line was built where:

  * its own file's bytes hash to the line's `origin_hash` — read and hashed,
    content identity, as CLAUDE.md's rule of 2026-12-07 has it (the JSON is
    a few KB);
  * every part the line names is held at the size the line records for it.
    A part is judged by its SIZE, never read again: the operator's amendment
    of the content-identity rule for the parts of a unit whose own file is
    unchanged (2026-12-24, above). The JSON names each part, and the origin
    replaces a part only under a changed JSON or as a part of another size;
  * the unit's degraded mark (app/rage/degraded.py) says what it said when
    the line was built: the line's `origin_gaps` are the mark's `gaps`. A
    part given since (the mark's `due`, the one rule that asks a degraded
    unit again, then `clear`) moves it, and only it is parsed again.

Then the line is taken as it is, its figures' digests with it: no part is
read, nothing is hashed but the unit's own file. Otherwise `unit_moved`
says why, and the unit is parsed as a build by the book parses it.

Standardised alternative, not taken: HTTP's validators (RFC 9110 §8.8) — a
part's strong ETag kept per file decides whether the ORIGIN changed it, and
the acquisition already asks with it (app/acquire/unit_images.py); a local
digest per file (a Merkle leaf, BitTorrent v2's piece layer) would decide it
by content at the cost of one read of every part at its arrival, kept. It
would pay where a part can change on this node's disk without its size
moving, which nothing here writes.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import degraded


@dataclass(frozen=True)
class HeldUnit:
    """`moved`: why the unit moved since its line was built, in plain words,
    or None where it is unchanged; `plates`: then each carried figure's
    digest and the part that holds it ({sha256: href}), for the part's
    figures container (app/pack/build.py `_figures_of_part`)."""
    moved: str | None
    plates: dict[str, str] = field(default_factory=dict)


def judged(line: dict, primary: Path, *, origin_hash: Callable[[bytes], str],
           names: Callable[[bytes], dict[int, str]]) -> HeldUnit:
    """The module's rule over the line built from the unit whose own file is
    `primary`. `origin_hash`: the plugin's hash of that file; `names`: from
    its bytes, each figure's `seq` to the part's name beside it (the JSON
    names its parts, so an unchanged JSON names the same ones)."""
    primary = Path(primary)
    try:
        data = primary.read_bytes()
    except OSError as e:
        return HeldUnit(f"its {primary.name} is not readable ({type(e).__name__})")
    if origin_hash(data) != line.get("origin_hash"):
        return HeldUnit(f"its {primary.name} changed")
    try:
        named = names(data)
    except (ValueError, TypeError, KeyError) as e:
        return HeldUnit(f"its {primary.name} names no parts here ({type(e).__name__})")
    plates: dict[str, str] = {}
    for f in line.get("figures") or ():
        if f.get("carried") is False:
            continue                           # named, never carried: no bytes to judge
        href = named.get(int(f.get("seq", -1)))
        if href is None:
            return HeldUnit(f"its figure {f.get('seq')!r} is not named by its {primary.name}")
        try:
            size = os.stat(primary.parent / href).st_size
        except OSError:
            return HeldUnit(f"its part {href} is not held")
        if size != f.get("bytes"):
            return HeldUnit(f"its part {href} is {size:,} bytes, {f.get('bytes')!r} when built")
        plates[str(f["hash"])] = href
    if degraded.gaps(degraded.read(primary)) != list(line.get("origin_gaps") or ()):
        return HeldUnit("its degraded mark changed since it was built")
    return HeldUnit(None, plates)
