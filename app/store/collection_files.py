"""What lies under `collections/<name>/`: the table, and the walk that holds
a folder to it (app/collection_files.toml; docs/07 §7.8;
docs/notes/architecture-layout.md §5.1).

    rows()                  the table
    row_for("state/x.json") the row that claims a path, or None
    at(folder, "state/x.json")  the path, refused where no row claims it
    walk(folder)            every path under a collection's folder with its row
    unclaimed(folder)       the paths no row claims
    misnamed(folder, ids)   the files holding an id their row does not name
    pointing(folder, root)  the links and files naming a place outside the folder

READ-ONLY. A link at a row's path IS that row's thing (`origin`, `lance`
and `state/bundles` may each be one, 07 §7.8) and what it points to is not
walked. `shard` is the one link followed: the SHARD lies where SHARD_ROOT
puts it, and its files are this collection's wherever they lie.

NOTHING HERE DECIDES ANYTHING: it is the store's statement of what a
collection's folder holds, and the check that the statement is whole. What a
change of id does with a row (`id_change`) is read by app/hold/change.py,
the one answer the verbs that change an id ask (stage 4).

    python -m app.collection_files <folder> [...]     what no row claims

THE STANDARD ALTERNATIVE (CLAUDE.md, "do not reinvent the wheel"): a
manifest of a tree is what mtree(8) and BagIt (RFC 8493) are for. Both list
the files a tree HOLDS, with their digests; this lists the KINDS a tree may
hold and who owns each, before any file exists, which neither states.
Adopting BagIt would pay where a collection's folder is handed to another
system whole; the SHARD already has its own manifest, the snapshot (09 §9.4).
"""
from __future__ import annotations

import os
import re
import sys
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Iterator

from .. import APP_DIR

TABLE = APP_DIR / "collection_files.toml"
KINDS = ("copy", "origin", "state", "vectors", "derived", "journal", "lock", "log", "aside")
NAMES = ("id", "space")
#: what a change of the collection's id in place does with a row that names it
ID_CHANGES = ("rewrite", "rekey", "resign", "keep", "retire", "refuse", "past", "unknown")
#: where a row's thing may lie, or what it may name, OUTSIDE the collection's
#: folder (stage 4, architecture-layout.md §5.2): "placed" — the collection's
#: own, put under another root by a link (07 §7.8); "another" — ANOTHER
#: collection's, read where it lies
ELSEWHERE = ("placed", "another")
#: SQLite's companions of a database file: where the database is a row's, they are.
COMPANIONS = ("-wal", "-shm")
#: a file larger than this is not read for an id (a part, a table, a container)
READ_UP_TO = 1 << 20


@dataclass(frozen=True)
class Row:
    path: str
    what: str
    writer: str
    kind: str
    names: tuple[str, ...]
    spec: str | None
    #: on a row that names the id: what a change of the id in place does with
    #: it (`ID_CHANGES`), and why — read by app/hold/change.py
    id_change: str | None = None
    id_change_why: str | None = None
    #: on a row that names the space, where a change of the SPACE does
    #: otherwise than the id's word says (`ID_CHANGES`), and why
    space_change: str | None = None
    space_change_why: str | None = None
    elsewhere: str | None = None
    elsewhere_why: str | None = None

    @property
    def whole(self) -> bool:
        """Does it claim a folder and what is in it?"""
        return self.path.endswith("/")

    @property
    def regex(self) -> re.Pattern[str]:
        return _regex(self.path)


@lru_cache(maxsize=None)
def _regex(path: str) -> re.Pattern[str]:
    body = "".join("[^/]+" if piece.startswith("<") else re.escape(piece)
                   for piece in re.split(r"(<[^>]+>)", path.rstrip("/")))
    return re.compile(body + ("(?:/.*)?" if path.endswith("/") else ""))


