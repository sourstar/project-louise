"""A step-sister's READ SET (03 §3.2 `read-gate`; 09 §9.3 `step_of.method.set`).

The figures the read gate reads before any record is written: 16 fixed
public-domain figures of the Met's Open Access, one per department where one
was found (the seal, the helmet, the textile, the painting, the photograph,
the poster with its text …), in the platform image beside `calibration/`:

    describe/figures.jsonl          one line per figure, in gate order:
                                    {"i", "sha256", "source", "classification", "url"}
    describe/figures/<sha256>.jpg   the figure's bytes, as the Met served them

The set's id is `H(bytes of figures.jsonl)`, as a calibration set's is the
hash of its file (09 §9.12), and it names every figure by sha256, so the id
pins the bytes. Picked 2026-11-29 through the Met's API: per department, the
first public-domain object with a web-size image that `/v1.1/search` lists
(the v1 search answers 410 since; the acquisition lists `/v1/objects` and is
untouched). A figure missing or not its sha256 is refused: a gate measured on
another picture would pass and mean nothing.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

#: where the set lives in the platform image (Dockerfile `COPY describe`)
SETS_DIR = Path(__file__).resolve().parent.parent.parent / "describe"
#: the one set today
NAME = "figures"
#: 03 §3.2: the read set is 16 figures
SIZE = 16


class ReadSetError(Exception):
    """The read set is not what this platform build carries."""


def path_for(name: str = NAME, root: Path | None = None) -> Path:
    return Path(root or SETS_DIR) / f"{name}.jsonl"


def set_id(name: str = NAME, root: Path | None = None) -> str:
    return "sha256:" + hashlib.sha256(path_for(name, root).read_bytes()).hexdigest()


def load(want: str | None = None, name: str = NAME, root: Path | None = None
         ) -> list[tuple[str, bytes]]:
    """The set's figures `(sha256, bytes)` in gate order, each verified; the
    set's id checked against `want` (the Codex's `step_of.method.set`)."""
    base = Path(root or SETS_DIR)
    listing = path_for(name, base)
    try:
        data = listing.read_bytes()
    except OSError as e:
        raise ReadSetError(f"this platform build carries no read set {listing.name}: {e}") from e
    got = "sha256:" + hashlib.sha256(data).hexdigest()
    if want is not None and got != want:
        raise ReadSetError(f"the Codex names read set {want}; this platform build carries {got}")
    rows = [json.loads(line) for line in data.decode("utf-8").splitlines() if line.strip()]
    if len(rows) != SIZE or [r.get("i") for r in rows] != list(range(SIZE)):
        raise ReadSetError(f"a read set is {SIZE} figures numbered 0…{SIZE - 1}; {listing.name} has {len(rows)}")
    out = []
    for r in rows:
        sha = r.get("sha256")
        f = base / name / f"{sha}.jpg"
        try:
            b = f.read_bytes()
        except OSError as e:
            raise ReadSetError(f"read set figure {r['i']} ({sha}) is missing: {e}") from e
        if hashlib.sha256(b).hexdigest() != sha:
            raise ReadSetError(f"read set figure {r['i']} is not {sha}")
        out.append((sha, b))
    if len({s for s, _ in out}) != SIZE:
        raise ReadSetError("a read set names each figure once")
    return out
