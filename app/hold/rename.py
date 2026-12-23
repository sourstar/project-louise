"""`hold collection rename <collection> <new-name>` — the same collection
under another local name (07 §7.3, §7.8; operator, 2026-10-13: the complete
Normattiva, created as `normattiva-1861`, becomes `normattiva`).

A name is this peer's own (07 §7.8): no Codex, record, chunk id or vector
holds it, so a rename recomputes nothing. What carries it, and moves:

1. `<root>/<old>/` — the SHARD link, the state, the text index, the vector
   table — renamed in place (one directory rename);
2. `<SHARDS_ROOT>/<old>`, when the SHARD link points there: renamed and
   relinked, so the one-mount-per-kind layout stays a folder per name;
3. `<ORIGINS_ROOT>/<old>`, likewise — UNLESS another held collection links
   the same folder (both Normattiva collections read /corpora/normattiva):
   then the origin stays where it is and only this collection's link moves
   with its directory;
4. the paths the manifest stores (`documents.path`, `fetch_files.local_path`)
   — absolute, under `<root>/<old>/` — rewritten to `<root>/<new>/` in
   windows of rowids, a transaction each, so discovery finds them where they
   are and rescans nothing. Every row is written: wikipedia (53 M rows,
   2026-12-16) took 44 min in ONE transaction, a 32 GB WAL on ssd3 and ~3x
   the table written (the WAL, then its checkpoint). Windows write as much
   but keep the WAL at one window and lose one window to a crash, and ran 28 %
   faster in cache (2 M rows, 6.3-6.8 s -> 4.7 s). Writing nothing would need
   paths stored relative to the collection's directory, a schema change;
5. the held file `collections/<old>.toml` → `<new>.toml`, LAST: until then
   the node holds the collection under its old name;
6. a per-collection pause (`node pause <old>`) moves with it, so a paused
   collection stays paused under its new name — and what the shelf's mover
   keeps by the name (`state/shelf/<old>.back`, `.said`: owed its way back
   online, its last word), so one still coming back stays so (2026-12-19);
7. the fast drive's derived caches (app/store/derived.py) keyed on a folder under
   anything that moved — wikidata's pack under its dump, pubmed's under its
   containers, a part cache under the SHARD tree — renamed to the new
   path's key. A cache is keyed on its origin's resolved path, so a moved
   origin would otherwise orphan it: wikidata's ~60 GB pack, hours from the
   bz2 (found 2026-10-27, before the re-creation's rename ran).

The caller holds the collection's write lock: a running node holds it, and
`node pause <old>` releases it (07 §7.7). The rename is ONE STEP
(app/hold/step.py): it refuses a refit or a pinned run left half done on
the collection, writes its plan to `state/rename.json` before the first
move, does its acts — each idempotent, each marked in the plan as it ends —
and is asked at the end what every such verb is asked. The plan is removed
only once the renamed collection is whole, so an interrupted rename, and
one that ended in words, is finished by running it again."""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from .codex import CodexError

MARKER = "rename.json"
#: the manifest's absolute paths, by table and column
PATH_COLUMNS = (("documents", "path"), ("fetch_files", "local_path"))


def _link_target(link: Path) -> Path | None:
    return Path(os.readlink(link)) if link.is_symlink() else None


def _origin_shared(root: Path, name: str, target: Path) -> list[str]:
    """Other held collections whose `origin` link points at `target`."""
    out = []
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        if d.name == name or not d.is_dir():
            continue
        t = _link_target(d / "origin")
        if t is not None and Path(os.path.normpath(t)) == Path(os.path.normpath(target)):
            out.append(d.name)
    return out


def cut_short_from(root: Path, name: str) -> str | None:
    """The name a rename CUT SHORT was moving the folder now at `name` from,
    by the plan still lying in it — or None. A collection is found by its
    folder, so once the folder has moved a caller that looks it up finds it
    under the new name with the rest of the rename not done: the manifest's
    paths, the pause, the collection file. Whoever began that rename finishes
    it: `rename(root, <this>, name)`."""
    from app.store import collection_files as cf
    marker = cf.at(Path(root) / name, f"state/{MARKER}")
    try:
        m = json.loads(marker.read_text(encoding="utf-8")) if marker.is_file() else None
    except (OSError, ValueError):
        return None
    return m.get("from") if isinstance(m, dict) and m.get("to") == name and m.get("from") != name else None


