"""WHICH RECORD AN OAI-PMH HARVEST HOLDS, AND WHERE (app/acquire/oai_pmh.py).

One SQLite file under the corpus, `oai/ledger.sqlite`: for each format, each
record's identifier, its datestamp and the file that brought its newest
version; the records the origin says are gone; and, while one runs, a walk of
the origin's whole identifier list. It is derived from the harvested files and
made again from them where it is lost. On disk, not in memory: Internet
Culturale lists 1,278,645 records in each of two formats.
"""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Iterator

from .spec import TransferAborted

ROOT = "oai"
LEDGER = f"{ROOT}/ledger.sqlite"
#: a walk left unfinished longer than this describes another day's list
WALK_STALE_S = 2 * 86400.0


@dataclass(frozen=True)
class Head:
    """A record's header."""
    identifier: str
    datestamp: str
    deleted: bool = False


_SCHEMA = """
CREATE TABLE IF NOT EXISTS files(n INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, records INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS heads(prefix TEXT, id TEXT, datestamp TEXT NOT NULL, file INTEGER NOT NULL,
  PRIMARY KEY(prefix, id)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS gone(id TEXT PRIMARY KEY, at TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS walk(prefix TEXT, id TEXT, PRIMARY KEY(prefix, id)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS walk_pages(prefix TEXT, start INTEGER, PRIMARY KEY(prefix, start)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS walk_begun(one INTEGER PRIMARY KEY CHECK(one=1), at REAL NOT NULL, totals TEXT NOT NULL);
"""


