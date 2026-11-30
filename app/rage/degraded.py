"""RAGE'S DEGRADED UNIT: what every collection does with a unit its origin
cannot give whole (operator, 2026-11-28, verbatim: "It may be a malformed
record that cannot be fixed, and it is pointless the keep idiotically trying
to fetch what might never exist. I propose to keep the record, mark it as
degraded, mark the parts as missing and carry on. Upon future pollings of
the source those degraded records are checked if their records show an
update."; 2026-11-30: "Move it into RAGE now", after the Met's fetch was
stopped every two hours by one image its server answers 404 for).

The rule, for every acquisition:

  * the unit is KEPT — whatever the origin gave lands, its completion mark
    included — and the pass carries on: a part the origin does not have is
    the origin's fact, never a failed pass, never retried on a backoff;
  * it is MARKED DEGRADED: why, the parts missing (`lacks`), the origin's
    own version it was judged against (`origin_modified`, whatever token the
    origin gives: a date, a row digest), when;
  * it is ASKED AGAIN ONLY WHEN THE ORIGIN SHOWS A CHANGE: `due` compares
    the origin's token now with the one it was judged against. Asked again
    and given whole, the mark is `clear`ed;
  * the record says what is missing: 09 §9.5 `origin_gaps` (`gaps`), one
    `{"part", "why": "absent"}` per part, beside RAGE's figures
    (app/rage/figures.py: an absent plate leaves neither marker nor entry).

THE MARK is a small HIDDEN JSON file beside the unit, `.<unit>.degraded.json`:
one write per unit, no shared record to lock. Hidden, so a plugin that takes
a unit's visible files as its parts (EUR-Lex's `unit_files`) never reads it
as one; inside the unit's directory, so a plugin that signs every file there
(the Met's discovery) sees marking and clearing move the signature.

Users: the Met (app/acquire/met.py: an image answered 404/410) and EUR-Lex
(app/acquire/cellar.py: a unit still not whole after its one ask; its marks
written into the dump's incomplete record from 2026-11-28 are carried here
once, `cellar._degraded_into_rage`).
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

#: the mark's suffix, beside the unit's own file (and hidden: `path_of`)
SUFFIX = ".degraded.json"


def path_of(unit: Path) -> Path:
    """The mark of the unit whose file (its completion mark) is `unit`."""
    unit = Path(unit)
    return unit.with_name(f".{unit.name}{SUFFIX}")


def mark(unit: Path, *, why: str, lacks: list[dict], origin_modified: str | None = None) -> dict:
    """`unit` kept and marked degraded. `lacks`: one `{"part", …}` per part
    the origin did not give (the part's name in the unit, and whatever the
    origin said: its URL, its status). Written atomically."""
    entry = {"degraded": True, "why": why,
             "lacks": sorted(lacks, key=lambda d: str(d.get("part", "")).encode("utf-8")),
             "origin_modified": origin_modified,
             "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    p = path_of(unit)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}")
    tmp.write_text(json.dumps(entry, sort_keys=True, indent=1), encoding="utf-8")
    os.replace(tmp, p)
    return entry


def clear(unit: Path) -> None:
    """The unit given whole: no longer degraded."""
    path_of(unit).unlink(missing_ok=True)


def get(unit: Path) -> dict | None:
    """The unit's mark, or None where it is whole. Not opened where it is
    not there (what a parse opens, its fetch must have read:
    tests/origin_coverage.py)."""
    p = path_of(unit)
    if not p.is_file():
        return None
    try:
        got = json.loads(p.read_bytes())
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) and got.get("degraded") else None


def due(entry: dict | None, origin_modified: str | None) -> bool:
    """Whether a degraded unit is asked again: only when the origin shows a
    change — its token now differs from the one it was judged against. A
    unit with no mark is not this rule's business (False)."""
    if not entry:
        return False
    return origin_modified is not None and origin_modified != entry.get("origin_modified")


def lacking(entry: dict | None) -> set[str]:
    """The parts the mark says the origin did not give."""
    return {str(d.get("part")) for d in (entry or {}).get("lacks") or [] if d.get("part")}


def gaps(entry: dict | None) -> list[dict]:
    """09 §9.5 `origin_gaps` for the record: `{"part", "why": "absent"}` per
    part missing, in the parts' byte order (the form app/rage/figures.py
    writes)."""
    return [{"part": p, "why": "absent"} for p in sorted(lacking(entry), key=lambda s: s.encode("utf-8"))]
