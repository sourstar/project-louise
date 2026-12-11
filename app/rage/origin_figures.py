"""ORIGIN-ONLY FIGURES held on this node (04 §4.4, 09 §9.3 version 15;
docs/notes/origin-only-content.md §3; operator, 2026-12-11: "contents that
can be downloaded from the source but not re-shared. Locally it works like a
regular collection").

A collection whose Codex marks figures origin-only writes `figures: []` on
every record line (09 §9.5); the origin's own image list stays in the
record's `extra`, and the plugin reads it back as `origin_figures(record)`:
one `OriginFigure` a picture, in the origin's order. A node that chose to
hold the pictures (the grow choice, `hold records fetch --figures`) fetches
them from the origin itself into THIS store, in the collection's own folder:

    <collection>/state/origin/figures/ledger.sqlite      one row a picture
    <collection>/state/origin/figures/<aa>/<sha256 hex>  its bytes

UNDER state/, NEVER UNDER LOUISE_CACHE_DIR: fetched content, not derived
data (invariant 6) — making it again costs the origin's rate limit, not a
render. The folder moves with the collection in every state, shelved and
boxed included (app/shelf.py copies the folder; `shelf.prune` removes
derived indexes only), and no peer path names it (04 §4.4: never a member).

THE LEDGER, one row a picture, keyed by its URL: sha256, bytes, media_type,
fetched_at, lastmod; and one `refused` row a picture the origin answered and
this node does not hold (not served, over the terms' size, not a picture),
with why. The origin's `lastmod` decides WHEN to look again; the
sha256 decides WHETHER the picture changed (CLAUDE.md: "a file's change is
judged by its content"). The bytes are stored by their sha256, so a picture
two records name is held once, and every read verifies them against it.

`figures_of(collection, record)` is THE resolution every figure reader asks
(display, the preview, the describer, the `figures` check): for a carried
collection the record's `figures` and its container; for an origin-only
one the plugin's list joined to this ledger.

Standardised alternative, not adopted: a content-addressed store with a
manifest such as OCI's image layout (a blob directory by digest and an
index). It would pay if pictures had to travel between this node's own
volumes as a unit; one SQLite table and a digest-named file each is the
same shape at the scale of one collection (CLAUDE.md, "do not reinvent").
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

#: the store's folder, relative to the collection's own folder
DIR = Path("state") / "origin" / "figures"
LEDGER = "ledger.sqlite"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS pictures (
    url        TEXT PRIMARY KEY,
    sha256     TEXT NOT NULL,
    bytes      INTEGER NOT NULL,
    media_type TEXT NOT NULL,
    fetched_at INTEGER NOT NULL,
    lastmod    TEXT
);
CREATE INDEX IF NOT EXISTS idx_pictures_sha256 ON pictures(sha256);
CREATE TABLE IF NOT EXISTS refused (
    url        TEXT PRIMARY KEY,
    reason     TEXT NOT NULL,
    at         INTEGER NOT NULL,
    lastmod    TEXT
);
"""


class OriginFigureError(Exception):
    """A held picture whose bytes are not the ones its ledger row names."""


@dataclass(frozen=True)
class OriginFigure:
    """One picture the origin names for a record, read from the record's own
    `extra` by its plugin (`origin_figures`): its place among the record's
    pictures, its URL, its credit as the origin states it, and whether the
    plugin's written list of admitted credits admits it (default deny; 04
    §4.4: never ADAGP, never another museum's, never an unknown credit)."""
    seq: int
    url: str
    credit: str
    admitted: bool
    #: what the origin calls this rendition ("image", "thumbnail"), or ""
    role: str = ""


@dataclass(frozen=True)
class Held:
    """A ledger row."""
    url: str
    sha256: str
    bytes: int
    media_type: str
    fetched_at: int
    lastmod: str | None


def store_dir(root: Path, name: str) -> Path:
    return Path(root) / name / DIR