def moved_away(root: Path, name: str) -> str | None:
    """The name a rename CUT SHORT moved `name`'s folder to — the folder now
    there says so (`cut_short_from`) — or None. Until that rename is run
    again the collection is half under each name: its folder under the new
    one, its collection file (moved last), its pause and what else is kept
    by the name still under the old."""
    try:
        for d in sorted(Path(root).iterdir()):
            if d.name != name and d.is_dir() and cut_short_from(root, d.name) == name:
                return d.name
    except OSError:
        pass
    return None


def plan(root: Path, old: str, new: str) -> dict[str, Any]:
    """What a rename of `old` to `new` would move, refused before anything
    moves when the new name is taken or not a name."""
    from . import collection as col, deposit
    root = Path(root)
    col.check_name(new)
    if old == new:
        raise CodexError(f"rename: {old!r} is already its name")
    base, dest = root / old, root / new
    held_old, held_new = deposit.held_file(root, old), deposit.held_file(root, new)
    marker = dest / "state" / MARKER
    resuming = marker.is_file() and json.loads(marker.read_text(encoding="utf-8")).get("from") == old
    if not resuming:
        if not base.is_dir():
            raise CodexError(f"rename: {old!r} is not held under {root}")
        if dest.exists() or held_new.exists():
            raise CodexError(f"rename: {new!r} is taken here ({dest if dest.exists() else held_new}); "
                             f"a name holds one collection (07 §7.8)")
    src = dest if resuming and not base.exists() else base
    moves: dict[str, Any] = {"from": old, "to": new, "root": str(root),
                             "directory": [str(base), str(dest)],
                             "held_file": [str(held_old), str(held_new)]}
    shards = os.getenv("SHARDS_ROOT", "").strip()
    t = _link_target(src / col.SHARD_DIR)
    if shards and t is not None and t.name == old and Path(os.path.normpath(t.parent)) == \
            Path(os.path.normpath(shards)):
        moves["shard"] = [str(t), str(t.with_name(new))]
    bundles = os.getenv("BUNDLES_ROOT", "").strip()
    t = _link_target(src / "state" / col.BUNDLES_DIR)
    if bundles and t is not None and t.name == old and Path(os.path.normpath(t.parent)) == \
            Path(os.path.normpath(bundles)):
        moves["bundles"] = [str(t), str(t.with_name(new))]
    # the vector table built in the build area (app/store/vector_place.py): its
    # folder there follows the name, a folder per collection, as the SHARD's
    from app.store import vector_place
    if not resuming and vector_place.begun(base / "state"):
        raise CodexError(f"rename: a move of {old}'s vector table is begun (`hold vectors move`): finish "
                         f"it first, then rename")
    t = _link_target(src / vector_place.TABLE_DIR)
    if t is not None and (vector_place.in_area(t) or vector_place.in_hot_root(t)) and t.name == old:
        moves["lance"] = [str(t), str(t.with_name(new))]
    # SHELVED (app/hold/shelf.py): the folder is a link into the archive root, a
    # folder per name there too; a begun shelving is finished first
    from app.hold import shelf
    if shelf.begun(root, old):
        raise CodexError(f"rename: a move of {old}'s folder (shelving) is begun: finish it first, then rename")
    if base.is_symlink() and shelf.where(root, old) == shelf.ARCHIVE:
        t = Path(os.path.normpath(vector_place.physical(base)))
        if t.name == old:
            moves["archive"] = [str(t), str(t.with_name(new))]
    origins = os.getenv("ORIGINS_ROOT", "").strip()
    t = _link_target(src / "origin")
    if origins and t is not None and t.name == old and Path(os.path.normpath(t.parent)) == \
            Path(os.path.normpath(origins)):
        shared = _origin_shared(root, old, t)
        if shared:
            moves["origin_kept"] = {"folder": str(t), "also_linked_by": shared}
        else:
            moves["origin"] = [str(t), str(t.with_name(new))]
    clash = _clashes(moves)
    if clash:
        raise CodexError(
            "rename: " + "; ".join(f"both {a} and {b} exist" for a, b in clash) + " — a rename moves "
            "nothing over another, and every move is checked before the first, so nothing was changed. "
            "The second is usually what a forget kept under the name (its corpus, unless "
            "--with-corpus): move it aside, then rename")
    return moves