@lru_cache(maxsize=None)
def rows() -> tuple[Row, ...]:
    data = tomllib.loads(TABLE.read_text(encoding="utf-8"))
    return tuple(Row(path=r["path"], what=r["what"], writer=r["writer"], kind=r["kind"],
                     names=tuple(r["names"]), spec=r.get("spec"), id_change=r.get("id_change"),
                     id_change_why=r.get("id_change_why"), space_change=r.get("space_change"),
                     space_change_why=r.get("space_change_why"), elsewhere=r.get("elsewhere"),
                     elsewhere_why=r.get("elsewhere_why")) for r in data["file"])


def row_for(rel: str) -> Row | None:
    """The row that claims `rel` (relative to the collection's folder, `/`
    between its pieces): the longest of those whose path it is or is under.
    A SQLite companion is its database's."""
    rel = rel.strip("/")
    for tail in COMPANIONS:
        if rel.endswith(tail) and row_for(rel[:-len(tail)]) is not None:
            rel = rel[:-len(tail)]
            break
    best = None
    for r in rows():
        if r.regex.fullmatch(rel) and (best is None or len(r.path) > len(best.path)):
            best = r
    return best


def at(folder: Path | str, rel: str) -> Path:
    """`folder/rel`, for a path a row claims: how NEW code names a file of a
    collection, so that what it writes has its row before it has a caller.
    A path no row claims is refused by name. (The 311 places that join
    `"state" / …` by hand today are counted in tests/test_collection_files.py;
    the count only goes down.)"""
    if row_for(rel) is None:
        raise KeyError(f"{rel}: no row of app/collection_files.toml claims it — a file of a collection "
                       f"gets its row first")
    return Path(folder) / rel


@lru_cache(maxsize=None)
def _leads_to_a_row(rel: str) -> bool:
    """Is `rel` a folder some row lies under (`state`, `shard`), claimed by none itself?"""
    pieces = rel.strip("/").split("/")
    for r in rows():
        theirs = r.path.rstrip("/").split("/")
        if len(theirs) > len(pieces) and all(_regex(t).fullmatch(p) for t, p in zip(theirs, pieces)):
            return True
    return False


@lru_cache(maxsize=None)
def _rows_below(path: str) -> bool:
    """Does a longer row lie inside this whole-folder row?"""
    return any(r.path != path and r.path.startswith(path) for r in rows())


def walk(folder: Path | str) -> Iterator[tuple[str, Row | None]]:
    """Every path under a collection's folder with the row that claims it,
    None where none does. A folder a row claims whole is one answer — it is
    entered only where a longer row lies inside it — and a folder no row
    claims or leads to is one answer too, never its contents one by one."""
    folder = Path(folder)

    def visit(d: Path, at: str) -> Iterator[tuple[str, Row | None]]:
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except OSError:
            return
        for e in entries:
            rel = f"{at}/{e.name}" if at else e.name
            row = row_for(rel)
            if row is None and e.is_symlink() and _leads_to_a_row(rel):
                yield from visit(Path(e.path), rel)     # `shard`, placed elsewhere
            elif e.is_dir(follow_symlinks=False):
                if row is not None and row.whole:
                    yield rel + "/", row
                    if _rows_below(row.path):
                        for sub, got in visit(Path(e.path), rel):
                            if got is not row:
                                yield sub, got
                elif _leads_to_a_row(rel):
                    yield from visit(Path(e.path), rel)
                else:
                    yield rel + "/", None
            else:
                yield rel, row
    yield from visit(folder, "")


def unclaimed(folder: Path | str) -> list[str]:
    return [rel for rel, row in walk(folder) if row is None]


def _holds(path: Path, needles: dict[str, tuple[str, ...]]) -> set[str]:
    """Which identities the file's name or bytes hold."""
    found = {which for which, hexes in needles.items() if any(h[:16] in path.name for h in hexes)}
    try:
        if path.is_file() and not path.is_symlink() and path.stat().st_size <= READ_UP_TO:
            data = path.read_bytes()
            found |= {which for which, hexes in needles.items() if any(h.encode() in data for h in hexes)}
    except OSError:
        pass
    return found