def path_of(root: Path, name: str, sha256: str) -> Path:
    h = bare(sha256)
    return store_dir(root, name) / h[:2] / h


def bare(sha256: str) -> str:
    h = str(sha256).removeprefix("sha256:")
    if len(h) != 64 or any(c not in "0123456789abcdef" for c in h):
        raise OriginFigureError(f"not a sha256: {str(sha256)[:20]!r}")
    return h


def _connect(root: Path, name: str, *, write: bool) -> sqlite3.Connection | None:
    d = store_dir(root, name)
    path = d / LEDGER
    if not write and not path.is_file():
        return None
    d.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=60, isolation_level=None)
    if write:
        from app import db
        db.wal(con)                   # invariant 6: every write-open of state sets WAL
        con.executescript(_SCHEMA)
    return con


def held(root: Path, name: str, urls: list[str] | None = None) -> dict[str, Held]:
    """The ledger's rows, by URL — of `urls` alone when given."""
    con = _connect(root, name, write=False)
    if con is None:
        return {}
    try:
        if urls is None:
            rows = con.execute("SELECT url, sha256, bytes, media_type, fetched_at, lastmod FROM pictures")
            return {r[0]: Held(*r) for r in rows}
        out: dict[str, Held] = {}
        for u in dict.fromkeys(urls):
            r = con.execute("SELECT url, sha256, bytes, media_type, fetched_at, lastmod FROM pictures "
                            "WHERE url=?", (u,)).fetchone()
            if r is not None:
                out[u] = Held(*r)
        return out
    except sqlite3.OperationalError:
        return {}                       # a ledger with no table yet: nothing held
    finally:
        con.close()