#: what `rename` moves with `_move`, in its order; the caches are not here:
#: one at both keys is kept, never a refusal (step 4b)
MOVED = ("archive", "shard", "origin", "bundles", "lance", "directory", "held_file")


def _there(p: Path) -> bool:
    return p.exists() or p.is_symlink()


def _clashes(moves: dict[str, Any]) -> list[tuple[Path, Path]]:
    """Every move whose source AND destination exist. Checked for all of
    them before the first moves: per move, a clash found at the origin
    (/corpora/wikipedia-articles, the old annotations' kept corpus) came after
    the SHARD folder had moved, and left the collection half renamed
    (München, 2026-12-16). A move already made (source gone) is no clash: a
    rerun finds it "already"."""
    out = []
    for kind in MOVED:
        if kind in moves:
            a, b = Path(moves[kind][0]), Path(moves[kind][1])
            if _there(a) and _there(b):
                out.append((a, b))
    return out


#: rows a path rewrite commits at a time (step 4 of the module docstring)
REWRITE_WINDOW = 500_000


def _rewrite_paths(manifest: Path, old_prefix: str, new_prefix: str, *,
                   window: int | None = None,
                   also: tuple[tuple[str, str], ...] = ()) -> dict[str, int]:
    """Every stored absolute path under `old_prefix` re-rooted under
    `new_prefix`, in windows of `window` rowids, each its own BEGIN IMMEDIATE
    transaction (the reader-then-writer rule). No rowid moves (invariant 6:
    an UPDATE renumbers nothing). Idempotent window by window: a rewritten
    path no longer holds `old_prefix`, so a rerun after a crash rewrites only
    what is left (the rename's marker reruns it).

    EVERY occurrence, not only the leading one: a locator may name several
    files — wikipedia's `<dump>::s::e|<page_props>::s::e` (parser 5) — and
    re-rooting the first alone left the page_props path under the old name:
    4,989 wikipedia documents errored in an hour after wikipedia-v8 became
    wikipedia (2026-10-30). `old_prefix` ends in "/", so a sibling whose
    name merely starts with the old one is never touched.

    `also`: (label, UPDATE … WHERE …) statements on `documents`, run on the
    SAME rowid window in the SAME transaction as its paths (each gets
    `AND rowid BETWEEN ? AND ?`), counted under their label. ONE WALK, NOT
    TWO (München, 2026-12-16: wikipedia-nemo's carry walked its 88 GB
    manifest once to re-root and again for the sister reset, ~50 min at
    31 MiB/s for a second read that changed almost nothing): the window's
    pages are read once, both writes land on them while they are hot."""
    counts: dict[str, int] = {}
    if not manifest.is_file():
        return counts
    con = sqlite3.connect(manifest, timeout=60, isolation_level=None)
    try:
        from app.store import db
        db.wal(con)                                     # invariant 6: a manifest is WAL
        tables = {r[0]: (r[1] or "") for r in
                  con.execute("SELECT name, sql FROM sqlite_master WHERE type='table'")}
        step = window or REWRITE_WINDOW
        for table, column in PATH_COLUMNS:
            if table not in tables:
                continue
            update = (f"UPDATE {table} SET {column} = replace({column}, ?, ?) "
                      f"WHERE instr({column}, ?) > 0")
            args = (old_prefix, new_prefix, old_prefix)
            n = 0
            extra = also if table == "documents" else ()
            done = {label: 0 for label, _ in extra}
            if "WITHOUT ROWID" in tables[table].upper():
                spans = [None]                          # no rowid to window by: one statement
            else:
                # two scalar subqueries: SQLite's min/max shortcut, never a scan
                lo, hi = con.execute(f"SELECT (SELECT min(rowid) FROM {table}), "
                                     f"(SELECT max(rowid) FROM {table})").fetchone()
                spans = [] if lo is None else range(lo, hi + 1, step)
            for a in spans:
                con.execute("BEGIN IMMEDIATE")
                if a is None:
                    n += con.execute(update, args).rowcount
                else:
                    n += con.execute(update + " AND rowid BETWEEN ? AND ?", (*args, a, a + step - 1)).rowcount
                    for label, sql in extra:
                        done[label] += con.execute(sql + " AND rowid BETWEEN ? AND ?",
                                                   (a, a + step - 1)).rowcount
                con.execute("COMMIT")
            counts[f"{table}.{column}"] = n
            counts.update(done)
            if extra:
                also = ()                               # once, on the first documents column
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()
    return counts