def misnamed(folder: Path | str, ids: dict[str, str | None], *, files_per_row: int = 64) -> list[tuple[str, str]]:
    """(path, identity) for every file under `folder` that holds the
    collection's id or its space's — in its name or in its bytes — in a row
    that does not say so. `ids` is `{"id": collection_id, "space": space_id}`.
    Small files only, and at most `files_per_row` of a folder a row claims
    whole: this is a check of the TABLE, not of a collection."""
    folder = Path(folder)
    needles = {w: (v.split(":", 1)[-1],) for w, v in ids.items() if w in NAMES and v}
    out: list[tuple[str, str]] = []

    def judge(path: Path, rel: str, row: Row) -> None:
        for which in sorted(_holds(path, needles) - set(row.names)):
            out.append((rel, which))

    for rel, row in walk(folder):
        if row is None:
            continue
        here = folder / rel.rstrip("/")
        if here.is_symlink():
            continue
        if not rel.endswith("/"):
            judge(here, rel, row)
            continue
        seen = 0
        for dirpath, dirnames, filenames in os.walk(here, followlinks=False):
            base = Path(dirpath)
            for name in sorted(dirnames) + sorted(filenames):
                sub = f"{rel}{(base / name).relative_to(here).as_posix()}"
                if row_for(sub) is not row:
                    continue                      # a longer row's: walk() gives it
                judge(base / name, sub, row)
                seen += 1
            if seen >= files_per_row:
                break
    return out


def _strings(value) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def _inside(path: Path, top: Path) -> bool:
    try:
        path.relative_to(top)
        return True
    except ValueError:
        return False


def pointing(folder: Path | str, root: Path | str | None = None) -> list[tuple[str, str]]:
    """(path, the place it names) for everything under `folder` that names a
    place OUTSIDE it: a LINK at a row's path, wherever it leads, and a small
    JSON file one of whose strings is a path that exists — absolute, or from
    `root` (the collections root: `<sister>/index`) — inside ANOTHER
    collection's folder under the same root. `shard`, the one link followed
    (07 §7.8), is not one.

    CHECKED ONE WAY, as `names` is: a file found naming such a place must be
    in a row that says `elsewhere`. What a row that says so must do is
    app/hold/change.py's (`claims`): what a collection reads elsewhere is
    there. SQLite files are not read here: a manifest's paths are its row's
    to state."""
    import json
    folder = Path(folder)
    root = Path(root) if root is not None else folder.parent
    here, top = Path(os.path.realpath(folder)), Path(os.path.realpath(root))
    out: list[tuple[str, str]] = []
    for rel, row in walk(folder):
        if row is None:
            continue
        p = folder / rel.rstrip("/")
        if p.is_symlink():
            target = Path(os.path.realpath(p))
            if not _inside(target, here):
                out.append((rel, str(target)))
            continue
        if rel.endswith("/") or p.suffix != ".json":
            continue
        try:
            if p.stat().st_size > READ_UP_TO:
                continue
            body = json.loads(p.read_bytes())
        except (OSError, ValueError):
            continue
        for text in _strings(body):
            if "/" not in text or len(text) > 4096 or "\n" in text or "://" in text:
                continue
            cand = Path(text) if text.startswith("/") else root / text
            try:
                there = cand.exists()
            except OSError:
                there = False
            # ANOTHER COLLECTION'S folder, under the same root: a place a
            # remake of either moves or removes. Any other path that happens
            # to exist (`/`, an engine's binary) is no data of a collection
            real = Path(os.path.realpath(cand)) if there else None
            if real is not None and real != top and _inside(real, top) and not _inside(real, here):
                out.append((rel, text))
                break
    return out


def main(argv: list[str] | None = None) -> int:
    folders = (sys.argv[1:] if argv is None else argv)
    if not folders:
        print("usage: python -m app.collection_files <collection folder> [...]", file=sys.stderr)
        return 2
    bad = 0
    for folder in folders:
        loose = unclaimed(folder)
        bad += len(loose)
        print(f"{folder}: {len(loose)} path(s) no row of app/collection_files.toml claims")
        for rel in loose:
            print(f"  {rel}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