class Reader:
    """The ledger read ONE PICTURE AT A TIME, on one connection (Architecture's
    B2 on 4c: the whole ledger loaded per slice was +612 MiB RSS at 1 M rows,
    642 B a row, in the worker's main process). Each lookup is a primary-key
    read; `named()` remembers the URLs a whole walk met in a TEMP table on
    disk (`temp_store = FILE`), so `unnamed()` counts in SQL, never a
    million-entry set in memory. Use it as a context manager."""

    def __init__(self, root: Path, name: str) -> None:
        self._con = _connect(root, name, write=False)
        self._named = False
        if self._con is not None:
            self._con.execute("PRAGMA temp_store = FILE")
            self._con.execute("PRAGMA query_only = 1")     # the ledger is never written here

    def __enter__(self) -> "Reader":
        return self

    def __exit__(self, *exc) -> None:
        if self._con is not None:
            self._con.close()
            self._con = None

    def _one(self, sql: str, *args):
        if self._con is None:
            return None
        try:
            return self._con.execute(sql, args).fetchone()
        except sqlite3.OperationalError:
            return None                         # a ledger with no table yet: nothing there

    def count(self) -> int:
        r = self._one("SELECT count(*) FROM pictures")
        return int(r[0]) if r else 0

    def held(self, url: str) -> Held | None:
        r = self._one("SELECT url, sha256, bytes, media_type, fetched_at, lastmod FROM pictures WHERE url=?", url)
        return Held(*r) if r else None

    def refused(self, url: str) -> tuple[str, str | None] | None:
        r = self._one("SELECT reason, lastmod FROM refused WHERE url=?", url)
        return (r[0], r[1]) if r else None

    def state(self, url: str, origin_hash: str | None) -> tuple[str, "Held | str | None"]:
        """THE ONE PREDICATE of a picture against its record's current
        `origin_hash` (Architecture's B4 on #1327), asked by the fetch
        (`figure_fetch.wanted`) and the describer alike:

          ("held", row)        a row fetched under this origin_hash;
          ("refused", reason)  refused under it: not asked again, not waited for;
          ("wanted", None)     neither — not fetched, or held under an older
                               notice (the fetch fetches it again).

        A row of an older notice is never "held": its bytes may not be the
        picture the record names now."""
        h = self.held(url)
        if h is not None and h.lastmod == origin_hash:
            return "held", h
        r = self.refused(url)
        if r is not None and r[1] == origin_hash:
            return "refused", r[0]
        return "wanted", None

    def top(self) -> int:
        """The newest rowid of `pictures`: read BEFORE a lookup it guards
        (B1 on #1327), so a row that lands between the two is above it."""
        r = self._one("SELECT coalesce(max(rowid), 0) FROM pictures")
        return int(r[0]) if r else 0

    def refused_top(self) -> int:
        r = self._one("SELECT coalesce(max(rowid), 0) FROM refused")
        return int(r[0]) if r else 0

    def refused_since(self, rowid: int) -> list[str]:
        """The URLs refused after `rowid` (a waiting picture the fetch refused
        meanwhile is not waited for any more: B3 on #1327)."""
        if self._con is None:
            return []
        try:
            return [r[0] for r in self._con.execute(
                "SELECT url FROM refused WHERE rowid > ? ORDER BY rowid", (int(rowid),))]
        except sqlite3.OperationalError:
            return []

    def landed_since(self, rowid: int) -> tuple[int, list[str]]:
        """The URLs whose rows landed after `rowid`, and the newest rowid:
        what a waiting list is matched against (Architecture's D3 on the
        describer: "a row landed for this URL", O(new rows), never the
        file's size and mtime). `(max rowid, [])` when nothing landed."""
        if self._con is None:
            return 0, []
        try:
            # the newest rowid FIRST (B1 on #1327): a row committed between the
            # two reads is above the top returned, so the next look finds it
            top = self._con.execute("SELECT coalesce(max(rowid), 0) FROM pictures").fetchone()[0]
            rows = self._con.execute("SELECT url FROM pictures WHERE rowid > ? AND rowid <= ? ORDER BY rowid",
                                     (int(rowid), int(top))).fetchall()
        except sqlite3.OperationalError:
            return 0, []
        return int(top), [r[0] for r in rows]

    def named(self, url: str) -> None:
        """A whole walk met `url`, admitted."""
        if self._con is None:
            return
        if not self._named:
            self._con.execute("PRAGMA query_only = 0")      # the TEMP table only; the ledger stays read
            self._con.execute("CREATE TEMP TABLE IF NOT EXISTS named (url TEXT PRIMARY KEY)")
            self._named = True
        self._con.execute("INSERT OR IGNORE INTO temp.named(url) VALUES (?)", (url,))

    def unnamed(self) -> tuple[int, int]:
        """(count, bytes) of the held pictures no `named` URL is."""
        if not self._named:
            r = self._one("SELECT count(*), coalesce(sum(bytes), 0) FROM pictures")
        else:
            r = self._one("SELECT count(*), coalesce(sum(bytes), 0) FROM pictures "
                          "WHERE url NOT IN (SELECT url FROM temp.named)")
        return (int(r[0]), int(r[1])) if r else (0, 0)