def _move(src: Path, dst: Path) -> str:
    if dst.exists() or dst.is_symlink():
        if src.exists() or src.is_symlink():
            raise CodexError(f"rename: both {src} and {dst} exist; nothing is moved over another")
        return "already"
    if not (src.exists() or src.is_symlink()):
        raise CodexError(f"rename: {src} is gone and {dst} is not there")
    os.rename(src, dst)
    return "moved"


def _relink(link: Path, target: Path) -> None:
    if _link_target(link) == target:
        return
    tmp = link.with_name(link.name + ".rename")
    if tmp.is_symlink():
        tmp.unlink()
    tmp.symlink_to(target, target_is_directory=True)
    os.replace(tmp, link)                    # the link swapped whole, never absent


def _cache_moves(moves: dict[str, Any]) -> list[tuple[Path, Path]]:
    """[(cache dir, its new place)] for every derived cache keyed on a folder
    or FILE under what the rename moves: wikidata's pack is keyed on the dump
    file (app/plugins/wikidata/pack.py `_target`), the others on a folder.
    The walk is of whichever side exists (before or after the move: a rerun
    finds the same pairs), never into a link, and a key is computed only
    against the caches the fast drive holds: one resolve per moved root, a
    hash per entry (an origin of a million files, gutenberg's, is a walk,
    not a million resolves)."""
    from app.store import derived
    held = derived.held()
    if not held:
        return []
    tags = {c.name for c in held}
    pairs: dict[str, str] = {}
    for kind in ("directory", "shard", "origin", "bundles"):
        if kind not in moves:
            continue
        a, b = Path(moves[kind][0]), Path(moves[kind][1])
        walked = b if b.is_dir() else a
        ra, rb = derived.resolved(a), derived.resolved(b)
        for here, dirs, files in os.walk(walked):
            dirs[:] = [d for d in dirs if not (Path(here) / d).is_symlink()]
            rel = Path(here).relative_to(walked)
            for name in [None, *(f for f in files if not (Path(here) / f).is_symlink())]:
                r = rel if name is None else rel / name
                old_tag = derived.key(ra / r)
                if old_tag in tags:
                    pairs[old_tag] = derived.key(rb / r)
    return [(c, c.with_name(pairs[c.name])) for c in held
            if c.name in pairs and pairs[c.name] != c.name]


def _reads_where_it_lies(root: Path, old: str) -> str | None:
    """What another collection reads where it lies, by a path under this
    directory, is not moved from under it (never a hard link: operator,
    2026-11-27): its text index, its origin directory, its corpus."""
    if not (root / old).is_dir():
        return None
    from .forget import origin_heirs, read_through
    from app.hold import text_index
    reads = text_index.readers(root, old)
    if reads:
        return (f"rename {old}: {', '.join(reads)} reads its text index where it lies "
                f"({old}/index); `louise hold collection unshare` each first; nothing was "
                f"changed")
    # a sister reading her chunk texts from its table, by its name (B2)
    from app.hold import chunk_text
    why = chunk_text.depends(root, old, "rename")
    if why:
        return why
    heirs = origin_heirs(root, old)
    if heirs:
        return (f"rename {old}: {', '.join(heirs)} reads its origin directory where it "
                f"lies (a re-creation's link); forget {old} first — its forget hands the "
                f"directory over — or rename them after; nothing was changed")
    # ANOTHER COLLECTION'S MANIFEST STORES PATHS UNDER THIS DIRECTORY (a
    # carry's, a re-creation's successor: it reads its corpus through this
    # collection's own link). The rename rewrites THIS collection's stored
    # paths and nobody else's, so it would leave theirs naming nothing. The
    # forget refuses for the same reason, with the same repair
    # (`forget.read_through`, 2026-11-15); the rename never asked.
    through = read_through(root, old)
    if through:
        return (f"rename {old}: " + ", ".join(sorted(through)) + f" still read their corpus through "
                f"{root / old}/ (their manifests store paths under it); renaming it would leave those "
                f"paths naming nothing. Nothing was changed. First, for each: "
                + "; ".join(f"`louise dev carry {old} {r} --share-origin --yes`" for r in sorted(through)))
    return None


