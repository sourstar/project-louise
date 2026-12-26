"""Which two pages hold a record's `mag` and `pico`: the harvest's ledger
(app/acquire/oai_ledger.py), read.

The two formats are two harvests, each page of 100 records on its own; the
same place in both lists holds the same records until the catalogue changes
between the two requests. So the pages are never matched by place: the ledger
says, for each identifier, the file that brought its newest version of each
format.

A RUN'S LATER FILES COUNT ONCE THE RUN IS COMPLETE. The first harvest's pages
are read as they land. What came after (an update's pages, the tail that
catches up what changed meanwhile, a record asked for by name) replaces a
record already held, one format before the other: read halfway, a record would
be its new `mag` with its old `pico`. Those files wait for `complete.json`,
which is written when both formats are whole.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from app.acquire.oai_ledger import LEDGER, ROOT

FORMATS = ("mag", "pico")


@dataclass(frozen=True)
class Place:
    """A record and the files its two formats are read from, by number."""
    identifier: str
    mag: int
    pico: int


class Places:
    """The ledger as it stood when this was opened: a file recorded later is
    the next scan's, so what one scan reads is one state. No transaction is
    held between two questions: a scan can take an hour, and the harvest
    writes meanwhile."""

    def __init__(self, corpus: Path) -> None:
        self.corpus = Path(corpus)
        self._con = sqlite3.connect(f"file:{self.corpus / LEDGER}?mode=ro", uri=True, timeout=60,
                                    check_same_thread=False)
        self._path: dict[int, str] = dict(self._con.execute("SELECT n, path FROM files"))
        self._runs: dict[str, tuple[bool, bool]] = {}
        #: what a scan reads, (format, file number): each page beside the one of
        #: its place in the other format, which mostly holds the same records,
        #: so a stopped scan has whole records behind it
        self.files = [(p, n) for _place, p, n in sorted(
            (rel.split("/")[:2] + rel.split("/")[3:], p, n) for n, rel in self._path.items() for p in FORMATS
            if self._read_now(rel, p))]
        self._known = {n for _p, n in self.files}

    def close(self) -> None:
        self._con.close()

    def _read_now(self, rel: str, prefix: str) -> bool:
        parts = rel.split("/")                     # oai/<run>/<format>/[tail/<day>/ | record/]<name>
        if len(parts) < 4 or parts[2] != prefix:
            return False
        first, complete = self._run(parts[1])
        return complete or (first and len(parts) == 4)

    def _run(self, name: str) -> tuple[bool, bool]:
        """(the first harvest, complete)."""
        if name not in self._runs:
            at = self.corpus / ROOT / name
            try:
                since = json.loads((at / "run.json").read_bytes()).get("since")
            except FileNotFoundError:
                since = None
            self._runs[name] = (since is None, (at / "complete.json").is_file())
        return self._runs[name]

    def path(self, n: int) -> Path:
        return self.corpus / self._path[n]

    def of(self, prefix: str, n: int, identifiers: Iterable[str]) -> Iterator[tuple[str, Place | None]]:
        """Each of `identifiers` whose newest `prefix` is in file `n`, with
        its place; None where the other format is not here yet."""
        other = FORMATS[1 - FORMATS.index(prefix)]
        for ident in identifiers:
            at = dict(self._con.execute("SELECT prefix, file FROM heads WHERE prefix IN (?,?) AND id=?",
                                        (*FORMATS, ident)))
            if at.get(prefix) != n:
                continue                           # a later file brought it again
            if at.get(other) not in self._known:
                yield ident, None
            else:
                yield ident, Place(ident, at["mag"], at["pico"])

    def gone(self) -> dict[str, str]:
        """What the origin said does not exist any more: identifier -> when."""
        return dict(self._con.execute("SELECT id, at FROM gone"))


def find(corpus: Path, identifier: str) -> tuple[Path, Path] | None:
    """The files of one record's `mag` and `pico`, or None where either is
    not held."""
    if not (Path(corpus) / LEDGER).is_file():
        return None
    with closing(sqlite3.connect(f"file:{Path(corpus) / LEDGER}?mode=ro", uri=True, timeout=60)) as con:
        at = dict(con.execute("SELECT h.prefix, f.path FROM heads h JOIN files f ON f.n=h.file "
                              "WHERE h.prefix IN (?,?) AND h.id=?", (*FORMATS, identifier)))
    if set(at) != set(FORMATS):
        return None
    return Path(corpus) / at["mag"], Path(corpus) / at["pico"]