def record(root: Path, name: str, url: str, data: bytes, media_type: str, *,
           lastmod: str | None = None, now: int | None = None) -> Held:
    """One picture fetched: its bytes stored under their sha256 (written to a
    temporary file and renamed: whole or absent, invariant 2), THEN its row
    — so a row never names bytes that are not there."""
    sha = hashlib.sha256(data).hexdigest()
    p = path_of(root, name, sha)
    if _digest(p) != sha:
        p.parent.mkdir(parents=True, exist_ok=True)
        # each writer its own temporary name in the same directory, filled,
        # fsynced, then renamed: two writers of one picture never share a
        # file, and the name under the sha is whole or absent (invariant 2)
        fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=f".{sha[:12]}.", suffix=".tmp")
        try:
            os.fchmod(fd, 0o644)         # mkstemp makes 0600; a stored picture is 0644, as the ledger
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, p)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    row = Held(url, sha, len(data), media_type, int(time.time() if now is None else now), lastmod)
    con = _connect(root, name, write=True)
    assert con is not None
    try:
        con.execute("BEGIN IMMEDIATE")
        con.execute("DELETE FROM refused WHERE url=?", (url,))
        # invariant 2's delete-then-insert as ONE statement: REPLACE deletes the
        # url's row and inserts it, and the new row takes a rowid ABOVE the
        # newest — a DELETE then INSERT of the newest row reused its rowid, and
        # the describer's landing cursor (`Reader.landed_since`) never saw a
        # picture fetched again (Architecture's P4 on #1327)
        con.execute("INSERT OR REPLACE INTO pictures(url, sha256, bytes, media_type, fetched_at, lastmod) "
                    "VALUES (?, ?, ?, ?, ?, ?)", (row.url, row.sha256, row.bytes, row.media_type,
                                                  row.fetched_at, row.lastmod))
        con.execute("COMMIT")
    finally:
        con.close()
    return row


def refuse(root: Path, name: str, url: str, reason: str, *, lastmod: str | None = None,
           now: int | None = None) -> None:
    """A picture the origin answered and this node does not hold, and why
    (the origin does not serve it; over the size the terms allow; not a
    picture): not asked again while its `lastmod` is the same
    (app/rage/figure_fetch.py). Never a held picture's row."""
    con = _connect(root, name, write=True)
    assert con is not None
    try:
        con.execute("BEGIN IMMEDIATE")
        # one statement, a rowid above the newest (as `record`'s): the landing
        # cursor sees a picture refused again
        con.execute("INSERT OR REPLACE INTO refused(url, reason, at, lastmod) VALUES (?, ?, ?, ?)",
                    (url, reason, int(time.time() if now is None else now), lastmod))
        con.execute("COMMIT")
    finally:
        con.close()


def refused(root: Path, name: str) -> dict[str, tuple[str, str | None]]:
    """{url: (why, the lastmod it was refused under)}."""
    con = _connect(root, name, write=False)
    if con is None:
        return {}
    try:
        return {r[0]: (r[1], r[2]) for r in con.execute("SELECT url, reason, lastmod FROM refused")}
    except sqlite3.OperationalError:
        return {}
    finally:
        con.close()