#: the acts a rerun does not do again once the plan marks them done: the
#: rewrite of the manifest's paths reads every row to find none left
ONCE = ("paths",)


class _Journal:
    """The rename's plan, `state/rename.json`: the moves, written before the
    first, where it survives the directory's own rename; and `done`, what
    each act did, so that a rerun does not walk the manifest's rows again.
    Closed by `step.run` once the renamed collection is whole — until then
    `change.under_way` says a rename is under way."""

    def __init__(self, moves: dict[str, Any]) -> None:
        self.moves = moves
        self._done: dict[str, Any] = {}

    def _file(self) -> Path:
        from app.store import collection_files as cf
        base, dest = Path(self.moves["directory"][0]), Path(self.moves["directory"][1])
        return cf.at(dest if dest.exists() else base, f"state/{MARKER}")

    def _write(self) -> None:
        f = self._file()
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text(json.dumps({**self.moves, "done": self._done}, sort_keys=True), encoding="utf-8")
        os.replace(tmp, f)

    def open(self) -> None:
        try:
            kept = json.loads(self._file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            kept = {}
        if (kept.get("from"), kept.get("to")) == (self.moves["from"], self.moves["to"]):
            self._done = dict(kept.get("done") or {})
        self._write()

    def done(self, key: str) -> Any | None:
        # the moves find themselves done on the disk, and say so ("already");
        # the walk of the manifest's rows cannot, cheaply: the plan says it
        return self._done.get(key) if key in ONCE else None

    def mark(self, key: str, result: Any) -> None:
        self._done[key] = result
        self._write()

    def close(self) -> None:
        self._file().unlink(missing_ok=True)


def _acts(root: Path, old: str, new: str, moves: dict[str, Any]):
    """The rename's acts, in their order (the module's docstring, 1-7): each
    finds itself done on a rerun."""
    from . import collection as col
    from .step import Act
    from app.store import collection_files as cf, node_state
    from app.hold import shelf_mover
    base, dest = Path(moves["directory"][0]), Path(moves["directory"][1])
    by = f"rename {old} -> {new}"

    def here() -> Path:
        return dest if dest.exists() else base

    def shared(kind: str, link_name: str):
        def do(_done: dict[str, Any]) -> str:
            a, b = Path(moves[kind][0]), Path(moves[kind][1])
            got = _move(a, b)
            _relink(here() / link_name, b)
            return got
        return do

    def archive(_done: dict[str, Any]) -> str:
        # a shelved folder, first: its archive folder renamed and the link
        # that is the collection's name relinked, so every path below resolves
        a, b = Path(moves["archive"][0]), Path(moves["archive"][1])
        got = _move(a, b)
        _relink(dest if dest.is_symlink() else base, b)
        return got

    def paused(_done: dict[str, Any]) -> bool:
        was = old in node_state.paused_collections()
        if was:
            node_state.set_paused(new, True, by=by)
            node_state.set_paused(old, False, by=by)
        return was

    def frozen(_done: dict[str, Any]) -> bool:
        # runtime state keyed on the name, carried as the pause is — a renamed
        # frozen collection must not come back following its origin
        was = old in node_state.frozen_collections()
        if was:
            node_state.set_frozen(new, True, by=by)
            node_state.set_frozen(old, False, by=by)
        return was

    def held_file(_done: dict[str, Any]) -> str:
        a, b = Path(moves["held_file"][0]), Path(moves["held_file"][1])
        return _move(a, b) if (a.exists() or b.exists()) else "none"

    acts = []
    if "archive" in moves:
        acts.append(Act("archive", archive))
    # 1. the shared folders, then the links that name them
    acts += [Act(kind, shared(kind, link_name))
             for kind, link_name in (("shard", col.SHARD_DIR), ("origin", "origin"),
                                     ("bundles", f"state/{col.BUNDLES_DIR}"), ("lance", "lance"))
             if kind in moves]
    acts += [
        # 2. the directory
        Act("directory", lambda _d: _move(base, dest)),
        # 3. the manifest's paths
        Act("paths", lambda _d: _rewrite_paths(cf.at(dest, "state/manifest.sqlite"),
                                               str(base) + "/", str(dest) + "/")),
        # 4. the pause and the freeze, if any (07 §7.3)
        Act("paused", paused),
        Act("frozen", frozen),
        # 4a'. what the worker's mover keeps by the name (app/hold/shelf_mover.py):
        # a collection owed its way back online stays owed it under its new name
        Act("shelf", lambda _d: shelf_mover.renamed(root, old, new)),
        # 4a2. the publisher's record of its last pass (`publish:<name>` in
        # node.sqlite): the collection's, under its new name. `dev pin-run`
        # asks it BY NAME to refuse a collection this node published — left
        # behind, the renamed one read as never published
        Act("publisher", lambda _d: node_state.move_publisher_record(old, new)),
        # 4a2'. the last question's collections (`last_question_scope`): query mode's
        # keeper preloads its models under its new name (docs/notes/room-order.md §4.5)
        Act("last_question", lambda _d: node_state.move_in_last_question_scope(old, new)),
        # 4a3. a fetch trial's outcome, keyed on the manifest's PATH
        # (`fetch_trial:<path>`): under the new path, or a trial a refusal
        # ended is tried again on the origin
        Act("fetch_trial", lambda _d: node_state.move_fetch_trial(cf.at(base, "state/manifest.sqlite"),
                                                                  cf.at(dest, "state/manifest.sqlite"))),
        # 4b. the derived caches keyed on what moved (one already at both
        # keys is left: nothing moved over another, and a cache is
        # re-creatable, so it never stops the rename half-way)
        Act("caches", lambda _d: {str(b): "both kept" if a.exists() and b.exists() else _move(a, b)
                                  for a, b in _cache_moves(moves)}),
        # 5. the held file, last: until here the node held it under its old name
        Act("held_file", held_file),
    ]
    return tuple(acts)


def rename(root: Path, old: str, new: str, *, dry_run: bool = False) -> dict[str, Any]:
    """The rename as ONE STEP (app/hold/step.py): its refusals, its plan
    written down, its acts, and at the end the same questions every verb
    that changes what a collection is answers — under its new name the
    collection reads what it read, whoever read it still does, and nothing
    outside its folder is left naming the old name (app/collection_refs.toml:
    the rows that say `move`)."""
    from dataclasses import replace
    from . import step
    root = Path(root)
    head = step.Plan(verb="rename", said=f"rename {old} → {new}", root=root, start=(old,), end=(new,),
                     gone=(old,), word="rename", refusals=(lambda: _reads_where_it_lies(root, old),))
    step.refuse(head)
    moves = plan(root, old, new)
    if dry_run:
        return {**moves, "caches": [[str(a), str(b)] for a, b in _cache_moves(moves)], "dry_run": True}
    done = step.run(replace(head, journal=_Journal(moves), acts=_acts(root, old, new, moves)), asked=True)
    out = {**moves, "done": done}
    # a table that stays in the build area under its new name: said, with what
    # moves it (Normattiva, 2026-11-13: renamed onto the searched name, read
    # from ssd3 for a day, nothing saying so)
    from app.store import vector_place
    if "lance" in moves and vector_place.in_area(moves["lance"][1]):
        out["vector_table"] = (
            f"still in the build area ({vector_place.physical(vector_place.table_dir(root, new))}): the "
            f"worker moves it to the data pool once nothing has written it for a pass, unless {new} is "
            f"paused; now: louise node pause {new}; louise hold vectors move {new} --to hot --apply")
    return out