class Ledger:
    """Which record is held, at which datestamp, in which file, for each
    format; and a walk of the origin's list while it runs."""

    def __init__(self, corpus: Path) -> None:
        self.corpus = Path(corpus)
        self.path = self.corpus / LEDGER

    @contextmanager
    def _open(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path, timeout=60, isolation_level=None)
        try:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA synchronous=NORMAL")
            con.executescript(_SCHEMA)
            if write:
                con.execute("BEGIN IMMEDIATE")
            yield con
            if con.in_transaction:
                con.execute("COMMIT")
        except BaseException:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()

    def record(self, prefix: str, rel: str, heads: Iterable[Head]) -> None:
        """The file `rel` brought `heads`. The newest datestamp of a record wins."""
        heads = list(heads)
        with self._open(write=True) as con:
            con.execute("INSERT INTO files(path, records) VALUES(?,?) "
                        "ON CONFLICT(path) DO UPDATE SET records=excluded.records", (rel, len(heads)))
            n = con.execute("SELECT n FROM files WHERE path=?", (rel,)).fetchone()[0]
            con.executemany(
                "INSERT INTO heads(prefix, id, datestamp, file) VALUES(?,?,?,?) ON CONFLICT(prefix, id) "
                "DO UPDATE SET datestamp=excluded.datestamp, file=excluded.file "
                "WHERE excluded.datestamp >= heads.datestamp",
                [(prefix, h.identifier, h.datestamp, n) for h in heads if not h.deleted])
            con.executemany("DELETE FROM gone WHERE id=?", [(h.identifier,) for h in heads if not h.deleted])
            con.executemany("INSERT OR REPLACE INTO gone(id, at) VALUES(?,?)",
                            [(h.identifier, h.datestamp) for h in heads if h.deleted])

    def holds(self, prefix: str, heads: Iterable[Head]) -> bool:
        """Whether every one of `heads` is held at its datestamp or a later one."""
        with self._open() as con:
            for h in heads:
                r = con.execute("SELECT datestamp FROM heads WHERE prefix=? AND id=?",
                                (prefix, h.identifier)).fetchone()
                if h.deleted or r is None or r[0] < h.datestamp:
                    return False
        return True

    def lacks(self, prefix: str, ids: Iterable[str]) -> list[str]:
        """Those of `ids` not held as `prefix`, in their order."""
        with self._open() as con:
            return [i for i in ids if con.execute("SELECT 1 FROM heads WHERE prefix=? AND id=?",
                                                  (prefix, i)).fetchone() is None]

    def unread(self) -> list[tuple[str, str, str]]:
        """The files on disk the ledger does not name — a stop between a page's
        landing and its row, or a ledger lost: (path, format, the verb that
        brought it)."""
        with self._open() as con:
            known = {r[0] for r in con.execute("SELECT path FROM files")}
        out = []
        for p in sorted((self.corpus / ROOT).glob("*/*/**/*.xml.zst")):
            rel = p.relative_to(self.corpus).as_posix()
            if rel not in known:
                parts = rel.split("/")
                out.append((rel, parts[2], "GetRecord" if parts[3] == "record" else "ListRecords"))
        return out

    def counts(self, prefixes: Iterable[str]) -> dict[str, int]:
        """The records held of each format, those gone from the origin left out."""
        with self._open() as con:
            return {p: con.execute("SELECT count(*) FROM heads h WHERE prefix=? AND NOT EXISTS "
                                   "(SELECT 1 FROM gone g WHERE g.id=h.id)", (p,)).fetchone()[0]
                    for p in prefixes}

    def only_in(self, prefix: str, other: str) -> int:
        with self._open() as con:
            return con.execute(
                "SELECT count(*) FROM heads h WHERE prefix=? AND NOT EXISTS (SELECT 1 FROM gone g WHERE "
                "g.id=h.id) AND NOT EXISTS (SELECT 1 FROM heads o WHERE o.prefix=? AND o.id=h.id)",
                (prefix, other)).fetchone()[0]

    # -- a walk of the origin's identifiers

    def walk_begin(self, totals: Callable[[], dict[str, int]]) -> dict[str, int]:
        """The totals of the walk in progress, begun now where none is or the
        one there is stale."""
        with self._open() as con:
            r = con.execute("SELECT at, totals FROM walk_begun").fetchone()
        if r is not None and 0 <= time.time() - r[0] < WALK_STALE_S:
            return json.loads(r[1])
        t = totals()
        self.walk_end()
        with self._open(write=True) as con:
            con.execute("INSERT INTO walk_begun(one, at, totals) VALUES(1,?,?)", (time.time(), json.dumps(t)))
        return t

    def walk_end(self) -> None:
        with self._open(write=True) as con:
            for t in ("walk", "walk_pages", "walk_begun"):
                con.execute(f"DELETE FROM {t}")

    def walked(self, prefix: str) -> set[int]:
        with self._open() as con:
            return {r[0] for r in con.execute("SELECT start FROM walk_pages WHERE prefix=?", (prefix,))}

    def walk_add(self, prefix: str, start: int | None, ids: Iterable[str]) -> None:
        with self._open(write=True) as con:
            con.executemany("INSERT OR IGNORE INTO walk(prefix, id) VALUES(?,?)", [(prefix, i) for i in ids])
            if start is not None:
                con.execute("INSERT OR IGNORE INTO walk_pages(prefix, start) VALUES(?,?)", (prefix, start))

    def missing(self, prefix: str, walked: str) -> list[str]:
        """What the origin lists (the walk of `walked`) and is not held as `prefix`."""
        with self._open() as con:
            return [r[0] for r in con.execute(
                "SELECT w.id FROM walk w WHERE w.prefix=? AND NOT EXISTS (SELECT 1 FROM heads h WHERE "
                "h.prefix=? AND h.id=w.id) ORDER BY w.id", (walked, prefix))]

    def unlisted(self, prefix: str, walked: str) -> list[str]:
        """What is held as `prefix`, not known gone, and was not on the walk."""
        with self._open() as con:
            return [r[0] for r in con.execute(
                "SELECT h.id FROM heads h WHERE h.prefix=? AND NOT EXISTS (SELECT 1 FROM walk w WHERE "
                "w.prefix=? AND w.id=h.id) AND NOT EXISTS (SELECT 1 FROM gone g WHERE g.id=h.id) ORDER BY h.id",
                (prefix, walked))]

    def gone(self, identifier: str, at: str) -> None:
        with self._open(write=True) as con:
            con.execute("INSERT OR REPLACE INTO gone(id, at) VALUES(?,?)", (identifier, at))


def budget_stop() -> None:
    """Raise where the pass was asked to stop: for work that moves no bytes."""
    from ..transfer.manager import current_handle
    stop = getattr(current_handle(), "stop", None)
    if stop is not None and stop.is_set():
        raise TransferAborted("stopped between two units")