def _digest(p: Path) -> str | None:
    """The sha256 of the file at `p`, streamed (`hashlib.file_digest`, never
    the whole file in memory); None where there is no such file."""
    try:
        with open(p, "rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return None


def read(root: Path, name: str, sha256: str) -> bytes:
    """A held picture's bytes, verified against the sha256 that names them
    (one read: the bytes returned are the bytes hashed)."""
    h = bare(sha256)
    data = path_of(root, name, h).read_bytes()
    if hashlib.sha256(data).hexdigest() != h:
        raise OriginFigureError(f"{name}: the picture stored as {h[:12]}… is not those bytes")
    return data


def check(root: Path, name: str, sha256: str) -> None:
    """A held picture's bytes hash to the sha256 that names them, streamed."""
    h = bare(sha256)
    got = _digest(path_of(root, name, h))
    if got is None:
        raise FileNotFoundError(f"{name}: no picture stored as {h[:12]}…")
    if got != h:
        raise OriginFigureError(f"{name}: the picture stored as {h[:12]}… is not those bytes")


def is_held_file(path: Path, want: str) -> bool:
    """Whether `path` is exactly where a collection's own store keeps the
    picture `want` (`path_of`), a regular file and no link: a path that only
    LOOKS like the store's is not one."""
    path = Path(path)
    try:
        h = bare(want)
        if len(path.parents) < 6 or path.is_symlink() or not path.is_file():
            return False
        col = path.parents[4]
        return path == path_of(col.parent, col.name, h)
    except OriginFigureError:
        return False


def verify(root: Path, name: str) -> tuple[int, list[str]]:
    """Every ledger row's bytes present and hashing to its sha256, by content
    (never by size and mtime): (rows checked, what failed)."""
    rows = held(root, name)
    failed = []
    for r in rows.values():
        try:
            check(root, name, r.sha256)
        except (OSError, OriginFigureError) as e:
            failed.append(f"{r.url}: {type(e).__name__}: {e}")
    return len(rows), failed


def files(root: Path, name: str) -> Iterator[Path]:
    """Every file of the store, the ledger included: what a state change
    keeps (docs/notes/origin-only-content.md §3)."""
    d = store_dir(root, name)
    if d.is_dir():
        yield from sorted(p for p in d.rglob("*") if p.is_file())


# -- THE resolution ------------------------------------------------------------

@dataclass(frozen=True)
class FigureOf:
    """One figure of a record as a reader sees it, whichever way it is held.
    `state`: "held" (its bytes are on this node), "not-held" (the collection
    carries it, this node has not fetched it), "not-carried" (a record named
    an image it does not carry), "not-fetched" (origin-only: admitted, this
    node has not fetched it from the origin), "not-admitted" (origin-only:
    its credit is outside the plugin's admitted list — never fetched; the
    reader is linked to the origin's page)."""
    seq: int
    sha256: str | None
    media_type: str | None
    bytes: int | None
    state: str
    url: str | None = None
    credit: str | None = None
    origin_only: bool = False
    #: what the origin calls this rendition ("image", "thumbnail"), "" where none
    role: str = ""


def origin_list(plugin, record: dict[str, Any]) -> list[OriginFigure]:
    """The plugin's reading of a record's own pictures; none where the plugin
    reads none."""
    fn = getattr(plugin, "origin_figures", None)
    return list(fn(record)) if fn is not None else []


def figures_of(collection, record: dict[str, Any], *, root: Path | None = None,
               container_held: set[str] | frozenset[str] | None = None,
               plugin=None, ledger: "Reader | None" = None) -> list[FigureOf]:
    """THE resolution of a record's figures (docs/notes/origin-only-content.md
    §3): every figure reader asks it. A carried collection: the record's
    `figures`, each held where `container_held` (the container's bare hashes)
    holds it. An origin-only one: the plugin's `origin_figures(record)` joined
    to this node's ledger."""
    from app.rage import origin_only as rage_origin_only
    codex = getattr(collection, "codex", collection)
    if not rage_origin_only.from_origin(codex):
        from app.hold import figures as fig
        have = container_held or set()
        out = []
        for i, e in enumerate(record.get("figures") or []):
            carried = e.get("carried", True)
            h = fig.bare(str(e["hash"]))
            out.append(FigureOf(seq=int(e.get("seq", i)), sha256=h, media_type=e.get("media_type"),
                                bytes=e.get("bytes"),
                                state="not-carried" if not carried else ("held" if h in have else "not-held")))
        return out
    if plugin is None:
        from app import collections as collections_mod
        plugin = collections_mod.PLUGIN_REGISTRY[codex.plugin]
    if root is None:
        from app import collections as collections_mod
        root = collections_mod.louise_root() / "collections"
    name = getattr(collection, "name", None)
    pictures = origin_list(plugin, record)
    if ledger is not None:                 # a walk's one connection (`Reader`)
        rows = {p.url: h for p in pictures if (h := ledger.held(p.url)) is not None}
    else:
        rows = held(root, name, [p.url for p in pictures]) if name else {}
    out = []
    for p in pictures:
        r = rows.get(p.url) if p.admitted else None
        out.append(FigureOf(seq=p.seq, sha256=r.sha256 if r else None, media_type=r.media_type if r else None,
                            bytes=r.bytes if r else None,
                            state="held" if r else ("not-fetched" if p.admitted else "not-admitted"),
                            url=p.url, credit=p.credit, origin_only=True, role=p.role))
    return out
