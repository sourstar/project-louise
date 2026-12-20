"""hold.carry — a collection's local state carried into a new collection with
the same records. `louise dev carry <from> <to> [--copy] [--keep producer:<a>]`
(07 §7.3; docs/notes/v5-migration.md G1, G2; amendment A1 of 02 §2.4/§2.7 and
03 §3.5).

RULE 1. A version-5/6 Codex is a new collection, and a by-the-book one would
re-derive its manifest, its text index and its vector table from records that
are byte for byte the old collection's. A1 lets a vector table cross into a
collection with the same records whose space differs ONLY by engine, or by a
declared input form equal to the one its vectors were produced in — once
`vectors-sample` under a validated run passes at the target's tolerance, before
use. So this moves (or with `--copy` copies) the three local things —
`state/manifest.sqlite` (after a TRUNCATE checkpoint), `index/`, `lance/` —
re-pins the manifest's `space` row to the target's Codex, and clears the
source's coverage rows (they name the source's collection and space).

What it refuses (nothing is written): a record-deciding difference
(hold/seed.py's agreement); a space that differs in anything but the engine
and the layers' input forms (weights, dim, dtype, ctx, pooling, normalise, the
query side, the epoch); a target whose latest snapshot's parts are not the
source's; a source table pinned to another space or of another width; a
non-empty target. The caller holds BOTH collections' write locks.

`keep_producer` (G2) then drops every vector that is not an archive's: rows
whose chunk has a `chunk_verification` row of that producer in state
`imported` or `verified` stay; every other row is deleted through
`embeddings.delete_chunks` and its document's `embed_done` reset, a window of
documents at a time, each window in three steps that can each be repeated —
the reset committed first (the safe direction: a document marked not done
whose vectors still exist is re-embedded, never lost), the rows deleted under
the vector write lock, the cursor committed last. Never one transaction over
the corpus (db.py's apply_reset says what that did on pubmed).

EVERY PATH HERE THAT DELETES A DOCUMENT'S LAST ROW then sets its
`embed_version` to 0, AFTER the delete (app/store/embed_marks.py, "NOT HELD";
2026-11-07): a version with the mark cleared is what the Library paints grey
as "an earlier version, searched until re-embedded" (app/hold/status.py
SUPERSEDED). `--unembedded` does it for the whole target manifest.

`--rechunked` (A1k, proposed 2026-11-21, adopted by architecture 2026-11-23;
docs/notes/legal-chunker-v4.md §4.3): into a collection with the same records
whose space differs ONLY by its layers' chunker VERSION. This module checks it
and copies the manifest as a relayered sister's (A1i: every embed and index
mark emptied, re-pinned); app/hold/rechunk.py then writes every vector whose
chunk text the new version cuts again under its new chunk id.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import change
from .codex import TOKEN_CUT, Codex, CodexError
from .seed import latest_snapshot, refuse_unless_same_records, snapshot_ids

MARKER = "carry.json"
#: in the marker: the kinds already broken at the source when the carry began
#: (app/hold/change.py `known`), so that its end answers for what it lost only
BROKEN_BEFORE = "broken_before"
MANIFEST = "manifest.sqlite"
#: SQLite's companions of a database file, moved with it.
_COMPANIONS = ("-wal", "-shm")
#: chunk_verification states that are an archive's vectors (ledger.py).
KEPT_STATES = ("imported", "verified")
KEEP_KEY = "carry_keep:"
WINDOW = 500
#: THE RECONCILE'S WINDOW (2026-12-15, wikipedia.next's step 7: py-spy, 60 s,
#: 92 % in the two tantivy commits of step 2a — catalogue 65 %, text index 27 % —
#: one pair per 500-rowid window; 2,033 rowids/s, 52 resets/s). A commit costs
#: the same for 13 deletes as for 7,000 (measured, tantivy 0.26, 2 M documents:
#: 4.1 ms and 17.3 ms), so a window is read and judged a PAGE at a time and
#: closed at RECONCILE_ROWS rowids or RECONCILE_CHANGED documents to reset or
#: derive again, whichever comes first: one set of commits per up to 5,000
#: documents, where the dense tail (rowid >= 80 M, ~95 % reset) paid one per
#: 500. Every step stays repeatable, and a window stopped between its marks and
#: its cursor is replayed as it was cut (`_reconcile_window`).
RECONCILE_PAGE = 500
RECONCILE_ROWS = 20_000
RECONCILE_CHANGED = 5_000


class CarryMismatch(CodexError):
    """Carried, and the vector table does not hold what the keep says it should."""
    exit_code = 1


def records_twin_of(state_dir) -> str | None:
    """The collection whose records this one holds byte for byte BY A CARRY:
    the source's collection_id from this collection's own marker, when the
    carry finished and was not `--rebuilt` — such a carry refuses unless the
    records and the latest snapshot's parts are the source's (A1). None
    otherwise. Local state, what this peer proved here: an annotations
    collection about the source applies to its records twin (gutenberg's
    A1f twin, 2026-10-20: the editions' claims named the old Codex)."""
    try:
        held = json.loads((Path(state_dir) / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if held.get("done") and not held.get("rebuilt") and held.get("from"):
        return str(held["from"])
    return None


# ---- what must agree -------------------------------------------------------

def space_differences(a: Codex, b: Codex) -> list[str]:
    """A1: the space may differ by ENGINE and by the layers' input forms, and
    by nothing else that makes the function. `[]` when it is so."""
    def fn(c: Codex) -> dict[str, Any]:
        s = c.space
        q = s.query
        return {"encoder.weights": s.encoder.weights, "dim": s.dim, "dtype": s.dtype,
                "ctx": s.ctx, "pooling": s.pooling, "normalise": s.normalise,
                "query.encoder.weights": q.encoder.weights if q.encoder else None,
                "query.instruction": q.instruction, "epoch": s.epoch,
                "cleaning_version": c.cleaning_version,
                # the cut is the function's (Codex version 8): crossed by --recut alone
                "cut": s.cut,
                # every document vector is a function of it (Codex version 11):
                # never crossed by a carry that keeps vectors
                "document.instruction": s.document_instruction}
    fa, fb = fn(a), fn(b)
    return [k for k in fa if fa[k] != fb[k]]


def figures_side_lost(a: Codex, b: Codex) -> bool:
    """A1m read the other way: `a` embeds its figures and `b` embeds them
    with another projector or input rule, or not at all. `a`'s figure
    vectors — the `figures` table beside its chunks (app/store/figure_vectors.py),
    in the one `lance/` a carry moves whole — are then another function's in
    `b`; a side ADDED leaves none behind, and is A1m's. The side's engine and
    calibration are not the function (`Figures.in_space_id`), as the text's
    are not (A1).

    `space_differences` does not name the side: it lists the text function's
    fields, and until 2026-12-18 only a re-creation asked this beside it
    (hold/recreate.py), so `dev carry` by hand admitted a changed projector
    and moved the rows it made."""
    pf = getattr(getattr(a, "space", None), "figures", None)
    nf = getattr(getattr(b, "space", None), "figures", None)
    return pf is not None and (nf is None or pf.in_space_id() != nf.in_space_id())


def layers_version_only(a: Codex, b: Codex) -> str | None:
    """A1k: None when `b`'s layers are `a`'s with only their chunkers'
    VERSION moved (the same number of layers, each the same chunker id,
    params, rule and input, at least one version other); else why not, in
    words. The chunk ids carry the version (`<uid>:<seq>:<version>`, 06 §6.3)
    and `space_id` the layers (09 §9.3), so such a space is another space whose
    function from cleaned text to vectors is the same one (02 §2.4)."""
    la, lb = list(a.layers), list(b.layers)
    if len(la) != len(lb):
        return f"{len(la)} layer(s) and {len(lb)}: the layer list is fixed at creation"
    moved = 0
    for i, (x, y) in enumerate(zip(la, lb)):
        cx, cy = x.chunker.to_dict(), y.chunker.to_dict()
        vx, vy = cx.pop("version", None), cy.pop("version", None)
        if (cx, x.rule, x.form) != (cy, y.rule, y.form):
            return (f"layer {i} differs in more than its version ({cx} {x.rule!r} {x.form!r} → "
                    f"{cy} {y.rule!r} {y.form!r})")
        moved += vx != vy
    return None if moved else "the layers are the same: there is nothing to re-chunk"


def held_here(state: Path) -> bool:
    """Does THIS process hold the collection's write lock (07 §7.7)? The
    lock file is flocked and names this pid on this host (app/hold/lock.py
    writes both; a probe from here contends, as any other opener does)."""
    import socket

    from . import lock as lock_mod
    who = lock_mod.holder(Path(state))
    return bool(who) and who.get("pid") == os.getpid() and who.get("host") == socket.gethostname()


def refuse_without_locks(root: Path, names, what: str) -> None:
    """A writer that needs both collections' write locks refuses, writing
    nothing, unless this process holds every one (`louise dev carry --yes`
    takes them in name order)."""
    from . import lock as lock_mod
    missing = [n for n in sorted(set(names)) if not held_here(lock_mod.state_dir(Path(root), n))]
    if missing:
        raise CodexError(f"{what}: this process does not hold the write lock of {', '.join(missing)} "
                         f"(07 §7.7: one writer per collection, both held); `louise dev carry ... --yes` "
                         f"takes them. Nothing was written")


def refuse_unless_pinned(lance: Path, manifest: Path, src: Codex, from_name: str) -> None:
    """The source's vector table is its Codex's space and width, or nothing
    says what its vectors are: refused (every carry that takes vectors)."""
    from app.engines import spaces
    pinned, _dim = _pin(manifest)
    lance_dim = spaces.known_lance_dim(lance)
    if pinned not in (None, src.space_id) or (pinned is None and lance_dim is not None):
        raise CodexError(
            f"carry: {from_name}'s vector table is pinned to {str(pinned)[:23]}…, not its "
            f"Codex's space {src.space_id[:23]}…; nothing says what its vectors are")
    if lance_dim not in (None, src.space.dim):
        raise CodexError(f"carry: {from_name}'s vector table is {lance_dim}-dimensional "
                         f"and its space is {src.space.dim}")


def _part_entries(snap) -> dict[str, list]:
    """THE PARTS A CARRIED VECTOR WAS COMPUTED FROM: the record shards (their
    chunks) and the figures containers (their plates). Not the relations: no
    vector is computed from an edge, and a relations part is written for ITS
    snapshot — each edge names the snapshot it was first seen in (09 §9.14) —
    so a target seeded under P.01 (09 §9.4, 2026-12-17) holds relations of
    its own id beside its source's identical records. Comparing them refused
    gutenberg-nemo.next's carry (München, 2026-12-17 11:10Z: shards 1,643
    and figures 1,536 identical, every one of 1,554 relations roots not)."""
    return {"shards": sorted((s.slice, s.n, s.root, s.records_root, s.chunks_root, s.records,
                              s.chunks, s.bytes, s.first_id, s.last_id) for s in snap.shards),
            "figures": sorted((f.slice, f.n, f.root, f.figures, f.bytes) for f in snap.figures)}


# ---- the files -------------------------------------------------------------

def _paths(root: Path, name: str) -> dict[str, Path]:
    """The collection's local files. `lance` is the DIRECTORY that holds its
    vector table's bytes (app/store/vector_place.py): the table itself, or, for one
    built in the build area, the folder its `lance` link names — so a carry
    into a re-created collection placed there copies onto the build area,
    and its link never dangles."""
    from app.store import vector_place
    base = Path(root) / name
    return {"manifest": base / "state" / MANIFEST, "index": base / "index",
            "lance": vector_place.physical(vector_place.table_dir(root, name)), "state": base / "state"}


def share_origin(root: Path, from_name: str, to_name: str, *, apply: bool = True,
                 log=lambda m: None, also: tuple[tuple[str, str], ...] = ()) -> dict[str, Any]:
    """THE TARGET READS THE SOURCE'S CORPUS, through its OWN link (München,
    2026-11-15). A carry copies the source's manifest, whose documents'
    paths are under `<root>/<from>/origin/…`, while `create` gave the target
    an origin link to a NEW EMPTY folder (`link_shared_roots`). The paths
    held while the source lived; after its forget and the target's rename
    onto its name, they resolved through the target's empty link: Normattiva
    on parser 10 "embed: origin missing", the chunker pilot failed.
    So: the target's `origin` is linked to the folder the source's resolves
    to — the one corpus both read, as two sisters already share one, and
    `forget` keeps a shared origin — its empty folder removed; and every
    copied path is re-rooted under `<root>/<to>/`, so it reads through the
    target's own link (rename's `_rewrite_paths`). A target whose origin
    already holds another corpus is refused, never relinked over.
    Idempotent: run again, it finds the link shared and the paths re-rooted.
    `apply=False` says what it would do, and refuses as it would."""
    from .rename import _rewrite_paths
    root = Path(root)
    src, dst = root / from_name / "origin", root / to_name / "origin"
    out: dict[str, Any] = {}
    if not (src.exists() or src.is_symlink()):
        return {"origin": f"{from_name} has no origin: nothing shared"}
    corpus = src.resolve()
    if dst.exists() or dst.is_symlink():
        held = dst.resolve()
        if held == corpus:
            out["origin"] = "shared"
        elif held.is_dir() and not any(held.iterdir()):
            if not apply:
                return {"origin": f"would link to {corpus} (an empty {held} now)"}
            if dst.is_symlink():
                dst.unlink()
            elif dst.is_dir():
                dst.rmdir()
            if held != dst and held.is_dir() and not any(held.iterdir()):
                held.rmdir()                           # create's empty folder, nothing in it
            dst.symlink_to(corpus, target_is_directory=True)
            out["origin"] = f"linked to {corpus} (was an empty {held})"
        else:
            raise CodexError(f"carry: {to_name}'s origin ({held}) holds another corpus than "
                             f"{from_name}'s ({corpus}); nothing is relinked over it")
    else:
        if not apply:
            return {"origin": f"would link to {corpus}"}
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.symlink_to(corpus, target_is_directory=True)
        out["origin"] = f"linked to {corpus}"
    if not apply:
        return out
    paths = _rewrite_paths(root / to_name / "state" / MANIFEST,
                           str(root / from_name) + "/", str(root / to_name) + "/", also=also)
    # what `also` asked of the same walk (the sister reset's marks), apart
    if also:
        out["also"] = {label: paths.pop(label) for label, _ in also if label in paths}
    out["paths"] = paths
    log(f"[carry] {to_name}: origin {out['origin']}; paths re-rooted "
        + ", ".join(f"{k} {v}" for k, v in out["paths"].items()))
    return out


def _empty_dir(p: Path) -> bool:
    return not p.exists() or (p.is_dir() and not any(p.iterdir()))


#: A1f (2026-10-20): what a carry into a space that ADMITS the source's
#: (`Codex.admitted_spaces`: the same document vectors) also moves — the
#: bundles, filed under their own space segment, and the seeder's state
#: (torrents, the bundle roots cache, the coverage union)
SHARED_STATE = ("bundles", "share")


def _move_state(src: Path, dst: Path) -> str:
    """`src` (a directory, or the link to `BUNDLES_ROOT/<name>` it may be)
    renamed to `dst`, the link as a link. An empty `dst` — a directory, or
    a link to an empty one that `create` made — goes first; a non-empty one
    is refused. Repeatable: `src` gone and `dst` there is an earlier run."""
    if not src.exists() and not src.is_symlink():
        return "present" if dst.exists() or dst.is_symlink() else "absent"
    if dst.is_symlink():
        target = dst.resolve()
        if target.is_dir() and any(target.iterdir()):
            raise CodexError(f"carry: {dst} links to {target}, which is not empty; a carry never overwrites")
        dst.unlink()
        if target.is_dir():
            target.rmdir()
    elif dst.is_dir():
        if any(dst.iterdir()):
            raise CodexError(f"carry: {dst} is not empty; a carry never overwrites")
        dst.rmdir()
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.replace(src, dst)
    return "moved"


def _rekey_union(share: Path, old_prefix: str, new_prefix: str) -> int:
    """The coverage union's cache keyed on the new collection's shard ids —
    the same parts and bundles, so nothing is read again (RULE 1)."""
    from app.share import counting
    p = share / counting.CACHE
    try:
        got = json.loads(p.read_bytes())
    except (OSError, ValueError):
        return 0
    if not isinstance(got, dict):
        return 0
    out = {(new_prefix + k[len(old_prefix):] if k.startswith(old_prefix) else k): v for k, v in got.items()}
    tmp = p.with_suffix(".json.tmp")
    tmp.write_bytes(json.dumps(out, sort_keys=True).encode())
    os.replace(tmp, p)
    return sum(1 for k in got if k.startswith(old_prefix))


# ---- the predecessor's rows: provenance, not coverage ------------------------
#
# gutenberg's parser-10 carry (2026-10-22): the SAME space, a rebuilt target.
# Clearing the source's coverage rows deleted the only record of which rows
# the node had LANDED from another producer's bundles, and its held path then
# bundled everything it held as its own. Re-keying them would be worse for a
# rebuilt target: its parts are re-cut (222 of 1,639 identical), a bundle may
# span two new parts, and its signed header names the old collection — offered
# as the new one's coverage, every ladder would refuse it. So the rows stay
# UNKEYED, under their own collection's shard ids: never coverage of the new
# collection, never announced, read by the held path (contribute.claimed_uids)
# as provenance — which uids another producer's accepted bundle already holds.

def _copy_files(src: Path, dst: Path, what: str = "the carry") -> dict[str, int]:
    """Every file under `src` COPIED at the same relative path under `dst`
    (never hard-linked: operator, 2026-11-27, app/format/file_copy.py; a reflink
    where the filesystem clones blocks) — each bundle's possession.json
    readable at the path its row names. An existing file is left as it is;
    the bytes of the others are checked against the free space first, and
    each file lands under a hidden name, renamed into place."""
    from app.format.file_copy import copy_file, preflight
    out = {"copied": 0, "present": 0}
    src = src.resolve() if src.exists() else src
    if not src.is_dir():
        return out
    todo: list[tuple[Path, Path]] = []
    for base, _dirs, files in os.walk(src):
        rel = Path(base).relative_to(src)
        for f in files:
            s, d = Path(base) / f, dst / rel / f
            if d.exists():
                out["present"] += 1
            else:
                todo.append((s, d))
    preflight(sum(s.stat().st_size for s, _d in todo), dst, what)
    for s, d in todo:
        copy_file(s, d)
        out["copied"] += 1
    return out


def _predecessors_of(state: Path, src_id: str) -> list[str]:
    """`src_id` and the collections IT was carried from in the same space, as
    its own carry marker records them — so provenance survives a chain of
    re-mints."""
    try:
        held = json.loads((state / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        held = {}
    chain = list(held.get("predecessors") or []) if held.get("same_space") else []
    return [src_id, *[c for c in chain if c != src_id]]


def keep_predecessor_rows(root, from_ref: str, to_ref: str, *, apply: bool = False,
                          log: Callable[[str], None] = print) -> dict[str, Any]:
    """For a same-space carry that ran before provenance was kept (gutenberg
    p9 → p10, 2026-10-22): the source's coverage rows copied UNKEYED into the
    target's manifest, its bundle tree copied into the target's, and the
    carry marker naming the predecessors. Repeatable."""
    from . import collection as col
    root = Path(root)
    from_name, src = col.resolve(root, from_ref, exact=True)
    to_name, to = col.resolve(root, to_ref, exact=True)
    if src.space_id != to.space_id:
        raise CodexError(f"{from_name} and {to_name} are not one space: their rows are another function's")
    sp, tp = _paths(root, from_name), _paths(root, to_name)
    marker = tp["state"] / MARKER
    held = json.loads(marker.read_text(encoding="utf-8")) if marker.is_file() else {}
    if not (held.get("done") and held.get("from") == src.collection_id and held.get("to") == to.collection_id):
        raise CodexError(f"{to_name} records no finished carry from {from_name} ({marker})")
    prefix = cov_prefix(src)
    like = prefix.replace("%", r"\%").replace("_", r"\_") + "%"
    scon = sqlite3.connect(f"file:{sp['manifest']}?mode=ro", uri=True)
    try:
        rows = scon.execute("SELECT * FROM coverage WHERE shard LIKE ? ESCAPE '\\'", (like,)).fetchall()
        cols = [d[0] for d in scon.execute("SELECT * FROM coverage LIMIT 0").description]
    finally:
        scon.close()
    plan = {"from": from_name, "to": to_name, "rows": len(rows), "apply": apply}
    if not apply:
        log(f"[carry] would keep {len(rows)} coverage row(s) of {from_name} in {to_name}, unkeyed "
            f"(provenance, not coverage), and copy its bundle tree (--yes)")
        return plan
    tcon = sqlite3.connect(tp["manifest"], timeout=60, isolation_level=None)
    try:
        from app.store import db
        db.wal(tcon)                                    # invariant 6: a manifest is WAL
        tcon.execute("BEGIN IMMEDIATE")
        before = tcon.total_changes
        tcon.executemany(f"INSERT OR IGNORE INTO coverage({','.join(cols)}) "
                         f"VALUES({','.join('?' * len(cols))})", rows)
        plan["rows_written"] = tcon.total_changes - before
        tcon.execute("COMMIT")
    except BaseException:
        if tcon.in_transaction:
            tcon.execute("ROLLBACK")
        raise
    finally:
        tcon.close()
    plan["bundles"] = _copy_files(sp["state"] / "bundles", tp["state"] / "bundles",
                                  f"copying {from_name}'s bundle tree into {to_name}")
    marker.write_text(json.dumps({**held, "same_space": True,
                                  "predecessors": _predecessors_of(sp["state"], src.collection_id)},
                                 sort_keys=True), encoding="utf-8")
    log(f"[carry] {to_name}: {plan['rows_written']} of {len(rows)} coverage row(s) of {from_name} kept "
        f"unkeyed; bundle tree {plan['bundles']}")
    return plan


def _documents(manifest: Path) -> int | None:
    if not manifest.is_file():
        return None
    con = sqlite3.connect(f"file:{manifest.as_posix()}?mode=ro", uri=True)
    try:
        return int(con.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
    except sqlite3.OperationalError:
        return 0                                    # no documents table: nothing held
    finally:
        con.close()


def _open_elsewhere(manifest: Path) -> bool:
    """Whether another connection holds this WAL manifest open, in any
    process — SQLite's own answer, not ours: an open WAL connection keeps a
    SHARED lock on the database file, and a database leaves WAL mode only
    under an EXCLUSIVE one (sqlite.org/wal.html), so `journal_mode=DELETE`
    asked with no busy wait is refused ("database is locked") while any other
    is open. Alone, the switch checkpoints its -wal and removes it and the
    -shm; the file is then put back in WAL, left as found (invariant 6).

    WHY IT MATTERS (München, 2026-12-04, neuris-nemo-1024): a stray removed
    under an open connection leaves that connection's -wal and -shm at the
    path, and the copy put in its place is read through them — 0 documents
    (sqlite.org/howtocorrupt.html §2.4)."""
    try:
        con = sqlite3.connect(manifest.resolve().as_uri() + "?mode=rw", uri=True, timeout=0,
                              isolation_level=None)
    except sqlite3.Error:
        return False                                # gone, or no database: nobody reads it as one
    try:
        con.execute("PRAGMA busy_timeout=0")
        if str(con.execute("PRAGMA journal_mode=DELETE").fetchone()[0]).lower() != "delete":
            return True
        con.execute("PRAGMA journal_mode=WAL")       # as found: a manifest is WAL (invariant 6)
        return False
    except sqlite3.OperationalError as e:
        return "locked" in str(e) or "busy" in str(e)
    except sqlite3.DatabaseError:
        return False
    finally:
        con.close()


def refuse_held_open(root: Path, to_name: str) -> None:
    """Refused, nothing done, while another process holds the target's own
    manifest open — asked BEFORE a carry's long steps (her parts seeded, a
    sample re-encoded), as well as at the removal itself: München,
    2026-12-16, wikipedia-nemo's carry refused at its removal after 34
    minutes of seeding 26,761 parts, the web holding the empty manifest it
    had made at her make (app/store/db.py `never_make_manifests`)."""
    _refuse_if_open(_paths(Path(root), to_name)["manifest"], to_name)


def _refuse_if_open(manifest: Path, to_name: str) -> None:
    if manifest.is_file() and _open_elsewhere(manifest):
        raise CodexError(
            f"carry: {to_name}: its manifest ({_documents(manifest) or 0} document(s)) is held open by "
            f"another process (the worker keeps a held collection's manifest open, paused or not; a "
            f"web older than 2026-12-16 opens every collection's); nothing was removed. Stop the node "
            f"(`louise node stop`) and the web (RULE 1) and run this again: it resumes at this step")


def _remove_target_manifest(manifest: Path, to_name: str) -> None:
    """The target's own manifest removed with its companions — refused,
    nothing removed, while another connection holds it open: a manifest
    replaced under an open connection is read through that connection's -wal
    and -shm, and that connection writes on into a deleted file (marks lost,
    as 2026-10-13's were). The worker keeps a held collection's manifest open,
    paused or not; RULE 1: a tool that needs its writers asks for a stop."""
    _refuse_if_open(manifest, to_name)
    for suffix in ("", *_COMPANIONS):
        Path(f"{manifest}{suffix}").unlink(missing_ok=True)


def _pin(manifest: Path) -> tuple[str | None, int | None]:
    con = sqlite3.connect(f"file:{manifest.as_posix()}?mode=ro", uri=True)
    try:
        row = con.execute("SELECT space_id, dim FROM space WHERE id=1").fetchone()
    except sqlite3.OperationalError:
        row = None
    finally:
        con.close()
    return (row[0], row[1]) if row else (None, None)


def _copy_tree(src: Path, dst: Path) -> None:
    """A reflink where the filesystem has one (`cp --reflink=auto`), else a
    copy; `dst` must not exist."""
    cp = shutil.which("cp")
    if cp:
        r = subprocess.run([cp, "-a", "--no-preserve=links", "--reflink=auto", str(src), str(dst)],
                           capture_output=True, text=True)
        if r.returncode == 0:
            return
        if dst.exists():
            shutil.rmtree(dst) if dst.is_dir() else dst.unlink()
    if src.is_dir():
        shutil.copytree(src, dst, symlinks=True)
    else:
        shutil.copy2(src, dst)


def _identities(root, from_name: str, to_name: str) -> tuple[str | None, str | None]:
    """Both collections' text-index identities from their held files, the
    target's run read as the source's (it seeds from the source's latest, as
    `louise._index_identities` reads it); (None, None) where either cannot be
    computed."""
    import dataclasses
    from app.engines import collections as collections_mod
    from app.hold import text_index
    from app.hold import deposit
    try:
        a = collections_mod._load_one(deposit.held_file(root, from_name))
        b = dataclasses.replace(collections_mod._load_one(deposit.held_file(root, to_name)),
                                snapshot=a.snapshot)
        return text_index.identity(a), text_index.identity(b)
    except Exception:   # noqa: BLE001 — unknown: she holds a copy of her own
        return None, None


def _reader_join(root, from_name: str, to_name: str) -> tuple[bool, str | None]:
    """(is the source a READER of a sister's text index, the identity the
    target joins it with or None). THE SUCCESSOR OF A READER READS WHAT IT
    READ (gutenberg-nemo, 2026-12-17: remade through gutenberg-nemo.next, the
    carry took its own `index/` — a catalogue and facets, no language group —
    and not its placement; for two days its text leg read an empty index while
    79,866 marks said "indexed"; operator, 2026-12-19: "Do it")."""
    from app.hold import text_index
    if text_index.placement(Path(root), from_name) is None:
        return False, None
    a, b = _identities(root, from_name, to_name)
    return True, (a if a is not None and a == b else None)


def _sister_index(src: Path, dst: Path, *, groups: bool = True) -> str:
    """Her sister's index directory for a sister (case J, same layers): the
    rest of it (the catalogue, keyed on the manifest copied with it; the
    facets) COPIED, and its language-group indexes — from wherever they are,
    her sister's own directory or the shared one her sister reads,
    app/hold/text_index.py — copied too with `groups` (their identities differ:
    she holds her own), else NOT AT ALL: she reads them where they lie
    (`text_index.share`, which the caller runs). Never a hard link
    (operator, 2026-11-27, app/format/file_copy.py). Whole or not at all,
    repeatable, like `_transfer`."""
    from app.hold import text_index
    if dst.exists() and not _empty_dir(dst):
        return "present"
    if not src.exists():
        return "absent"
    groups_at = text_index.base(src)
    found = {g.name: g for g in text_index.group_dirs(groups_at)}
    tmp = dst.with_name(f".{dst.name}.carry")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    for entry in sorted(src.iterdir()):
        if entry.name in found:
            continue
        _copy_tree(entry, tmp / entry.name)
    if groups:
        for name, g in sorted(found.items()):
            text_index.copy_tree(g, tmp / name, f"carry: her sister's text index ({name})")
    if dst.exists():
        dst.rmdir()                                   # empty: db.connect makes them
    os.replace(tmp, dst)
    if not found:
        return "copied"
    return (f"copied ({len(found)} language group(s))" if groups else
            f"its catalogue copied; {len(found)} language group(s) read where they lie")


def _transfer(src: Path, dst: Path, *, copy: bool) -> str:
    """`src` to `dst`, whole or not at all: a rename where it can, else a copy
    to a hidden name renamed into place (and, moving, the source removed
    after). Repeatable: a `dst` already there is what an earlier run put."""
    if dst.exists() and not _empty_dir(dst):
        if not copy and src.exists():
            # a move that crossed devices was interrupted removing its source
            shutil.rmtree(src) if src.is_dir() else src.unlink()
        return "present"
    if not src.exists():
        return "present" if dst.exists() else "absent"
    if dst.is_dir() and not src.is_dir():
        dst.rmdir()                                   # empty: db.connect makes them
    # an empty directory is replaced whole by the rename below (rename(2)), so
    # it stays until then: a build area's link to it never dangles meanwhile
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not copy:
        try:
            os.replace(src, dst)
            return "moved"
        except OSError:
            pass                                       # another device: copy, then remove
    tmp = dst.with_name(f".{dst.name}.carry")
    if tmp.exists():
        shutil.rmtree(tmp) if tmp.is_dir() else tmp.unlink()
    _copy_tree(src, tmp)
    os.replace(tmp, dst)
    if copy:
        return "copied"
    shutil.rmtree(src) if src.is_dir() else src.unlink()
    return "moved"


def _clear_versions(manifest: Path, *, log: Callable[[str], None]) -> int:
    """`embed_marks.unheld_manifest` on the manifest at `manifest`: every
    document not embedded, version 0, in short rowid windows."""
    from app.store import db, embed_marks
    con = sqlite3.connect(manifest, timeout=60, isolation_level=None)
    try:
        db.wal(con)                                     # invariant 6: a manifest is WAL
        return embed_marks.unheld_manifest(con, log=log)
    finally:
        con.close()


#: A1i: what a manifest copied into a sister holds about its source's VECTORS
#: (app/store/db.py), emptied in the copy: the queues of work on them, the chunk-hash
#: holder table the cross-version carry reads (06 §6.3: "the hash of every chunk
#: text this peer holds a vector for"), the bundles and their evidence, the
#: imported chunks' verification, the genesis imports
SISTER_EMPTIED = ("embed_queue", "verify_queue", "chunk_hashes", "chunk_verification", "bundles",
                  "bundle_evidence", "genesis_imports")
#: and the control rows that speak of them: the gate's last verdict on the
#: source's runs, what the share paths fetched and served, a publication —
#: and THE SOURCE'S PROGRESS: the Library's stored counts (`document_counts`,
#: app/hold/status.py STORED_KEY, shown while a cold page recounts) and its stage
#: rate samples (`stage_rate`, STAGE_RATE_KEY, what the ETA is measured
#: from). Kept, the sister's card said "embedded 79,866 / 79,866" on her
#: first morning — the source's — and her ETA was its encoder's (operator,
#: gutenberg-nemo, 2026-11-28: "reported as fully embedded in the gui")
SISTER_CONTROL = ("embed_gate", "share_fetch", "share_served", "torrent_published",
                  "document_counts", "stage_rate")
SISTER_CONTROL_PREFIXES = ("publish:",)


#: what the worker's index stage writes together (app/node/worker.py), and so what
#: a RELAYERED sister empties: her layers cut other chunks
RELAYERED_MARKS = "fts_done=0, fts_version=0, entity_version=0, chunks=0, tokens=0"
RELAYERED_DIRTY = "(fts_done<>0 OR fts_version<>0 OR entity_version<>0 OR chunks<>0 OR tokens<>0)"


#: the sister reset's document marks as statements on a rowid window
#: (`_sister_reset`; `sister_walk`: run inside the re-root's walk)
SISTER_MARKS_SQL = ("UPDATE documents SET embed_done=CASE WHEN embed_done>0 THEN 0 ELSE embed_done END, "
                    "embed_version=0 WHERE (embed_done>0 OR COALESCE(embed_version,0)<>0)")
RELAYERED_SQL = f"UPDATE documents SET {RELAYERED_MARKS} WHERE {RELAYERED_DIRTY}"


def sister_walk(*, relayered: bool) -> tuple[tuple[str, str], ...]:
    """The sister reset's per-document writes, for the re-root's one walk
    (`share_origin(also=)`; rename._rewrite_paths): the marks, and a
    relayered sister's index marks."""
    return (("marks", SISTER_MARKS_SQL),) + ((("unindexed", RELAYERED_SQL),) if relayered else ())


def _sister_reset(manifest: Path, *, window: int = 5_000, relayered: bool = False,
                  walked: dict[str, int] | None = None,
                  log: Callable[[str], None] = print) -> dict[str, int]:
    """A1i: the copied manifest holds nothing of the source's vectors.
    Every document not embedded (`embed_done` 1 → 0, a declined document's
    -1 kept: the node's choice over the same records), `embed_version` 0 —
    in rowid windows, BEGIN IMMEDIATE each; the validity columns' sync marks
    0; the tables and control rows above emptied. Repeatable: a second run
    changes nothing.

    `walked`: the marks were already written by the re-root's walk
    (`sister_walk`), counted there — the documents are not walked again."""
    from app.store import db
    con = sqlite3.connect(manifest, timeout=60, isolation_level=None)
    out: dict[str, int] = {}
    try:
        db.wal(con)                                     # invariant 6: a manifest is WAL
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        top = con.execute("SELECT MAX(rowid) FROM documents").fetchone()[0] or 0
        if walked is not None:
            out.update(walked)
        marks = 0
        for start in range(0, top if walked is None else 0, max(1, window)):
            con.execute("BEGIN IMMEDIATE")
            try:
                marks += con.execute(SISTER_MARKS_SQL + " AND rowid>? AND rowid<=?",
                                     (start, start + window)).rowcount
                con.execute("COMMIT")
            except BaseException:
                con.execute("ROLLBACK")
                raise
        if walked is None:
            out["marks"] = marks
        if relayered and (walked is None or "unindexed" not in walked):
            unindexed = 0
            for start in range(0, top, max(1, window)):
                con.execute("BEGIN IMMEDIATE")
                try:
                    unindexed += con.execute(RELAYERED_SQL + " AND rowid>? AND rowid<=?",
                                             (start, start + window)).rowcount
                    con.execute("COMMIT")
                except BaseException:
                    con.execute("ROLLBACK")
                    raise
            out["unindexed"] = unindexed
        con.execute("BEGIN IMMEDIATE")
        try:
            if "validity" in tables:
                out["validity"] = con.execute("UPDATE validity SET synced=0 WHERE synced<>0").rowcount
            for t in SISTER_EMPTIED:
                if t in tables:
                    out[t] = con.execute(f"DELETE FROM {t}").rowcount
            out["control"] = con.execute(
                f"DELETE FROM control WHERE key IN ({','.join('?' for _ in SISTER_CONTROL)})"
                + "".join(" OR key LIKE ?" for _ in SISTER_CONTROL_PREFIXES),
                (*SISTER_CONTROL, *(p + "%" for p in SISTER_CONTROL_PREFIXES))).rowcount
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
    finally:
        con.close()
    return {k: v for k, v in out.items() if v}


def _checkpoint(manifest: Path) -> None:
    """Everything the WAL holds into the main file, the WAL truncated — the
    manifest is then one file, and the move cannot leave half of it behind."""
    con = sqlite3.connect(manifest, timeout=60)
    try:
        from app.store import db
        db.wal(con)                                     # invariant 6: a manifest is WAL
        busy, _log, _done = con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    finally:
        con.close()
    if busy:
        raise CodexError(f"{manifest}: the checkpoint could not complete (a reader or "
                         f"writer holds it); stop whatever uses the collection and retry")


# ---- G1 --------------------------------------------------------------------

#: A1b (RULE 1, 2026-10-10, pubmed): with `--keep producer:<archive>` the rows
#: that stay were made by the ARCHIVE'S producer (NCBI's MedCPT), by neither
#: Codex's encoder file, so the two Codexes' encoder weights may differ — the
#: old space named the GGUF conversion, the new the OpenVINO one, of the same
#: model. What proves the kept rows is `vectors-sample` at the target's
#: tolerance before use (03 §3.5), as for any carry. Query vectors are never
#: stored, so the query side's weights do not reach the table either.
WEIGHTS_WITH_KEEP = frozenset({"encoder.weights", "query.encoder.weights"})
#: A1h: what a carry from a collection holding no vector may change — the
#: encoder's side of the space (the engine is outside `space_differences`)
ENCODER_SIDE = frozenset({"encoder.weights", "dim", "dtype", "ctx", "cut", "pooling", "normalise",
                          "query.encoder.weights", "query.instruction", "document.instruction",
                          "epoch"})


#: what may differ under `--rebuilt` (A1c): the parser and the image that runs
#: it. Cleaning, layers, chunkers, slicing and the rest still agree, so a
#: document's chunks are a function of its title and sections alone
#: (invariant 3) — `content_hash` decides, per document, at `reconcile`.
RECORDS_REBUILT = frozenset({"parser", "toolchain.platform_image"})


def origin_only_adds(a: Codex, b: Codex) -> bool:
    """A1d: `b`'s origin is `a`'s with files added — every file `a`'s records
    were read from still declared exactly as before, the filters only widened
    — and nothing else changed but `form`, the sentence saying which form was
    taken (wikipedia parser 5: each run's page_props beside its dump)."""
    oa, ob = a.origin.to_dict(), b.origin.to_dict()
    sa, sb = dict(oa.pop("spec") or {}), dict(ob.pop("spec") or {})
    oa.pop("form", None)
    ob.pop("form", None)
    if oa != ob:
        return False
    fa, fb = sa.pop("files", None) or [], sb.pop("files", None) or []
    la, lb = sa.pop("filters", None) or [], sb.pop("filters", None) or []
    return (sa == sb and all(f in fb for f in fa) and all(x in lb for x in la)
            and len(fb) > len(fa))


def unembedded_why_not(lance: Path, manifest: Path) -> str | None:
    """Why the collection at `lance`/`manifest` holds vectors, or None when it
    holds none (A1h): no row in its vector table, no document marked
    embedded. Read-only; the table is opened only when it exists."""
    from app.engines import spaces
    rows = spaces.known_lance_rows(lance)
    if rows is None:
        return "its vector table cannot be read: not proven empty"
    if rows:
        return f"its vector table holds {rows} row(s)"
    con = sqlite3.connect(f"file:{manifest.as_posix()}?mode=ro", uri=True)
    try:
        if con.execute("SELECT 1 FROM documents WHERE embed_done > 0 LIMIT 1").fetchone():
            return "a document is marked embedded"
    finally:
        con.close()
    return None


#: where a carry keeps the target's own collection file it replaced
FILE_BEFORE_CARRY = ".toml.before-carry"


def carry_file(root, from_name: str, to_name: str, collection_id: str, *,
               log: Callable[[str], None] = print) -> str:
    """THE PREDECESSOR'S COLLECTION FILE, CARRIED (07 §7.8; the node,
    2026-11-19: gutenberg.next, carried --rebuilt, kept the file `create`
    writes — `slices = []`, `embed = "off"` — where gutenberg held
    "all"/"all", and was swapped into place so; München set both by hand). A
    re-creation of the SAME collection at a new parser (`rebuilt`, A1c) or a
    new cut (`recut`, A1e) holds what its predecessor held: every key of the
    predecessor's file, its codex the target's and `embed` "off" until the
    operator turns it on — `recreate.carried_file`, the rule `hold collection
    new --re-create`'s swap already follows. The target's own file is kept
    beside it (`FILE_BEFORE_CARRY`). A predecessor file that does not carry
    by its two lines is said, and left for the operator; never a guess."""
    from . import deposit, recreate
    src = deposit.held_file(Path(root), from_name)
    dst = deposit.held_file(Path(root), to_name)
    if not src.is_file():
        log(f"[carry] {to_name}: {from_name} has no collection file here ({src}); its own kept")
        return f"not carried: {from_name} has no collection file here"
    try:
        body, mode = recreate.carried_file(src.read_text(encoding="utf-8"), collection_id)
    except CodexError as e:
        log(f"[carry] {to_name}: its collection file is NOT carried — {e}; set it by hand from {src}")
        return f"not carried: {e}"
    if dst.is_file():
        if dst.read_text(encoding="utf-8") == body:
            return "carried (already)"
        os.replace(dst, dst.with_name(dst.name.removesuffix(".toml") + FILE_BEFORE_CARRY))
    tmp = dst.with_suffix(".toml.carry")
    tmp.write_text(body, encoding="utf-8")
    os.replace(tmp, dst)
    log(f"[carry] {to_name}: collection file carried from {from_name} (its slices, kinds, sharing, "
        f"encoder, reranker); embed \"off\" — {from_name} embedded {mode!r}: "
        f"`louise hold config apply {to_name} --set embed={mode}` after the swap")
    return f"carried from {from_name}; embed off (was {mode!r})"


def carry(root, from_ref: str, to_ref: str, *, copy: bool = False, apply: bool = False,
          keep: str | None = None, rebuilt: bool = False, recut: bool = False,
          resliced: bool = False, unembedded: bool = False, sister: bool = False,
          relayered: bool = False, rechunked: bool = False, index_groups: bool = True,
          log: Callable[[str], None] = print) -> dict[str, Any]:
    """Carry `from_ref`'s manifest, text index and vector table into `to_ref`
    (G1). `apply=False` checks everything and writes nothing.

    `rechunked` (A1k, adopted 2026-11-23; the shared legal space from
    `legal_article` 3 to 4, docs/notes/legal-chunker-v4.md): the target's
    Codex is the source's with its layers' chunker VERSION moved and nothing
    else that decides a record or the function — `record_differences` "layers"
    alone and `layers_version_only`, `space_differences` empty (nothing
    crossed: no query instruction, no cut). The source keeps everything
    (`copy` required) and its table must be its space's; the target is empty;
    with `apply`, this process holds both write locks. The manifest is copied
    as a relayered sister's (A1i's `_sister_reset`: every embed mark and
    version, every index mark and count, the chunk-hash holders, the queues,
    the bundles and the gate's state emptied), the catalogue index copied (a
    function of the same rows), the space re-pinned. No vector crosses here:
    `hold.rechunk.rekey` writes each one whose text the new version cuts
    again, under its new id, and marks a document embedded once all of its
    chunks carried. A second run after it finished changes nothing — the
    reset would undo the re-key's marks.

    `unembedded` (A1h, 2026-10-31; wikidata from jina-v3 to bge-m3, nothing
    embedded or published): the source holds NO vector, so the target's space
    may differ on the ENCODER'S side (`ENCODER_SIDE`: weights, dim, dtype,
    ctx, cut, pooling, normalisation, the query side, the epoch) — no vector
    depends on it. What cuts the chunks the text index and the manifest hold —
    the layers whole, their input forms, the cleaning — may not differ, and the
    records must be the same records; the manifest
    (its marks, the declined ones included) and the text index are functions
    of the records alone and move; the vector table does not (the target
    makes its own, of its own width). Its parts come from `hold records build
    <to> --records-from <from>`, so no snapshot is compared here. By the
    book, the target would discover, rdf and index 75.9 M documents again
    (~23 h on the node) to the same bytes.

    `sister` (A1i, 2026-11-08; normattiva-nemo, operator: "Make J"): case J
    of new-collection.md, a SISTER in another encoder space with the same
    records. As A1h — the encoder's side of the space may differ, what cuts
    the chunks may not, the records are the same records and its parts were
    seeded from the source's latest snapshot — but the source HOLDS vectors
    (its own space's) and keeps them: the copy is required, the vector table
    stays, and everything in the copied manifest that refers to the source's
    vectors is emptied (`_sister_reset`): every embed mark, the embed and
    verify queues, the chunk-hash holder table the cross-version carry reads,
    the bundles, their evidence and the chunk verification rows, the genesis
    imports, the validity columns' sync marks, and the gate's and the share
    paths' state. By the book the sister would discover, parse and index
    every record again to the same bytes.

    `relayered` (with `sister`, A1i amended 2026-11-08; normattiva-nemo cuts
    with the legal space's `legal_article`, her sister with `akn_article`):
    the sister's LAYERS differ too. The manifest's documents are functions of
    the records (discovery, the catalogue parse, `content_hash`, keys,
    validity) and are carried; what the layers cut is not — the text index
    stays behind, and every document's index marks and counts (`fts_done`,
    `fts_version`, `entity_version`, `chunks`, `tokens`, which the worker's
    index stage writes together) are emptied, so the worker cuts and indexes
    each document again with her layer. Her parts come from `hold records
    build <to> --records-from <from>` (02 §2.7 amended 2026-11-08: the same
    record bytes, a line carries no layer; its part's chunks cut again), so no
    snapshot is compared here.

    `resliced` (A1g, 2026-10-24; operator: a daughter with a new family map
    reuses "all the vectors and corpus of the mother"): the target differs
    only by its SLICING and cuts its parts by content (02 §2.2) — the same
    records, the same chunks, the same space, other parts. Its parts come
    from `hold records build <to> --records-from <from>` (the source's
    record lines, none parsed), so no snapshot is compared here; the
    coverage rows name the source's parts and are kept unkeyed.

    `rebuilt` (A1c, 2026-10-11): the target's records are BUILT, not seeded —
    its parser moved without moving cleaning or chunking (gutenberg's parser
    9: `origin_hash` over the catalogue entry too). The parser and the
    platform image may differ, no snapshot is compared here, and the carried
    state is unusable until `reconcile` has compared every document's
    `content_hash` in the two snapshots."""
    from . import collection as col
    from .seed import record_differences, records_slicing

    root = Path(root)
    from_name, src = col.resolve(root, from_ref, exact=True)
    to_name, to = col.resolve(root, to_ref, exact=True)
    # nothing is carried INTO a Codex whose records name a keyed unit and
    # which names no run to read it in (09 §9.5, §9.17; München, 2026-11-17)
    from . import origin_run
    origin_run.refuse_without_run(to, f"carry into {to_name} (nothing was written)")
    if rechunked and (sister or relayered or unembedded or resliced or rebuilt or keep or recut):
        raise CodexError("carry --rechunked moves the layers' version alone: no --sister, --relayered, "
                         "--unembedded, --resliced, --rebuilt, --keep or --recut with it")
    if rechunked and not copy:
        raise CodexError("carry --rechunked copies: the source keeps its manifest and its vectors, "
                         "which the re-key reads (hold/rechunk.py)")
    if rechunked and apply:
        refuse_without_locks(root, (from_name, to_name), "carry --rechunked")
    if sister and (unembedded or resliced or rebuilt or keep or recut):
        raise CodexError("carry --sister carries no vector: no --unembedded, --resliced, --rebuilt, "
                         "--keep or --recut with it")
    if sister and not copy:
        raise CodexError("carry --sister copies: the source keeps its manifest, index and vectors")
    if relayered and not sister:
        raise CodexError("carry --relayered is a sister's (A1i): with --sister only")
    if unembedded and (resliced or rebuilt or keep or recut):
        raise CodexError("carry --unembedded carries no vector: no --resliced, --rebuilt, --keep "
                         "or --recut with it")
    if resliced and (rebuilt or keep or recut):
        raise CodexError("carry --resliced moves the same records' vectors whole: no --rebuilt, "
                         "--keep or --recut with it")
    if resliced:
        from app.pack import slicing as sl
        if src.collection_id == to.collection_id:
            raise CodexError("carry: the source and the target are one collection")
        other = [d for d in record_differences(src, to) if d != "slicing"]
        if other or records_slicing(src) == records_slicing(to):
            raise CodexError(
                f"carry --resliced: {to.collection_id} and {src.collection_id} differ in "
                f"{', '.join(other) or 'nothing'} — only the slicing may differ (A1g); anything else "
                f"moves records or chunks, and nothing is carried")
        if sl.parts_rule_of(to.slicing) is None:
            raise CodexError(f"carry --resliced: {to_name} cuts its parts by count; a re-slice "
                             f"needs parts cut by content (02 §2.2) to equal a build from scratch")
    elif rebuilt:
        if src.collection_id == to.collection_id:
            raise CodexError("carry: the source and the target are one collection")
        other = [d for d in record_differences(src, to) if d not in RECORDS_REBUILT
                 and not (d == "origin" and origin_only_adds(src, to))]
        # the origin with the run pinned that the source's records were read
        # in (09 §9.17; wikidata parser 2 -> 3, whose live Codex names none)
        other = origin_run.admit_run_pin(root, from_name, src, to, other, "carry --rebuilt")
        if other:
            raise CodexError(
                f"carry --rebuilt: {to.collection_id} and {src.collection_id} differ in "
                f"{', '.join(other)} — only the parser and its image may differ (A1c), and "
                f"the origin only by files added beside the ones read (A1d); anything else "
                f"moves chunks, and nothing is carried")
    elif relayered:
        if src.collection_id == to.collection_id:
            raise CodexError("carry: the source and the target are one collection")
        # the facets too (02 §2.7 amended 2026-11-12): they write no record
        # byte and cut no chunk, and nothing derived from them is carried —
        # the facet index is the target's own, built from its snapshot
        other = [d for d in record_differences(src, to) if d != "layers"]
        if other:
            raise CodexError(
                f"carry --sister --relayered: {to.collection_id} and {src.collection_id} differ in "
                f"{', '.join(other)}, which decide record bytes (02 §2.7) — only the layers and the "
                f"facets may differ besides the encoder's side, and nothing is carried")
    elif rechunked:
        if src.collection_id == to.collection_id:
            raise CodexError("carry: the source and the target are one collection")
        other = [d for d in record_differences(src, to) if d != "layers"]
        if [f.to_dict() for f in src.facets] != [f.to_dict() for f in to.facets]:
            other.append("facets")
        if other:
            raise CodexError(
                f"carry --rechunked: {to.collection_id} and {src.collection_id} differ in "
                f"{', '.join(other)} — only the layers' chunker version may differ (A1k), and "
                f"nothing is carried")
        why = layers_version_only(src, to)
        if why:
            raise CodexError(f"carry --rechunked: {why} (A1k moves the chunker version alone); nothing "
                             f"is carried")
        fn = space_differences(src, to)
        if fn:
            raise CodexError(
                f"carry --rechunked: the spaces differ in {', '.join(fn)} as well: the vectors carried "
                f"by their text are the same function's only (A1k crosses nothing else); nothing is "
                f"carried")
    else:
        refuse_unless_same_records(src, to, "carry --sister" if sister else
                                   "carry --unembedded" if unembedded else "carry")
    diff = space_differences(src, to)
    if sister and src.space_id == to.space_id:
        raise CodexError("carry --sister: the two are in one space; a sister in her sister's space "
                         "carries the vectors too (`dev carry`, A1)")
    if unembedded or sister:
        # the text index is keyed on chunk ids and the manifest counts chunks:
        # what cuts them — the layers whole, their input forms, the cleaning —
        # must be the same; only the ENCODER's side may differ
        layer_side = [d for d in diff if d not in ENCODER_SIDE]
        same_layers = [(l.chunker.to_dict(), l.rule, l.form) for l in src.layers] == \
            [(l.chunker.to_dict(), l.rule, l.form) for l in to.layers]
        if relayered:
            # the layers may differ (nothing they cut is carried); the
            # cleaning, which the records' content hashes see, may not
            if same_layers:
                raise CodexError(f"carry --relayered: {from_name} and {to_name} cut alike; carry "
                                 f"her text index too (`--sister` alone)")
        elif not same_layers:
            layer_side.append("layers")
        if layer_side:
            raise CodexError(
                f"carry --{'sister' if sister else 'unembedded'}: {to.collection_id} and "
                f"{src.collection_id} differ in {', '.join(layer_side)}, which cut the chunks the text "
                f"index and the manifest hold (A1h/A1i admit the encoder's side only: "
                f"{', '.join(sorted(ENCODER_SIDE))})")
        if diff:
            log(f"[carry] {from_name} → {to_name}: the spaces differ in {', '.join(diff)}; "
                + (f"{from_name}'s vectors stay with it and none is carried (A1i)" if sister else
                   f"{from_name} holds no vector, so nothing carried depends on them (A1h)"))
        diff = []
    if keep:
        diff = [d for d in diff if d not in WEIGHTS_WITH_KEEP]
    if "query.instruction" in diff:
        # A1f (RULE 1, 2026-10-20): the instruction is prepended to QUERIES only
        # (embeddings._asked), so no row of the table depends on it; the target's
        # own calibration holds its query_vectors under the new instruction, and
        # its query runs are validated against those before the leg answers
        log(f"[carry] {from_name} → {to_name}: the query instruction differs "
            f"({src.space.query.instruction!r} → {to.space.query.instruction!r}); no stored "
            f"vector depends on it (A1f)")
        diff = [d for d in diff if d != "query.instruction"]
    if "cut" in diff:
        if not recut:
            raise CodexError(
                f"carry: {to_name} cuts by {to.space.cut or 'characters'} and {from_name} by "
                f"{src.space.cut or 'characters'}: the cut is part of the function (09 "
                f"§9.3). Only `--recut` (A1e) crosses it, keeping the rows both cuts make "
                f"alike and dropping the rest to be embedded again")
        if src.space.cut is not None or to.space.cut != TOKEN_CUT:
            raise CodexError(
                "carry --recut: from a space cut by characters into one cut by tokens, "
                "never the other way: a character cut is not reproducible (A1e)")
        diff = [d for d in diff if d != "cut"]
    elif recut:
        raise CodexError(f"carry --recut: {from_name} and {to_name} cut alike; there is "
                         f"nothing to recut")
    if diff:
        raise CodexError(
            f"carry: the spaces differ in {', '.join(diff)}. Amendment A1 lets a vector "
            f"table cross into a space that differs only by ENGINE or by a declared input "
            f"form (02 §2.4, 03 §3.5); any other difference is another function, and its "
            f"vectors are embedded again, never carried")
    if not (unembedded or sister or relayered or rechunked) and figures_side_lost(src, to):
        # the table crosses here, its `figures` rows with it (lance/ moves whole)
        raise CodexError(
            f"carry: {from_name} embeds its figures and {to_name} embeds them "
            + ("with another projector or input rule" if to.space.figures is not None else "not at all")
            + f": {from_name}'s figure vectors, which lie in the table that would cross, are "
            f"another function's there. A1m admits a figures side ADDED, never one changed or "
            f"removed (02 §2.4, invariant 1); no carry drops them to be embedded again. Nothing "
            f"is carried")
    if not rebuilt and not resliced and not unembedded and not relayered and not rechunked:
        a, b = latest_snapshot(root, from_name), latest_snapshot(root, to_name)
        if _part_entries(a) != _part_entries(b):
            raise CodexError(
                f"carry: {to_name}'s latest snapshot ({b.snapshot_id}) does not name the parts "
                f"{from_name}'s ({a.snapshot_id}) names — seed it first "
                f"(`hold snapshot create {to_name} --shards-from {from_name}`)")

    # A1f: the target admits the source's space (only the query instruction
    # was added) — its bundles, coverage rows and seeder state are the
    # target's too, by the book, and travel with the table
    shares = src.space_id != to.space_id and src.space_id in (getattr(to, "admitted_spaces", ()) or ())
    # the SAME space, not A1f: the source's rows are provenance, kept unkeyed (2026-10-22)
    same = src.space_id == to.space_id
    sp, tp = _paths(root, from_name), _paths(root, to_name)
    marker = tp["state"] / MARKER
    claim = {"from": src.collection_id, "to": to.collection_id,
             "mode": "copy" if copy else "move"}
    if rebuilt:
        claim["rebuilt"] = True
    if resliced:
        claim["resliced"] = True
    if unembedded:
        claim["unembedded"] = True
    if sister:
        claim["sister"] = True
    if relayered:
        claim["relayered"] = True
    if rechunked:
        claim["rechunked"] = True
    held = json.loads(marker.read_text(encoding="utf-8")) if marker.is_file() else None
    if held is not None and {k: held.get(k) for k in claim} != claim:
        raise CodexError(f"{marker} records another carry ({held}); this one is {claim}")

    plan: dict[str, Any] = {**claim, "from_name": from_name, "to_name": to_name,
                            "space_id": to.space_id, "apply": apply}
    # THE RUN TRAVELS WITH THE MANIFEST (München, 2026-12-14): the manifest was
    # discovered in the run the source holds now — a snapshot's, or an update's
    # moved run that no snapshot names yet — and a `--rebuilt` target has no
    # snapshot of its own to say it. Recorded in the target's marker, where
    # `origin_run.current_run` reads it (`carried_run`); a rerun of a finished
    # carry records it too (wikipedia.next's, carried before this)
    plan["run"] = origin_run.current_run(root, from_name, src) if origin_run.is_dated(src) else None
    if rechunked and held is not None and held.get("done"):
        # A1k: the re-key marks documents embedded after this carry; its reset
        # run again would undo them. The re-key resumes from its own cursor
        log(f"[carry] {from_name} → {to_name}: the manifest was carried earlier (--rechunked); "
            f"the re-key resumes from its cursor")
        return {**plan, "carried": "earlier"}
    if held is None:
        if not sp["manifest"].is_file():
            raise CodexError(f"carry: {from_name} has no manifest at {sp['manifest']}")
        from app.hold import chunk_text, text_index
        why = None if copy else chunk_text.depends(root, from_name, "carry")
        if why:
            # her table MOVES with a carry that does not copy: never from under a
            # sister who reads her chunk texts there by her name (B2)
            raise CodexError(why)
        reads = [] if copy else text_index.readers(root, from_name)
        if reads:
            # its text index MOVES with a carry that does not copy: never from
            # under a sister who reads it where it lies (as `rename` refuses)
            raise CodexError(f"carry: {', '.join(reads)} reads {from_name}'s text index where it lies "
                             f"({from_name}/index); `louise hold collection unshare` each first, or carry "
                             f"with --copy; nothing was changed")
        refuse_unless_pinned(sp["lance"], sp["manifest"], src, from_name)
        if unembedded:
            why = unembedded_why_not(sp["lance"], sp["manifest"])
            if why:
                raise CodexError(
                    f"carry --unembedded: {from_name} holds vectors ({why}); they are its "
                    f"space's, and a carry across spaces never moves one (A1h). Without "
                    f"vectors, nothing carried depends on the space")
        docs = _documents(tp["manifest"])
        busy = [k for k in ("index", "lance") if not _empty_dir(tp[k])]
        if docs or busy:
            raise CodexError(
                f"carry: {to_name} is not empty ({'its manifest holds documents' if docs else ''}"
                f"{', ' if docs and busy else ''}{', '.join(busy)}); a carry never overwrites")
        plan["documents"] = _documents(sp["manifest"])
        plan["origin"] = share_origin(root, from_name, to_name, apply=False)["origin"]
        if not apply:
            log(f"[carry] {from_name} → {to_name}: origin {plan['origin']}"
                + (f"; the run it holds, {plan['run']}, held by {to_name} from the carry on" if plan["run"] else ""))
            plan["derived"] = derived_state(root, from_name, to_name, src, to, rebuilt=rebuilt,
                                            apply=False, log=log)
            log(f"[carry] {from_name} → {to_name}: would {claim['mode']} the manifest "
                f"({plan['documents']} documents), index/"
                + (" (no vector: the target makes its own table, A1h)" if unembedded else
                   " (no vector: the source keeps its own, the target embeds in its space, A1i)"
                   if sister else " (its catalogue alone; then the re-key writes every vector whose "
                   "text the new version cuts again under its new id, A1k)" if rechunked else
                   " and lance/")
                + (", state/bundles and state/share — the bundles, coverage rows and torrents "
                   "too (A1f: the same document vectors)" if shares and not copy else "")
                + f", and re-pin to {to.space_id[:23]}…; nothing written (--yes)")
            return plan
        _checkpoint(sp["manifest"])
        _remove_target_manifest(tp["manifest"], to_name)   # an empty target's own manifest goes
        tp["state"].mkdir(parents=True, exist_ok=True)
        # what was already broken at the source, asked before the first byte
        # moves and kept in the marker for a run that resumes (`change.held_to`,
        # at the end: a carry answers for what it lost, not for what it met)
        marker.write_text(json.dumps({**claim, BROKEN_BEFORE: sorted(change.known(Path(root), from_name))},
                                     sort_keys=True), encoding="utf-8")
    elif not apply:
        log(f"[carry] {from_name} → {to_name}: begun earlier; --yes finishes it")
        return {**plan, "begun": True}
    try:
        met = frozenset(json.loads(marker.read_text(encoding="utf-8")).get(BROKEN_BEFORE) or ())
    except (OSError, ValueError):
        met = frozenset()

    done: dict[str, Any] = {}
    reader, joins = (False, None) if sister or relayered or rechunked else \
        _reader_join(root, from_name, to_name)
    # A1h: no vector crosses spaces; the target's table is its own, of its width
    # (A1k: the re-key writes the target's, row by row; its text index is cut again)
    for k in (() if relayered or rechunked else ("index",) if unembedded or sister else ("lance", "index")):
        if k == "index" and sister:
            # a sister's text index is her sister's byte for byte: READ
            # WHERE IT LIES, never copied nor linked (operator, 2026-11-10:
            # sisters share one text index; 2026-11-27: no hard link,
            # app/hold/text_index.py) — `index_groups` False, the caller places
            # her (`text_index.share`); True, their identities
            # differ and she holds a copy of her own
            done[k] = _sister_index(sp[k], tp[k], groups=index_groups)
            continue
        if k == "index" and reader:
            # the source reads a sister's index: its own directory holds no
            # language group. The target reads the same one where the
            # identities agree (`text_index.share`, after the manifest),
            # else it holds a copy of the groups, from wherever they lie
            done[k] = _sister_index(sp[k], tp[k], groups=joins is None)
            continue
        done[k] = _transfer(sp[k], tp[k], copy=copy)
        if k == "lance":
            # a reader's NULL texts move with her table: so does the record of
            # the table they are read from (B2, app/hold/chunk_text.py)
            from app.hold import chunk_text
            if chunk_text.carry_record(Path(root), from_name, to_name):
                done["chunk_text"] = "her record carried"
    if "index" in done and [f.to_dict() for f in src.facets] != [f.to_dict() for f in to.facets]:
        # THE FACETS ARE THE TARGET'S OWN (architecture session, 2026-11-11):
        # the copied index carries the source's facet counts and its marker,
        # which matches the same snapshot; without it the maintainer counts
        # the target's own facets at its next pass
        from app.ask import facets as ask_facets
        ask_facets.marker_path(tp["index"]).unlink(missing_ok=True)
        # said, so a proof of the copy leaves out the one file the carry
        # took out (recreate.prove_copy; legi F, 2026-11-13)
        done["dropped"] = [f"index/{ask_facets.CACHE}/{ask_facets.MARKER}"]
    if relayered:
        done["index"] = "not carried (her layers cut other chunks: the worker indexes, A1i)"
    if rechunked:
        # the text index stores chunk ids, so it is cut again; the catalogue
        # (title, authors, subjects by `documents.rowid`, app/store/catalog.py) is a
        # function of the manifest rows copied with it: the same bytes (RULE 1)
        done["index"] = _carry_catalogue(sp["index"], tp["index"])
    if not copy:
        # a source whose table was in the build area keeps a link to nothing
        from app.store import vector_place
        link = vector_place.table_dir(root, from_name)
        if link.is_symlink() and not link.exists():
            link.unlink()
    # Moving: the companions before the main file — the main file in place is
    # what says the manifest arrived — so none is left beside a source that no
    # longer has its database. After the checkpoint the WAL is empty, so a copy
    # takes the main file alone (a copied `-shm` would describe another file).
    if not copy:
        for suffix in _COMPANIONS:
            _transfer(Path(f"{sp['manifest']}{suffix}"), Path(f"{tp['manifest']}{suffix}"),
                      copy=False)
    # A MANIFEST AT THE TARGET IS NOT PROOF OF AN EARLIER COPY (2026-10-13):
    # the worker created an empty one in normattiva-1861 two seconds after
    # this carry removed it, `_transfer` called it "present", and the copy
    # never happened — 318,349 documents' marks lost; moving, the SOURCE's
    # manifest would have been deleted as "an interrupted move". A target
    # manifest holding fewer documents than the source's is a stray, removed
    # with its companions, and the source is transferred.
    src_docs = _documents(sp["manifest"]) if sp["manifest"].is_file() else None
    # A MOVED SOURCE'S STRAY (2026-10-19, pubmed → pubmed-v8): after the move a
    # restart opened the source collection, whose file still names it, and
    # db.connect made it an empty manifest. Resumed, the move had happened —
    # the target holds the documents — and `_transfer` below removes the empty
    # file, moving: there is nothing to compare the target with.
    if (not copy and held is not None and src_docs == 0 and tp["manifest"].is_file()
            and (_documents(tp["manifest"]) or 0) > 0):
        log(f"[carry] {from_name}: an empty manifest appeared after its move (another "
            f"opener?); removed, the move stands")
        src_docs = None
    if src_docs and tp["manifest"].is_file() and (_documents(tp["manifest"]) or 0) < src_docs:
        stray = _documents(tp["manifest"]) or 0
        _remove_target_manifest(tp["manifest"], to_name)
        log(f"[carry] {to_name}: a manifest of {stray} document(s) appeared at the target meanwhile "
            f"(another writer?); replaced by {from_name}'s")
    done["manifest"] = _transfer(sp["manifest"], tp["manifest"], copy=copy)
    if not tp["manifest"].is_file():
        raise CodexError(f"carry: {tp['manifest']} is missing after the transfer")
    if src_docs is not None and _documents(tp["manifest"]) != src_docs:
        raise CarryMismatch(
            f"carry: {tp['manifest']} holds {_documents(tp['manifest'])} document(s) and "
            f"{from_name}'s manifest {src_docs}: the copy is not the source's. Nothing is "
            f"marked done; pause both collections and run the carry again")
    # placed once the manifest is hers: `share` reconciles her marks
    if joins is not None:
        from app.hold import text_index
        joined = text_index.share(Path(root), from_name, to_name, joins, log=log)
        done["index"] = f"{done.get('index')}; reads {joined}, as {from_name} did"
        log(f"[carry] {to_name} reads {joined}, as {from_name} did")
    # the copied paths read the source's corpus through the TARGET's own link
    # (share_origin: Normattiva on parser 10, 2026-11-15)
    # ONE WALK (München, 2026-12-16, wikipedia-nemo: a second 50-min read of an
    # 88 GB manifest): a sister's marks are written by the re-root's own walk
    reset_in_walk = sister_walk(relayered=relayered or rechunked) if (sister or rechunked) else ()
    plan["origin"] = share_origin(root, from_name, to_name, log=log, also=reset_in_walk)
    walked = plan["origin"].pop("also", None) or None
    if walked is not None and "marks" not in walked:
        walked = None                                   # the walk did not reach documents: the reset walks
    # and what is derived from that corpus, the space and the manifest, where
    # what it is keyed on is the target's too (München, 2026-11-17: by hand)
    plan["derived"] = derived_state(root, from_name, to_name, src, to, rebuilt=rebuilt, apply=True, log=log)
    if sister or rechunked:
        # A1i: the source's vectors stayed with it; nothing in the copy may
        # still say this collection holds one (A1k: until the re-key writes
        # them under their new ids and marks each document whose every chunk
        # it carried — in the safe direction, a mark only after its rows)
        plan["reset"] = _sister_reset(tp["manifest"], relayered=relayered or rechunked, walked=walked,
                                      log=lambda m: log(f"[carry] {to_name}: {m}"))
        log(f"[carry] {to_name}: nothing of {from_name}'s vectors is said held here: "
            + ", ".join(f"{k} {v}" for k, v in plan["reset"].items())
            + (" (A1k: the re-key follows)" if rechunked else " (A1i)"))
    if unembedded:
        # A1h: the source holds NO vector (`unembedded_why_not` proved it), so
        # no document of the target holds an earlier version's vectors,
        # whatever `embed_version` its marks kept. Kept, it painted every
        # document the source had embedded once and then wiped grey on the
        # card — "searched until re-embedded" — for plain waiting work:
        # wikidata's 458,636 after its re-creation (München, 2026-11-07).
        # The declined (-1) keep theirs. Repeatable: a second run finds none.
        plan["versions_cleared"] = _clear_versions(
            tp["manifest"], log=lambda m: log(f"[carry] {to_name}: {m}"))
        log(f"[carry] {to_name}: {plan['versions_cleared']} document(s) not embedded set to "
            f"embed_version 0 — {from_name} held no vector, so none holds an earlier version (A1h)")

    if shares and not copy:
        for k in SHARED_STATE:
            done[k] = _move_state(sp["state"] / k, tp["state"] / k)
        _rekey_union(tp["state"] / "share", cov_prefix(src), cov_prefix(to))
    elif shares:
        log(f"[carry] {from_name} → {to_name}: --copy leaves state/bundles and state/share with "
            f"{from_name}; the coverage rows are carried")
    elif same and not sister:
        sb, tb = sp["state"] / "bundles", tp["state"] / "bundles"
        done["bundles"] = (_move_state(sb, tb) if not copy
                           else "copied " + json.dumps(_copy_files(sb, tb, f"copying {from_name}'s bundle "
                                                                      f"tree into {to_name}"), sort_keys=True))
    cleared = _repin(tp["manifest"], src, to, keep_coverage=shares, keep_unkeyed=same and not shares)
    plan.update(done=done, coverage_rows_cleared=cleared, documents=_documents(tp["manifest"]))
    final = {**claim, "done": True, BROKEN_BEFORE: sorted(met)}
    if plan["run"]:
        final["run"] = plan["run"]
    if same and not shares:
        final.update(same_space=True, predecessors=_predecessors_of(sp["state"], src.collection_id))
    marker.write_text(json.dumps(final, sort_keys=True), encoding="utf-8")
    if rebuilt or recut or rechunked:
        plan["collection_file"] = carry_file(root, from_name, to_name, to.collection_id, log=log)
    log(f"[carry] {from_name} → {to_name}: manifest {done['manifest']}, index/ "
        f"{done['index']}, lance/ "
        + done.get('lance', 'not carried (A1i)' if sister else
                   'written by the re-key, row by row (A1k)' if rechunked else 'not carried (A1h)')
        + (f", state/bundles {done.get('bundles')}, state/share {done.get('share')}" if shares and not copy else "")
        + f"; space re-pinned to {to.space_id[:23]}…; {cleared} coverage row(s) of {from_name} "
        + ("re-keyed to it (A1f)" if shares else "kept unkeyed (provenance, never its coverage)"
           if same else "cleared") + ". Before "
        + (f"use: `hold records build {to_name}`, `hold snapshot create {to_name}`, then "
           f"`dev carry {from_name} {to_name} --reconcile` (A1c) — or, where {from_name} "
           f"holds no records, `dev carry {from_name} {to_name} --resign` (A1d)" if rebuilt else
           f"use: `hold records build {to_name} --records-from {from_name}` (its parts, from "
           f"{from_name}'s record lines), `hold snapshot create {to_name}` (A1g)" if resliced else
           f"use: `hold records build {to_name} --records-from {from_name}`, `hold snapshot "
           f"create {to_name}`; its documents are embedded in its own space (A1h)" if unembedded else
           f"use: `hold records build {to_name} --records-from {from_name}` (her parts, cut by "
           f"her layers), `hold snapshot create {to_name}`, then her CPU reference and gate (`hold "
           f"collection new`, case J); the worker indexes every document again (A1i)" if relayered else
           f"use: its CPU reference and gate (`hold collection new`, case J); its documents are "
           f"embedded in its own space (A1i)" if sister else
           f"use: the re-key (`dev carry {from_name} {to_name} --rechunked --yes`), the gate for "
           f"{to_name}'s space and `hold check {to_name} --checks vectors-sample` (A1k)" if rechunked else
           f"use: `hold check {to_name} --checks vectors-sample` (amendment A1)"))
    if not sister:
        # THE END OF A REMAKE (app/hold/change.py `held_to`): what the
        # target's marks say is where it reads it. A sister's index is placed
        # by her caller after this returns (`louise._form_text_index`), which
        # asks the same there
        change.held_to(Path(root), [to_name, *([from_name] if copy else [])],
                       verb=f"carry {from_name} → {to_name}", known=met)
    return plan


def _carry_catalogue(src_index: Path, dst_index: Path) -> str:
    """The source's catalogue index (`index/_catalog`, app/store/catalog.py) copied
    whole into the target's `index/` — a reflink where the filesystem has one,
    to a hidden name renamed into place, so a stop leaves it whole or absent.
    Repeatable: one already there is an earlier run's."""
    from app.store import catalog
    src, dst = src_index / catalog.DIRNAME, dst_index / catalog.DIRNAME
    if dst.exists():
        return "catalogue present"
    if not src.is_dir():
        return "no catalogue to carry: the maintainer builds it"
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.carry")
    if tmp.exists():
        shutil.rmtree(tmp)
    _copy_tree(src, tmp)
    os.replace(tmp, dst)
    return "catalogue copied; the text index is cut again (A1k)"


# ---- the derived state a successor takes (RULE 1, 2026-11-17) ---------------

#: WHAT A COLLECTION KEEPS UNDER `state/`, and whether its successor takes it —
#: the inventory behind `derived_state` (München, 2026-11-17, copied the first
#: two by hand before forgetting the old wikipedia). By what each is keyed on:
#:
#:   cpu-reference/<role>/<run>.json  the CPU twin's vectors of the calibration
#:       set: keyed on the role, the twin's run, the weights and the set, and a
#:       function of the space's encoder side (window, instruction). CARRIED in
#:       the same space with the same calibration set, each file read back
#:       against its digest first.
#:   wikipedia-archive-ids/*.npy  the archive's article ids per shard: keyed on
#:       the shard's physical identity, mtime and size (by its walked path,
#:       which holds the collection's name, until 2026-11-17). CARRIED, by the
#:       plugin (`carry_state`), for each shard the corpus holds as it is now.
#:   <plugin>_scan_cursor.json, <plugin>-<route>_scan_cursor.json  which
#:       containers the manifest beside it holds, keyed corpus-relative on
#:       (mtime, size): CARRIED with the manifest when the parser did not move.
#:       Discovery is the parser's, and a cursor would make the target skip its
#:       own (`--rebuilt`'s `--resign` re-signs by it): not carried then.
#:   legi_scan_cursor.json, legi_ids.sqlite  legi's: they hold ABSOLUTE paths,
#:       under `<root>/<name>/origin/`, so they name the collection: not carried
#:       (the target's first scan writes its own).
#:   calibration/  the gate's signed statements: not carried — a statement is
#:       the SPACE's, and `runs.statements_for_space` already takes (and keeps)
#:       one another collection of the space holds.
#:   attestations/, anchor/, pointer/  keyed on the collection_id, which moved.
#:   build/  the records build's staging (its database holds a row per record:
#:       12 GB for wikipedia): the target's build or `hold records carry` seeds
#:       its own from it; it goes with the source's `forget`.
#:   ack.json  `recreate.carry_ack` (the same terms text).
#:   carry.json, line-carry.json, rename.json, update.json, reconcile-content
#:       .sqlite  a pass's own markers and work files, never another's.
#:   genesis/<archive>/  an archive's download staging, tied to the manifest's
#:       genesis_imports rows; backend_baseline-<name>.json  a version-2 gate's,
#:       keyed on the name: neither carried.
DERIVED = ("cpu-reference", "archive ids (the plugin's carry_state)", "scan cursors")


def _carry_cpu_reference(root: Path, from_name: str, to_name: str, src: Codex, to: Codex, *,
                         apply: bool) -> dict[str, Any]:
    """THE REFERENCE IS THE MODEL'S, NOT THE COLLECTION'S (operator,
    2026-11-22): nothing is copied, nothing written. The node's store holds
    it by its key (app/rage/reference.py), where the new one's gate finds it
    — the same space, the same key. What the old collection kept before the
    store (2026-11-06) is said, held to the store (`legacy`): a copy the
    store does not hold is never filed under a key it does not name."""
    from app.rage import reference as rage_reference
    out: dict[str, Any] = {"carried": 0, "present": 0, "refused": []}
    if src.space is None or to.space is None:
        return {**out, "why": "not carried: the spaces differ, and the reference is the space's encoder's"}
    if src.space_id != to.space_id and (space_differences(src, to) or layers_version_only(src, to)):
        # A1k: two spaces that differ by the layers' chunker version alone have
        # one encoder side, so one reference — under the store's one key (the
        # encoder side and the calibration set, checked below)
        return {**out, "why": "not carried: the spaces differ, and the reference is the space's encoder's"}
    if src.space.calibration.set != to.space.calibration.set:
        return {**out, "why": f"not carried: the calibration set moved ({src.space.calibration.set[:23]}… → "
                              f"{to.space.calibration.set[:23]}…), and the reference is of the set"}
    got = rage_reference.legacy(Path(root), from_name, src)
    return {**out, "present": got["identical"], "unproven": got["unproven"], "differs": got["differs"],
            "refused": got["refused"],
            "why": "the node's store holds it by its key: nothing to copy into the collection"}


def _carry_cursors(root: Path, from_name: str, to_name: str, src: Codex, to: Codex, *,
                   rebuilt: bool, apply: bool) -> dict[str, Any]:
    sd, td = Path(root) / from_name / "state", Path(root) / to_name / "state"
    names = sorted(p.name for p in [sd / f"{src.plugin}_scan_cursor.json",
                                    *sd.glob(f"{src.plugin}-*_scan_cursor.json")] if p.is_file())
    if not names:
        return {"carried": [], "why": "none kept"}
    if rebuilt or src.plugin != to.plugin:
        return {"carried": [], "why": "not carried: the parser moved, and discovery is the parser's — the "
                                      "target scans once by its own"}
    carried = []
    for n in names:
        if (td / n).is_file() and (td / n).read_bytes() == (sd / n).read_bytes():
            continue
        carried.append(n)
        if apply:
            td.mkdir(parents=True, exist_ok=True)
            tmp = td / f".{n}.{os.getpid()}.tmp"
            shutil.copyfile(sd / n, tmp)
            os.replace(tmp, td / n)
    return {"carried": carried}


def derived_state(root, from_name: str, to_name: str, src: Codex, to: Codex, *, rebuilt: bool = False,
                  apply: bool = False, log: Callable[[str], None] = print) -> dict[str, Any]:
    """THE DERIVED STATE THE TARGET TAKES (RULE 1: reuse bytes that are
    provably identical): what the inventory above names CARRIED, each only
    where what it is keyed on is the target's too. Copied, never moved — the
    source keeps its own until it is forgotten. Run after the target's origin
    is the source's (`share_origin`), so the shards each cache names are the
    ones the target reads. `apply=False` counts and writes nothing."""
    from app.engines import collections as collections_mod
    root = Path(root)
    out: dict[str, Any] = {
        "cpu-reference": _carry_cpu_reference(root, from_name, to_name, src, to, apply=apply),
        "scan cursors": _carry_cursors(root, from_name, to_name, src, to, rebuilt=rebuilt, apply=apply)}
    plugin = collections_mod.PLUGIN_REGISTRY.get(to.plugin)
    hook = getattr(plugin, "carry_state", None)
    corpus = root / from_name / "origin"
    if hook is not None and corpus.exists():
        out.update(hook(corpus, root / from_name / "state", root / to_name / "state", apply=apply))
    verb = "carried" if apply else "would carry"
    said = []
    for k, v in out.items():
        n = v.get("carried")
        n = len(n) if isinstance(n, list) else n
        said.append(f"{k} {n}" + (f" ({v['why']})" if v.get("why") else "")
                    + (f", {len(v['unproven'])} kept by the collection alone, not in the node's store"
                       if v.get("unproven") else "")
                    + (f", {v['present']} already there" if v.get("present") else "")
                    + (f", {v['stale']} of shards no longer there left" if v.get("stale") else "")
                    + (f", {len(v['refused'])} refused" if v.get("refused") else ""))
    log(f"[carry] {from_name} → {to_name}: derived state {verb}: " + "; ".join(said))
    return out


# ---- A1c: reconcile a rebuilt target --------------------------------------

RECONCILE_KEY = "carry_reconcile"
#: a document's marks, reset where what the worker derived from its own parse
#: is the old parser's (2026-11-19): the rdf stage writes its validity and
#: catalogue rows again, the fts stage its text-index rows (delete-then-
#: insert, keyed on the document); its vectors are reconcile's to keep or not
REDERIVE_MARKS = "rdf_done=0, fts_done=0"


def _content_of(root: Path, name: str) -> dict[str, tuple[str, str | None]]:
    """uid → (content_hash, origin_hash) over the latest snapshot's records.
    One entry per record: 79k for gutenberg, a few MB."""
    from app.pack import records as pack_records
    from . import collection as col
    snap = latest_snapshot(root, name)
    d = col.shard_dir_of(root, name)
    out: dict[str, tuple[str, str | None]] = {}
    for s in snap.shards:
        for r in pack_records.iter_records(d / s.path):
            out[r["uid"]] = (r.get("content_hash"), r.get("origin_hash"))
    return out


#: THE RECONCILE'S CONTENT MAPS, ON DISK (München, 2026-11-09): held as two
#: dicts, pubmed's two snapshots — 41 M records each — grew one process to
#: 20 GB and the pass was OOM-killed twice at its 20 GB cap, an hour in
#: each time. uid → the content_hash's 16-byte digest and the origin_hash,
#: per side, in this side table under the target's state, filled one
#: snapshot part at a time by the parse pool (`parallel.each_part`, the
#: multi-core rule), resumable at a part, read a window at a time by uid,
#: and deleted once the reconcile is done. Memory: one part and one window.
CONTENT_DB = "reconcile-content.sqlite"
#: the sides of the side table
_BEFORE, _AFTER = 0, 1


def _digest(v: str | None) -> bytes | None:
    """A content_hash, compared by its 128-bit BLAKE2b digest (equality only;
    a collision is ~2^-64 at 2^32 records): None stays None, so two records
    without one compare equal, as the strings did."""
    import hashlib
    return None if v is None else hashlib.blake2b(v.encode("utf-8"), digest_size=16).digest()


#: a record's provenance, not what its parse gave (`_parsed_digest`)
_PROVENANCE = ("origin", "origin_hash", "content_hash")


def _parsed_digest(r: dict) -> bytes:
    """What the PARSE gave a record — every field but its provenance — as a
    digest (2026-11-19, the A1c defect: NeuRIS5's provisional starts live in
    `extra`, outside `content_hash`, and the worker's validity and text-index
    rows, derived from its own parse, kept parser 4's: 51 documents out of
    the in-force filter, Normattiva ~1.5 % with parser 9's "— null"
    headings in its text index)."""
    line = {k: v for k, v in r.items() if k not in _PROVENANCE}
    return _digest(json.dumps(line, sort_keys=True, ensure_ascii=False, separators=(",", ":"))) or b""


def _part_content(path: str, with_origin: bool) -> list[tuple[str, bytes | None, str | None, bytes]]:
    """One part's (uid, content digest, origin_hash — the target's only: the
    source's is never read —, parse digest), in the part's order — a pool
    task (`parallel.each_part`), module-level so it pickles."""
    from app.pack import records as pack_records
    return [(r["uid"], _digest(r.get("content_hash")), r.get("origin_hash") if with_origin else None,
             _parsed_digest(r))
            for r in pack_records.iter_records(Path(path))]


def _content_table(root: Path, from_name: str, to_name: str, log: Callable[[str], None]) -> Path:
    """The side table for this pair's latest snapshots, filled (resumably);
    another pair's or snapshot's is started afresh."""
    from app.engines import parallel

    from . import collection as col
    path = _paths(root, to_name)["state"] / CONTENT_DB
    sides = ((_BEFORE, from_name, latest_snapshot(root, from_name)),
             (_AFTER, to_name, latest_snapshot(root, to_name)))
    # "v2": the parse digest (`lh`) beside the content; a table of v1 is made again
    key = json.dumps(["v2"] + [[n, s.snapshot_id] for _side, n, s in sides])
    con = sqlite3.connect(path)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")      # derived: re-made from the snapshots
        con.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
        held = con.execute("SELECT v FROM meta WHERE k='for'").fetchone()
        if held is not None and held[0] != key:
            con.execute("DROP TABLE IF EXISTS content")
            con.execute("DROP TABLE IF EXISTS parts")
        con.execute("INSERT OR REPLACE INTO meta VALUES('for', ?)", (key,))
        con.execute("CREATE TABLE IF NOT EXISTS content(side INTEGER, uid TEXT, ch BLOB, oh TEXT, lh BLOB, "
                    "PRIMARY KEY(side, uid)) WITHOUT ROWID")
        con.execute("CREATE TABLE IF NOT EXISTS parts(side INTEGER, path TEXT, "
                    "PRIMARY KEY(side, path)) WITHOUT ROWID")
        con.commit()
        for side, name, snap in sides:
            d = col.shard_dir_of(root, name)
            done = {p for (p,) in con.execute("SELECT path FROM parts WHERE side=?", (side,))}
            todo = [sh.path for sh in snap.shards if sh.path not in done]
            if todo:
                log(f"[carry] {to_name}: reading {len(todo)} of {len(snap.shards)} part(s) of "
                    f"{name}'s snapshot {snap.snapshot_id} into {path.name}")
            t0 = time.monotonic()
            tasks = [(str(d / p), side == _AFTER) for p in todo]
            for n, (part, rows) in enumerate(zip(todo, parallel.each_part(_part_content, tasks)), 1):
                con.execute("BEGIN")
                con.executemany("INSERT OR REPLACE INTO content VALUES(?,?,?,?,?)",
                                [(side, u, ch, oh, lh) for u, ch, oh, lh in rows])
                # OR REPLACE: a dry run and the run fill the same derived table
                con.execute("INSERT OR REPLACE INTO parts VALUES(?,?)", (side, part))
                con.execute("COMMIT")
                if n % 200 == 0:
                    log(f"[carry] {to_name}: {n} of {len(todo)} part(s) of {name} read "
                        f"({time.monotonic() - t0:.0f} s)")
    finally:
        con.close()
    return path


def _content_window(con, side: int, uids: list[str]) -> dict[str, tuple[bytes | None, str | None, bytes | None]]:
    out: dict[str, tuple[bytes | None, str | None, bytes | None]] = {}
    for i in range(0, len(uids), 500):
        part = uids[i:i + 500]
        for u, ch, oh, lh in con.execute(
                f"SELECT uid, ch, oh, lh FROM content WHERE side=? AND uid IN ({','.join('?' * len(part))})",
                [side, *part]):
            out[u] = (ch, oh, lh)
    return out


def _cursor(con, key: str, pair: list[str], fresh: dict[str, Any]) -> dict[str, Any]:
    """A resumable pass's cursor in the manifest's `control` table, valid only
    for the collections it was written for: a manifest is COPIED by a carry,
    and gutenberg's parser-10 reconcile (2026-10-22) read the parser-9 one's
    finished cursor from the copy and did nothing — "done", with the old
    pass's counts. A cursor naming another pair, or none, starts over."""
    from app.store import db
    state = json.loads(db.get_control(con, key) or "{}")
    if state.get("pair") != pair:
        state = {**fresh, "pair": pair}
    return state


@dataclass(frozen=True)
class _Judged:
    """One window of manifest rows judged against the two snapshots: what
    the reconcile does to each, and what its dry run counts — ONE judgment,
    so the counts a dry run shows are the pass's own."""
    rows: list                      # the window less its degraded rows
    degraded: int
    same: set[str]                  # keep their vectors
    stale: list                     # lose them, marked to embed again — the declined stay declined
    rehash: list[tuple[str, str]]   # (origin_hash, uid): txt_hash moves
    rederive: list[str]             # derived again at the target's parser


def _judge(rows: list, side: sqlite3.Connection) -> _Judged:
    from app.store import db
    # A DEGRADED DOCUMENT IS LEFT AS IT IS (operator, 2026-12-13: "Keep
    # the old embeddings as long as the updated articles are not
    # re-embedded"): out of the target's records by its own rule, not
    # gone — its vectors answer for the document in its place until
    # that one is embedded (app/ask/superseded.py), and its marks are
    # already reset. Wikipedia's archive pages at parser 7.
    degraded = sum(1 for r in rows if r["in_scope"] == db.SCOPE_DEGRADED)
    rows = [r for r in rows if r["in_scope"] != db.SCOPE_DEGRADED]
    uids = [r["uid"] for r in rows]
    before, after = _content_window(side, _BEFORE, uids), _content_window(side, _AFTER, uids)
    same = {r["uid"] for r in rows
            if r["uid"] in after and r["uid"] in before
            and after[r["uid"]][0] == before[r["uid"]][0]}
    stale = [r for r in rows if r["uid"] not in same]
    rehash = [(after[r["uid"]][1], r["uid"]) for r in rows
              if r["uid"] in after and after[r["uid"]][1]
              and r["txt_hash"] != after[r["uid"]][1]]
    # WHAT THE WORKER DERIVED FROM ITS OWN PARSE (2026-11-19): a record
    # whose parse moved — any field, not only the content — has its
    # validity, catalogue and text-index rows from the old parser:
    # derived again (`rederived`), its vectors kept where its content
    # did not move
    rederive = [r["uid"] for r in rows
                if r["uid"] not in after or r["uid"] not in before
                or after[r["uid"]][2] != before[r["uid"]][2]]
    return _Judged(rows, degraded, same, stale, rehash, rederive)


def _reconcile_window(con, side: sqlite3.Connection, after: int, *, rows: int, changed: int,
                      upto: int | None = None) -> tuple[int | None, _Judged]:
    """The reconcile's next window after rowid `after`: the manifest read and
    judged RECONCILE_PAGE rowids at a time, closed once it holds `rows` rowids
    or `changed` documents to reset or derive again. With `upto`, exactly the
    rows `after < rowid <= upto` — a stopped window replayed as it was cut,
    whatever `rows` and `changed` are now. Returns the window's last rowid
    (None: nothing left) and the merged judgment of its pages, the same
    judgment page by page as of the whole (`_judge` is per row)."""
    page = max(1, min(RECONCILE_PAGE, rows))
    parts: list[_Judged] = []
    last, read, moved = after, 0, set()
    while True:
        if upto is None:
            if read >= rows or len(moved) >= changed:
                break
            got = con.execute("SELECT rowid, uid, native_id, txt_hash, in_scope, embed_done FROM documents "
                              "WHERE rowid > ? ORDER BY rowid LIMIT ?", (last, min(page, rows - read))).fetchall()
        else:
            got = con.execute("SELECT rowid, uid, native_id, txt_hash, in_scope, embed_done FROM documents "
                              "WHERE rowid > ? AND rowid <= ? ORDER BY rowid LIMIT ?",
                              (last, upto, page)).fetchall()
        if not got:
            break
        last, read = int(got[-1]["rowid"]), read + len(got)
        j = _judge(got, side)
        parts.append(j)
        moved.update(r["uid"] for r in j.stale)
        moved.update(j.rederive)
    if not parts:
        return None, _Judged([], 0, set(), [], [], [])
    return last, _Judged(rows=[r for p in parts for r in p.rows], degraded=sum(p.degraded for p in parts),
                         same=set().union(*(p.same for p in parts)), stale=[r for p in parts for r in p.stale],
                         rehash=[h for p in parts for h in p.rehash],
                         rederive=[u for p in parts for u in p.rederive])


#: app/engines/slice_scope.py's and app/engines/embed_select.py's mark: out of the encoder's
#: candidates (tests/hold/test_carry.py holds the three equal)
DECLINED = -1
#: A STALE DOCUMENT THE EMBED SELECTION DECLINES LOSES ITS VECTORS AND IS NOT
#: EMBEDDED AGAIN (operator, 2026-12-15, on Wikipedia's rebuild: "drop any
#: embedding not fitting the smart embedding profile if it requires rebuild
#: effort, it will belong anyway to an outdated entry"). Its vectors are of
#: the old content and go with every stale document's; its DECLINED mark
#: (`embed_done = -1`) is left to the pass that owns it (app/engines/embed_select.py,
#: app/engines/slice_scope.py), which gives it back if the document is selected again.
#: Before, the reset wrote 0 over it, and only a redo of that pass — none
#: comes unless the manifest's last row or the page_props run moves — kept
#: the encoder off it. A declined document whose content did NOT move keeps
#: its vectors: keeping them costs nothing.
_RESET_MARK = f"embed_done=CASE WHEN embed_done={DECLINED} THEN {DECLINED} ELSE 0 END"


def _reset_counts(stale: list) -> tuple[int, int]:
    """(embedded, declined) among a window's stale rows: the vectors that go
    and are made again, and those that go for good (whatever a declined
    document held: it may have been embedded before it was declined)."""
    return (sum(1 for r in stale if (r["embed_done"] or 0) > 0),
            sum(1 for r in stale if r["embed_done"] == DECLINED))


#: the dry run's read: rowids a pool child judges at a time. PROCESSES, not
#: threads: sqlite3 lets go of the GIL for every row it returns, and threads
#: queued for it — 400 k rows judged in 4.5 s on one thread, 12.3 s on two,
#: 65.6 s on four (2026-12-14, this machine's 4 cores)
PREVIEW_SPAN = 20_000


def _preview_span(manifest: str, side_path: str, lo: int, hi: int) -> dict[str, int]:
    """The counts of `_judge` over the manifest's rows lo < rowid <= hi, read
    through this process's own read-only connections; nothing written."""
    con = sqlite3.connect(Path(manifest).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    side = sqlite3.connect(Path(side_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        rows = con.execute("SELECT rowid, uid, native_id, txt_hash, in_scope, embed_done FROM documents "
                           "WHERE rowid > ? AND rowid <= ?", (lo, hi)).fetchall()
        n: dict[str, int] = dict.fromkeys(PREVIEW_COUNTS, 0)
        for i in range(0, len(rows), WINDOW):
            j = _judge(rows[i:i + WINDOW], side)
            n["kept"] += len(j.same)
            n["reset"] += len(j.stale)
            # the vectors that actually go: a reset row the worker had
            # embedded (embedded again), and a declined one (not embedded again)
            embedded, declined = _reset_counts(j.stale)
            n["reset_embedded"] += embedded
            n["reset_declined"] += declined
            n["rehashed"] += len(j.rehash)
            n["rederived"] += len(j.rederive)
            n["degraded"] += j.degraded
        return n
    finally:
        side.close()
        con.close()


PREVIEW_COUNTS = ("kept", "reset", "reset_embedded", "reset_declined", "rehashed", "rederived", "degraded")


def _preview(root: Path, from_name: str, to_name: str, to, *, span: int,
             processes: int | None, log: Callable[[str], None]) -> dict[str, Any]:
    """`reconcile`'s dry run: the side table filled (derived, resumable, and
    KEPT, so the run with --yes reads no part again — RULE 1), then the
    whole manifest as it is now judged by the pass's own `_judge`, in rowid
    spans across the pass pool (`parallel.each_part_unordered`, the node
    profile's cores); nothing in the manifest or the vectors moves."""
    from app.engines import parallel

    from . import records as rec
    side_path = _content_table(root, from_name, to_name, log)
    coll = rec.local_collection(root, to_name, codex=to)
    manifest = Path(coll.manifest_path)
    con = sqlite3.connect(manifest.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        top = int(con.execute("SELECT COALESCE(MAX(rowid), 0) FROM documents").fetchone()[0])
    finally:
        con.close()
    t0 = time.monotonic()
    totals: dict[str, int] = dict.fromkeys(PREVIEW_COUNTS, 0)
    tasks = [(str(manifest), str(side_path), lo, min(lo + span, top)) for lo in range(0, top, span)]
    for k, (_i, n) in enumerate(parallel.each_part_unordered(_preview_span, tasks, limit=processes), 1):
        for key in PREVIEW_COUNTS:
            totals[key] += n[key]
        if k % 500 == 0:
            log(f"[carry] {to_name}: {k} of {len(tasks)} span(s) judged ({time.monotonic() - t0:.0f} s)")
    side = sqlite3.connect(side_path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        counts = dict(side.execute("SELECT side, COUNT(*) FROM content GROUP BY side").fetchall())
    finally:
        side.close()
    log(f"[carry] {to_name} (dry run, {len(tasks)} span(s) in {time.monotonic() - t0:.0f} s): "
        f"{totals['kept']} would keep their vectors, {totals['reset'] - totals['reset_declined']} would be "
        f"embedded again ({totals['reset_embedded']} of them embedded now: their vectors would go), "
        f"{totals['reset_declined']} declined by the embed selection would lose any vectors they hold and "
        f"not be embedded again, "
        f"{totals['rederived']} derived again, {totals['rehashed']} txt_hash(es) set, "
        f"{totals['degraded']} degraded left as they are; the side table {side_path.name} stays "
        f"for the run with --yes")
    return {"collection": to_name, "would": True, **totals,
            "records_before": counts.get(_BEFORE, 0), "records_after": counts.get(_AFTER, 0)}


def reconcile(root, from_ref: str, to_ref: str, *, window: int = RECONCILE_ROWS,
              changed: int = RECONCILE_CHANGED, apply: bool = True,
              span: int = PREVIEW_SPAN, processes: int | None = None,
              log: Callable[[str], None] = print) -> dict[str, Any]:
    """After `carry --rebuilt` and the target's own build and snapshot: every
    document whose `content_hash` is the source snapshot's keeps its vectors
    (its chunks are the same chunks, invariant 3); every other one — revised
    upstream, new, or gone from the target — loses them and is marked to embed
    again. The manifest's `txt_hash` becomes the target record's
    `origin_hash`, so the next scan compares like with like. A window of
    documents at a time, each in keep_producer's three repeatable steps;
    resumable from its cursor.

    `apply=False` is its DRY RUN (München, 2026-12-14: the command without
    --yes said only "would reconcile", so wikipedia.next's step 7 — a pass
    that deletes the vectors of every document it resets — could be reviewed
    by no count before it ran): the same judgment over the whole manifest,
    counted, nothing moved but the derived side table, kept for the run."""
    from . import collection as col, records as rec
    from app.store import db, embed_marks
    from app.engines import embeddings

    root = Path(root)
    from_name, src = col.resolve(root, from_ref, exact=True)
    to_name, to = col.resolve(root, to_ref, exact=True)
    marker = _paths(root, to_name)["state"] / MARKER
    held = json.loads(marker.read_text(encoding="utf-8")) if marker.is_file() else {}
    if not (held.get("rebuilt") and held.get("done") and held.get("from") == src.collection_id
            and held.get("to") == to.collection_id):
        raise CodexError(f"reconcile: {to_name} records no finished `carry --rebuilt` from "
                         f"{from_name} ({marker})")
    # THE LINE CARRY'S PROOF (app/hold/line_carry.py; RULE 1): the target's
    # snapshot is the source's parts with each line's `origin` alone
    # rewritten, proven part by part (uids, records_root, counts) — every
    # content_hash is the source's, so every document keeps its vectors, and
    # each origin_hash is the source line's, so no txt_hash moves. The answer
    # this pass would compute is known: given, without reading the two
    # snapshots (wikipedia's: 2 × 52.9 M records) or writing a side table
    from . import line_carry
    proof = line_carry.proven(root, from_name, to_name, src, to)
    if proof is not None:
        return _reconciled_by_proof(root, to_name, to, src, proof, log, apply=apply)
    if not apply:
        return _preview(root, from_name, to_name, to, span=span, processes=processes, log=log)
    side_path = _content_table(root, from_name, to_name, log)
    side = sqlite3.connect(f"file:{side_path}?mode=ro", uri=True)
    coll = rec.local_collection(root, to_name, codex=to)
    con = db.connect(coll)
    try:
        state = _cursor(con, RECONCILE_KEY, [src.collection_id, to.collection_id],
                        {"rowid": 0, "kept": 0, "reset": 0, "rehashed": 0, "done": False})
        pair = state["pair"]
        while not state.get("done"):
            pending = state.get("pending") or {}
            # a window whose marks committed and whose cursor did not (a stop
            # between steps 1 and 3) is replayed AS IT WAS CUT: its rows, so
            # its counts are the pending ones, whatever the window now is
            upto = pending.get("rowid") if int(pending.get("rowid") or 0) > int(state["rowid"]) else None
            last, j = _reconcile_window(con, side, int(state["rowid"]), rows=window, changed=changed,
                                        upto=upto)
            if last is None:
                state["done"] = True
                con.execute("BEGIN IMMEDIATE")
                db.set_control(con, RECONCILE_KEY, json.dumps(state, sort_keys=True))
                con.execute("COMMIT")
                break
            degraded, same, stale, rehash, rederive = j.degraded, j.same, j.stale, j.rehash, j.rederive
            if pending.get("rowid") != last:
                # step 1: marked not done (and rehashed) FIRST — a document
                # marked whose vectors still exist is embedded again, never lost
                con.execute("BEGIN IMMEDIATE")
                for i in range(0, len(stale), 500):
                    part = [r["uid"] for r in stale[i:i + 500]]
                    marks = ",".join("?" * len(part))
                    con.execute(f"UPDATE documents SET {_RESET_MARK} WHERE uid IN ({marks})", part)
                    con.execute(f"DELETE FROM chunk_verification WHERE uid IN ({marks})", part)
                con.executemany("UPDATE documents SET txt_hash=? WHERE uid=?", rehash)
                for i in range(0, len(rederive), 500):
                    part = rederive[i:i + 500]
                    con.execute(f"UPDATE documents SET {REDERIVE_MARKS} WHERE uid IN ({','.join('?' * len(part))})",
                                part)
                # their validity rows go with the marks (architecture, 2026-11-19:
                # the old parser's row never served meanwhile); the rdf stage
                # writes the new parser's
                from app.engines import validity as validity_mod
                vday = validity_mod.today(coll)      # `shown` on the collection's day
                for uid in rederive:
                    validity_mod.forget(con, uid, day=vday)
                pending = {"rowid": last, "reset": len(stale), "rehashed": len(rehash),
                           "rederived": len(rederive), "reset_declined": _reset_counts(stale)[1]}
                db.set_control(con, RECONCILE_KEY,
                               json.dumps({**state, "pending": pending}, sort_keys=True))
                con.execute("COMMIT")
            # step 2a: the text-index and catalogue rows of those derived again
            # (their vectors are step 2's to keep or not); repeatable
            if rederive:
                from app.engines import unindexable
                unindexable.withdraw_many(con, coll, rederive, vectors=False)
            # step 2: their rows, under the vector write lock
            if stale:
                books = sorted({int(r["native_id"]) for r in stale})
                # the set once, not once per chunk id: O(chunks × stale) at a
                # window of 5,000 documents
                stale_uids = {r["uid"] for r in stale}
                gone = [c for c in embeddings.chunk_ids_of_books(books, collection=coll)
                        if c.rsplit(":", 2)[0] in stale_uids]
                embeddings.delete_chunks(gone, collection=coll, lock_con=con)
                # step 2b: EVERY row of theirs went (read, then deleted, under
                # the lock this pass holds), so none holds an earlier version:
                # version 0, AFTER the delete (embed_marks, "NOT HELD")
                embed_marks.mark_unheld(con, [r["uid"] for r in stale])
            # step 3: the cursor
            state = {"rowid": last, "kept": state["kept"] + len(same),
                     "degraded": state.get("degraded", 0) + degraded,
                     "reset": state["reset"] + pending["reset"],
                     "reset_declined": state.get("reset_declined", 0) + pending.get("reset_declined", 0),
                     "rehashed": state["rehashed"] + pending["rehashed"],
                     "rederived": state.get("rederived", 0) + pending.get("rederived", 0), "done": False,
                     "pair": pair}
            con.execute("BEGIN IMMEDIATE")
            db.set_control(con, RECONCILE_KEY, json.dumps(state, sort_keys=True))
            con.execute("COMMIT")
        counts = dict(side.execute("SELECT side, COUNT(*) FROM content GROUP BY side").fetchall())
    finally:
        con.close()
        side.close()
    # derived, and re-made from the snapshots if ever needed again
    for suffix in ("", "-wal", "-shm"):
        Path(str(side_path) + suffix).unlink(missing_ok=True)
    out = {"collection": to_name, "kept": state["kept"], "reset": state["reset"],
           "reset_declined": state.get("reset_declined", 0),
           "rehashed": state["rehashed"], "rederived": state.get("rederived", 0),
           "degraded": state.get("degraded", 0),
           "records_before": counts.get(_BEFORE, 0), "records_after": counts.get(_AFTER, 0)}
    log(f"[carry] {to_name}: {state['kept']} document(s) keep their vectors (same "
        f"content_hash as {from_name}), {state['reset'] - state.get('reset_declined', 0)} to embed again, "
        f"{state.get('reset_declined', 0)} declined by the embed selection whose vectors went for good, "
        f"{state.get('rederived', 0)} whose parse moved derived again (validity, catalogue, text index), "
        f"{state['rehashed']} txt_hash(es) set to their record's origin_hash, "
        f"{state.get('degraded', 0)} degraded left as they are. Before use: "
        f"`hold check {to_name} --checks vectors-sample` (A1c)")
    return out


REDERIVE_KEY = "carry_rederive"


def rederive(root, name: str, *, apply: bool = False, again: bool = False, window: int = 50_000,
             log: Callable[[str], None] = print) -> dict[str, Any]:
    """THE REPAIR where no source snapshot is left to compare with (2026-11-19:
    NeuRIS5's source was forgotten): every document's derived marks reset
    (`REDERIVE_MARKS`), so the worker parses each again at the collection's
    own parser and writes its validity, catalogue and text-index rows again —
    by the book, as a fresh scan would. Vectors untouched: they are the
    records' (reconcile kept them by content). A window of rows a
    transaction, resumable from its cursor; the dry run counts."""
    from . import collection as col
    from app.store import db
    root = Path(root)
    name, codex = col.resolve(root, name, exact=True)
    manifest = _paths(root, name)["manifest"]
    con = sqlite3.connect(manifest)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA journal_mode=WAL")
        total = int(con.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
        if not apply:
            return {"collection": name, "documents": total, "would_reset": total,
                    "marks": REDERIVE_MARKS}
        fresh = {"rowid": 0, "reset": 0, "done": False}
        state = _cursor(con, REDERIVE_KEY, [codex.collection_id], fresh)
        if again:
            state = {**fresh, "pair": [codex.collection_id]}
        while not state.get("done"):
            row = con.execute("SELECT MAX(rowid) FROM (SELECT rowid FROM documents WHERE rowid > ? "
                              "ORDER BY rowid LIMIT ?)", (state["rowid"], window)).fetchone()
            if row is None or row[0] is None:
                state["done"] = True
            con.execute("BEGIN IMMEDIATE")
            if not state.get("done"):
                n = con.execute(f"UPDATE documents SET {REDERIVE_MARKS} WHERE rowid > ? AND rowid <= ?",
                                (state["rowid"], int(row[0]))).rowcount
                state = {**state, "rowid": int(row[0]), "reset": state["reset"] + n}
            db.set_control(con, REDERIVE_KEY, json.dumps(state, sort_keys=True))
            con.execute("COMMIT")
        log(f"[carry] {name}: {state['reset']} document(s) to derive again at its parser "
            f"(validity, catalogue, text index); its vectors kept")
        return {"collection": name, "documents": total, "reset": state["reset"], "done": True}
    finally:
        con.close()


def _unit_key(path: str) -> str:
    """A document's path as it lies under its slice folder (`lang=<code>/…`,
    `history/lang=<code>/…`), else the path itself: the same unit named from
    another mount (the worker's /data, a pass's /corpus) is the same key."""
    parts = Path(os.path.normpath(path)).parts
    for i, part in enumerate(parts):
        if part.startswith("lang="):
            start = i - 1 if i and parts[i - 1] == "history" else i
            return "/".join(parts[start:])
    return os.path.normpath(path)


#: `rederive --ids FILE --first`: the hold on every other live row, while the
#: listed are derived first (operator, 2026-11-22, "A, problem slice first")
FIRST_KEY = "rederive_first"


def rederive_listed(root, name: str, lines: list[str], *, apply: bool = False, stop=None,
                    log: Callable[[str], None] = print, retry_errors: bool = False,
                    first: bool = False) -> dict[str, Any]:
    """THE DOCUMENTS A LIST NAMES derived again (2026-11-20, EUR-Lex5: the
    36,393 units the units check lists as holding an included Formex document,
    `--list-included`, whose text parser 5 now reads where it stands — Annex I
    of 32021R1971, 0 to 20.6 M characters — with no parser bump, RULE 1).
    A line is a uid or a document's path (the check's unit paths; matched
    under its slice folder, `_unit_key`, whatever the mount).

    Each document's rdf/fts marks are reset, as `rederive` does. Where the
    collection holds NO RECORDS its vectors are its own chunks' (EUR-Lex5
    embeds four languages from the worker's cut), so an embedded document's
    `embed_done` is reset too, and the embed stage replaces its vectors
    (`embeddings.upsert_book`: delete, then insert) — what discovery does to
    a document whose bytes changed. Where it holds records, its vectors are
    the records' and stay. Marks only, as `derived_check.verify`: a document
    stays in search until its stages replace its rows. Safe to run again —
    it resets again; the dry run counts.

    `first` (operator, 2026-11-22: "A, problem slice first"; EUR-Lex's "any
    further run has to start from the problematic parts"): every OTHER row in
    scope is HELD out of every stage's selection (`in_scope` = db.SCOPE_HELD:
    the stages select `in_scope=1`, the scope pass widens only 0), the hold
    recorded in the manifest's control (FIRST_KEY), until `release_first`.
    The listed are then the only work the worker has. A hold already
    standing refuses another, so two lists never mix."""
    from app.store import db
    from . import collection as col
    from .derived_check import _begin
    root = Path(root)
    name, _codex = col.resolve(root, name, exact=True)
    wanted = {ln.strip() for ln in lines if ln.strip()}
    keys = {_unit_key(w) for w in wanted}
    # whether the collection holds records at all — asked of the snapshots'
    # presence (`seed.snapshot_ids`), never by catching `latest_snapshot`'s
    # refusal, which a snapshot that does not load raises too (München,
    # 2026-11-20: EUR-Lex5 holds none, and `latest_snapshot` refuses there)
    records = bool(snapshot_ids(root, name))
    manifest = _paths(root, name)["manifest"]
    con = sqlite3.connect(manifest, timeout=60)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA journal_mode=WAL")
        if first and db.get_control(con, FIRST_KEY):
            raise CodexError(f"rederive --first: {name} holds rows already "
                             f"({db.get_control(con, FIRST_KEY)}); `--release` them first")
        hit: list[str] = []
        named: set[str] = set()
        embedded = 0
        others: list[int] = []              # with `first`: the rowids held
        # one walk of the manifest: the list is matched in memory, never a
        # `path IN (…)` per window, which no index answers
        for row in con.execute("SELECT rowid, uid, path, embed_done, in_scope FROM documents"):
            k = _unit_key(row["path"]) if row["path"] else None
            if row["uid"] in wanted or (k is not None and k in keys):
                hit.append(row["uid"])
                named.add(row["uid"] if row["uid"] in wanted else k)
                embedded += row["embed_done"] == 1
            elif first and row["in_scope"] == 1:
                others.append(row["rowid"])
        unmatched = len(wanted) - len({w for w in wanted if w in named or _unit_key(w) in named})
        marks = REDERIVE_MARKS + ("" if records else
                                  ", embed_done=CASE WHEN embed_done=1 THEN 0 ELSE embed_done END")
        if retry_errors:
            # `--retry-errors` (2026-11-22, the EUR-Lex5 restart's problem
            # slice): a LISTED document's error cleared, so the reader the
            # review corrected reads its unit again (C9: units refused for
            # another act's wrapper were the act's own). A tombstone — a row
            # discovery or retire-superseded retired — keeps its error (a
            # manifest not yet migrated; a migrated one is degraded, error NULL)
            marks += (", error=CASE WHEN error LIKE 'superseded%' THEN error ELSE NULL END, "
                      "retries=CASE WHEN error LIKE 'superseded%' THEN retries ELSE 0 END")
        out = {"collection": name, "listed": len(wanted), "documents": len(hit), "unmatched": unmatched,
               "embedded": embedded, "vectors": "kept: the records'" if records else
               "embedded again: the collection holds no records", "marks": marks}
        if first:
            out["held"] = len(others)
        if not apply:
            return {**out, "would_reset": len(hit)}
        if first:
            # THE HOLD BEFORE THE RESET: a stop between them leaves the rest
            # held and the listed not yet pending, which a run again completes
            for i in range(0, len(others), 500):
                part = others[i:i + 500]
                _begin(con, stop)
                con.execute(f"UPDATE documents SET in_scope={db.SCOPE_HELD} WHERE rowid IN "
                            f"({','.join('?' * len(part))}) AND +in_scope=1", part)
                con.execute("COMMIT")
            _begin(con, stop)
            db.set_control(con, FIRST_KEY, json.dumps({"listed": len(hit), "held": len(others),
                                                       "since": int(time.time())}))
            con.execute("COMMIT")
            log(f"[carry] {name}: {len(others)} document(s) held out of every stage until `--release`")
        reset = 0
        for i in range(0, len(hit), 500):
            if stop is not None and stop.is_set():
                break
            part = hit[i:i + 500]
            _begin(con, stop)
            reset += con.execute(f"UPDATE documents SET {marks} WHERE uid IN ({','.join('?' * len(part))})",
                                 part).rowcount
            con.execute("COMMIT")
        log(f"[carry] {name}: {reset} listed document(s) to derive again at its parser"
            + ("; its vectors kept (the records')" if records else
               f"; {embedded} embedded one(s) embedded again (no records: its vectors are its chunks')"))
        return {**out, "reset": reset, "done": reset == len(hit)}
    finally:
        con.close()


def release_first(root, name: str, *, apply: bool = False, keep: list[str] | None = None,
                  log: Callable[[str], None] = print) -> dict[str, Any]:
    """`rederive --release`: the rows `--first` held go back into the
    stages' selection (in_scope 1), the collection's scope applied again
    (discovery.apply_scope: what its scope keeps out stays out), the hold's
    control row removed. Indexed (idx_documents_scope, in_scope = the held
    value), a window a transaction. Nothing held: said, nothing written.

    `keep` (`--release --ids FILE`): the rows FILE lists (a uid or a unit's
    path a line) STAY held, every other one goes back, and the hold stands
    for them — EUR-Lex's units to re-form, whose package comes from Cellar
    over days: released with the rest they would be derived from their old
    form and again when re-formed (RULE 1). A later `--release` frees them."""
    from app.store import db
    from app.engines import discovery
    from . import collection as col
    from .derived_check import _begin
    root = Path(root)
    name, _codex = col.resolve(root, name, exact=True)
    con = sqlite3.connect(_paths(root, name)["manifest"], timeout=60)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA journal_mode=WAL")
        hold = db.get_control(con, FIRST_KEY)
        held = con.execute(f"SELECT COUNT(*) FROM documents WHERE in_scope={db.SCOPE_HELD}").fetchone()[0]
        out = {"collection": name, "hold": json.loads(hold) if hold else None, "held": int(held)}
        if not apply or (not hold and not held):
            return out
        released = 0
        if keep:
            wanted = {ln.strip() for ln in keep if ln.strip()}
            keys = {_unit_key(w) for w in wanted}
            go = [r["rowid"] for r in con.execute(
                f"SELECT rowid, uid, path FROM documents WHERE in_scope={db.SCOPE_HELD}")
                if not (r["uid"] in wanted or (r["path"] and _unit_key(r["path"]) in keys))]
            for i in range(0, len(go), 500):
                part = go[i:i + 500]
                _begin(con, None)
                released += con.execute(f"UPDATE documents SET in_scope=1 WHERE rowid IN "
                                        f"({','.join('?' * len(part))}) AND +in_scope={db.SCOPE_HELD}",
                                        part).rowcount
                con.execute("COMMIT")
            still = int(held) - released
            _begin(con, None)
            discovery.apply_scope(con)
            state = json.loads(hold) if hold else {}
            db.set_control(con, FIRST_KEY, json.dumps({**state, "held": still, "kept": len(wanted)}))
            con.execute("COMMIT")
            log(f"[carry] {name}: {released} held document(s) back; {still} kept held")
            return {**out, "released": released, "kept_held": still}
        while True:
            _begin(con, None)
            ids = [r[0] for r in con.execute(f"SELECT rowid FROM documents WHERE in_scope={db.SCOPE_HELD} "
                                             f"LIMIT 500")]
            if not ids:
                con.execute("COMMIT")
                break
            released += con.execute(f"UPDATE documents SET in_scope=1 WHERE rowid IN "
                                    f"({','.join('?' * len(ids))})", ids).rowcount
            con.execute("COMMIT")
        _begin(con, None)
        discovery.apply_scope(con)
        con.execute("DELETE FROM control WHERE key=?", (FIRST_KEY,))
        con.execute("COMMIT")
        log(f"[carry] {name}: {released} held document(s) back in the stages' selection")
        return {**out, "released": released}
    finally:
        con.close()


def _reconciled_by_proof(root: Path, to_name: str, to: Codex, src: Codex, proof: dict[str, Any],
                         log: Callable[[str], None], *, apply: bool = True) -> dict[str, Any]:
    """`reconcile`'s answer where the line carry proved the two snapshots'
    records the same records: every document kept, none reset, no txt_hash
    moved; the cursor marked done, as the pass marks it (not by a dry run)."""
    from app.store import db

    from . import records as rec
    coll = rec.local_collection(root, to_name, codex=to)
    if not apply:
        con = sqlite3.connect(Path(coll.manifest_path).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            docs = int(con.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
        finally:
            con.close()
        log(f"[carry] {to_name} (dry run): {docs} document(s) would keep their vectors — the line "
            f"carry proved the records the same (state/{_LINE_CARRY_MARKER}); 0 to embed again")
        return {"collection": to_name, "would": True, "kept": docs, "reset": 0, "reset_embedded": 0,
                "reset_declined": 0, "rehashed": 0, "records_before": proof["records"], "records_after": proof["records"],
                "by": "line-carry"}
    con = db.connect(coll)
    try:
        docs = int(con.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
        state = {"rowid": None, "kept": docs, "reset": 0, "rehashed": 0, "done": True,
                 "pair": [src.collection_id, to.collection_id], "by": "line-carry"}
        con.execute("BEGIN IMMEDIATE")
        db.set_control(con, RECONCILE_KEY, json.dumps(state, sort_keys=True))
        con.execute("COMMIT")
    finally:
        con.close()
    log(f"[carry] {to_name}: {docs} document(s) keep their vectors — the line carry proved snapshot "
        f"{proof['to_snapshot']['id']}'s records {proof['records']:,} of {proof['from_snapshot']['id']}'s, "
        f"content hash for content hash (state/{_LINE_CARRY_MARKER}); nothing read again, 0 to embed again. "
        f"Before use: `hold check {to_name} --checks vectors-sample` (A1c)")
    return {"collection": to_name, "kept": docs, "reset": 0, "reset_declined": 0, "rehashed": 0,
            "records_before": proof["records"], "records_after": proof["records"], "by": "line-carry"}


_LINE_CARRY_MARKER = "line-carry.json"


# ---- A1d: re-sign a rebuilt target whose source holds no records -----------

RESIGN_KEY = "carry_resign"
#: documents re-chunked to prove the text did not move
RESIGN_SAMPLE = 2000


def _scanned(root: Path, name: str, codex, corpus_dir=None):
    """The collection as the WORKER discovers it — its own resolution
    (`collections.by_name`: corpus, pinned snapshot, credited archive) — or,
    where this root is not the node's configuration, the local side with the
    corpus `records build` would read and the snapshot the Codex pins."""
    from dataclasses import replace as _replace
    from . import records as rec
    from app.engines import collections as collections_mod
    from app.acquire import spec as acquire_spec
    from app.acquire.specs import ACQUIRE_REGISTRY
    local = rec.local_collection(root, name, codex,
                                 corpus_dir=corpus_dir or (Path(root) / name / "origin"))
    try:
        worker = collections_mod.by_name(name)
    except Exception:   # noqa: BLE001 — no node configuration here
        worker = None
    if worker is not None and Path(worker.manifest_path) == Path(local.manifest_path) \
            and corpus_dir is None:
        return worker
    spec = ACQUIRE_REGISTRY.get(codex.plugin)
    pin = acquire_spec.pinned_snapshot(spec, codex.origin.spec) if spec is not None else None
    return _replace(local, snapshot=pin)


def resign(root, from_ref: str, to_ref: str, *, sample: int = RESIGN_SAMPLE, corpus_dir=None,
           log: Callable[[str], None] = print) -> dict[str, Any]:
    """After `carry --rebuilt`, where the source holds no records to reconcile
    against (02 §2.4 A1d; wikipedia parser 5, 2026-10-18): the target's own
    discovery, once, in `adopt` mode — every document takes the locator and
    signature the new parser gives it, `txt_hash` unset as a fresh scan leaves
    it, every stage mark and vector kept — and then the proof: a seeded sample
    of embedded documents, cut again by the target's parser and layers,
    holds byte for byte the chunk texts the vector table holds. A mismatch
    raises and the collection is not to be used. Repeatable: the scan
    rewrites nothing the second time."""
    from . import collection as col, records as rec
    from app.store import db
    from app.engines import discovery

    root = Path(root)
    from_name, src = col.resolve(root, from_ref, exact=True)
    to_name, to = col.resolve(root, to_ref, exact=True)
    marker = _paths(root, to_name)["state"] / MARKER
    held = json.loads(marker.read_text(encoding="utf-8")) if marker.is_file() else {}
    if not (held.get("rebuilt") and held.get("done") and held.get("from") == src.collection_id
            and held.get("to") == to.collection_id):
        raise CodexError(f"resign: {to_name} records no finished `carry --rebuilt` from "
                         f"{from_name} ({marker})")
    try:
        latest_snapshot(root, from_name)
    except CodexError:
        pass
    else:
        raise CodexError(f"resign: {from_name} holds records — `--reconcile` compares every "
                         f"document's content_hash (A1c), which is the stronger proof")
    coll = _scanned(root, to_name, to, corpus_dir)
    con = db.connect(coll)
    try:
        scan = discovery.sync_collection(con, coll, adopt=True)
        if scan.get("error") or scan.get("interrupted"):
            raise CodexError(f"resign: {to_name}'s scan did not finish ({scan}); run it again")
        if scan.get("container_errors"):
            # a container the scan could not read (wikipedia: a run whose
            # page_props is not on disk yet) left its documents unsigned, and
            # the worker's next scan would read them as CHANGED and reset them
            raise CodexError(
                f"resign: {scan['container_errors']} container(s) of {to_name} could not be "
                f"enumerated (its event log names them); their documents are not re-signed. "
                f"Keep {to_name} paused, put them right and run it again")
        proof = _resign_proof(coll, con, seed=to.collection_id, n=sample)
        out = {"collection": to_name, "scan": scan, **proof}
        con.execute("BEGIN IMMEDIATE")
        db.set_control(con, RESIGN_KEY, json.dumps(
            {**out, "done": not proof["mismatched"]}, sort_keys=True))
        con.execute("COMMIT")
    finally:
        con.close()
    if proof["mismatched"]:
        raise CarryMismatch(
            f"resign: {len(proof['mismatched'])} of {proof['compared']} sampled document(s) of "
            f"{to_name} cut to chunks the vector table does not hold "
            f"({', '.join(proof['mismatched'][:5])}): the text moved, A1d does not apply. "
            f"Do not use {to_name}")
    log(f"[carry] {to_name}: {scan.get('resigned', 0)} document(s) re-signed, "
        f"{scan.get('added', 0)} new; {proof['compared']} sampled document(s) cut to exactly "
        f"the chunks the vector table holds ({proof['chunks']} chunks; "
        f"{proof['without_vectors']} sampled without vectors). A1d holds")
    return out


def _resign_proof(coll, con, *, seed: str, n: int) -> dict[str, Any]:
    """`n` embedded documents drawn by rowid under `seed`, each cut by the
    collection's parser and layers and compared, id and text, with the chunks
    the vector table holds for it."""
    import random
    from app.engines import embeddings, plugin_io
    from app.format import layers
    plugin = coll.plugin_instance()
    top = con.execute("SELECT max(rowid) FROM documents").fetchone()[0] or 0
    rng = random.Random(seed)
    rows: dict[int, dict] = {}
    for _ in range(max(1, n) * 20):
        if len(rows) >= n or not top:
            break
        r = con.execute("SELECT rowid, uid, native_id, path FROM documents WHERE rowid=? "
                        "AND embed_done=1 AND error IS NULL", (rng.randint(1, top),)).fetchone()
        if r is not None:
            rows[int(r["rowid"])] = dict(r)
    picked = [rows[k] for k in sorted(rows)]
    stored = embeddings.held_chunks(coll, [int(r["native_id"]) for r in picked])
    compared, chunks, without, mismatched = 0, 0, 0, []
    for row in picked:
        have = {cid: v["text"] for cid, v in stored.of(row["native_id"]).items()}
        if not have:
            without += 1
            continue
        title, sections = plugin_io.title_and_sections(plugin, row, coll)
        cut = {c["id"]: c["text"] for c in layers.chunks_for_document(coll, row, sections, title=title)}
        compared += 1
        chunks += len(cut)
        if cut != have:
            mismatched.append(row["uid"])
    return {"sampled": len(picked), "compared": compared, "chunks": chunks,
            "without_vectors": without, "mismatched": mismatched}


def cov_prefix(codex: Codex) -> str:
    """`<collection_id>/<space>/`: the prefix of every shard id of a collection."""
    from app.share import coverage as cov
    return cov.shard_id(codex, "")


def _repin(manifest: Path, src: Codex, to: Codex, *, keep_coverage: bool = False,
           keep_unkeyed: bool = False) -> int:
    """The `space` row to `to`'s Codex, and `src`'s coverage rows gone, in
    one transaction — or, `keep_coverage` (A1f: `to` admits `src`'s space,
    the same document vectors), re-keyed to `to`'s shard ids, so the parts
    the network covered stay covered and nothing is embedded or bundled
    again; or, `keep_unkeyed` (the same space), left under `src`'s shard ids
    as provenance (see `keep_predecessor_rows`), and counted. Repeatable: a
    second run finds nothing to clear or re-key."""
    from app.share import coverage as cov
    con = sqlite3.connect(manifest, timeout=60, isolation_level=None)
    try:
        from app.store import db
        db.wal(con)                                     # invariant 6: a manifest is WAL
        con.execute("BEGIN IMMEDIATE")
        con.execute("INSERT INTO space(id, space_id, dim, components, pinned_at) "
                    "VALUES(1, ?, ?, NULL, ?) ON CONFLICT(id) DO UPDATE SET "
                    "space_id=excluded.space_id, dim=excluded.dim, "
                    "components=NULL, pinned_at=excluded.pinned_at",
                    (to.space_id, to.space.dim, int(time.time())))
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        cleared = 0
        prefix = cov.shard_id(src, "")                # "<collection_id>/<space>/"
        like = prefix.replace("%", r"\%").replace("_", r"\_") + "%"
        for t in ("coverage", "coverage_shards"):
            if t not in tables:
                continue
            if keep_unkeyed:
                cleared += con.execute(f"SELECT COUNT(*) FROM {t} WHERE shard LIKE ? ESCAPE '\\'",
                                       (like,)).fetchone()[0]
            elif keep_coverage:
                cleared += con.execute(f"UPDATE {t} SET shard = ? || substr(shard, ?) "
                                       f"WHERE shard LIKE ? ESCAPE '\\'",
                                       (cov.shard_id(to, ""), len(prefix) + 1, like)).rowcount
            else:
                cleared += con.execute(f"DELETE FROM {t} WHERE shard LIKE ? ESCAPE '\\'",
                                       (like,)).rowcount
        con.execute("COMMIT")
        return cleared
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


# ---- G2 --------------------------------------------------------------------

def producer_of(keep: str) -> str:
    """`producer:<archive>` → the producer an archive's import records in
    `chunk_verification` (`genesis:<archive>`, app/bundles/genesis.py); a value
    already carrying its kind (`genesis:…`, `ed25519:…`) is taken as it is."""
    kind, sep, value = keep.partition(":")
    if kind != "producer" or not sep or not value:
        raise CodexError(f"--keep is producer:<archive>, got {keep!r}")
    return value if ":" in value else f"genesis:{value}"


def keep_producer(root, to_ref: str, producer: str, *, window: int = WINDOW,
                  skip_marked: bool = False,
                  log: Callable[[str], None] = print) -> dict[str, Any]:
    """Keep only the vectors `producer` produced (G2). Resumable from its
    cursor in the manifest's `control` table."""
    from . import collection as col, records as rec
    from app.store import db, embed_marks
    from app.engines import embeddings

    root = Path(root)
    name, codex = col.resolve(root, to_ref, exact=True)
    coll = rec.local_collection(root, name, codex)
    key = KEEP_KEY + producer
    con = db.connect(coll)
    try:
        state = _cursor(con, key, [codex.collection_id],
                        {"rowid": 0, "kept": 0, "dropped": 0, "documents_reset": 0, "done": False})
        pair = state["pair"]
        while not state.get("done"):
            rows = con.execute("SELECT rowid, uid, native_id FROM documents WHERE rowid > ? "
                               "ORDER BY rowid LIMIT ?", (state["rowid"], window)).fetchall()
            if not rows:
                state["done"] = True
                con.execute("BEGIN IMMEDIATE")
                db.set_control(con, key, json.dumps(state, sort_keys=True))
                con.execute("COMMIT")
                break
            last = int(rows[-1]["rowid"])
            try:
                books = sorted({int(r["native_id"]) for r in rows})
            except ValueError:
                raise CodexError(
                    f"{name}: a native_id that is not an integer in rowids "
                    f"{rows[0]['rowid']}–{last}; the vector table keys rows on numeric "
                    f"book ids (embeddings.delete_chunks), so this collection's rows "
                    f"cannot be dropped by chunk here") from None
            uids = [r["uid"] for r in rows]
            marks = ",".join("?" * len(uids))
            kept = {r[0] for r in con.execute(
                f"SELECT chunk_id FROM chunk_verification WHERE uid IN ({marks}) "
                f"AND producer=? AND state IN ({','.join('?' * len(KEPT_STATES))})",
                (*uids, producer, *KEPT_STATES))}
            # `skip_marked`: ONLY THE DOCUMENTS THAT CAN HOLD A ROW TO DROP are read from the
            # vector table: one whose every chunk carries the archive's mark has
            # nothing the keep removes. Live 2026-10-10, pubmed (40M documents):
            # reading every window's books from the table cost ~17 s per 10,000
            # documents — ~16 h — for windows that dropped nothing. A stray
            # duplicate row of a kept chunk is still caught: the end requires
            # the table to hold exactly the kept count (CarryMismatch).
            marked: dict[str, int] = {}
            for c in kept:
                u = c.rsplit(":", 2)[0]
                marked[u] = marked.get(u, 0) + 1
            chunks_of = {r[0]: r[1] for r in con.execute(
                f"SELECT uid, chunks FROM documents WHERE uid IN ({marks})", uids)}
            short = ({u for u in uids
                      if chunks_of.get(u) is None or marked.get(u, 0) < int(chunks_of[u] or 0)}
                     if skip_marked else set(uids))
            if short:
                short_books = sorted({int(r["native_id"]) for r in rows if r["uid"] in short})
                present_short = set(embeddings.chunk_ids_of_books(short_books, collection=coll))
            else:
                present_short = set()
            present = present_short | {c for c in kept if c.rsplit(":", 2)[0] not in short}
            drop = sorted(present_short - kept)
            pending = state.get("pending") or {}
            if pending.get("rowid") != last:
                # step 1: the documents marked not done FIRST, with the count
                drop_uids = sorted({c.rsplit(":", 2)[0] for c in drop})
                con.execute("BEGIN IMMEDIATE")
                for i in range(0, len(drop_uids), 500):
                    part = drop_uids[i:i + 500]
                    con.execute(f"UPDATE documents SET embed_done=0 WHERE uid IN "
                                f"({','.join('?' * len(part))})", part)
                for i in range(0, len(drop), 500):
                    part = drop[i:i + 500]
                    con.execute(f"DELETE FROM chunk_verification WHERE chunk_id IN "
                                f"({','.join('?' * len(part))})", part)
                # the documents that keep NO row once these go: every row of a
                # dropped document was read above (`present_short`), so it is
                # the ones none of whose rows is the producer's. Recorded with
                # the window, so a run resumed after step 2 still resets them
                still = {c.rsplit(":", 2)[0] for c in present_short & kept}
                pending = {"rowid": last, "dropped": len(drop),
                           "documents_reset": len(drop_uids),
                           "unheld": sorted(set(drop_uids) - still)}
                db.set_control(con, key, json.dumps({**state, "pending": pending},
                                                     sort_keys=True))
                con.execute("COMMIT")
            # step 2: the rows, under the vector write lock
            embeddings.delete_chunks(drop, collection=coll, lock_con=con)
            # step 2b: a document left with no row holds no earlier version:
            # version 0, AFTER the delete (embed_marks, "NOT HELD")
            embed_marks.mark_unheld(con, pending.get("unheld") or [])
            # step 3: the cursor
            state = {"rowid": last, "kept": state["kept"] + len(present & kept),
                     "dropped": state["dropped"] + pending["dropped"],
                     "documents_reset": state["documents_reset"] + pending["documents_reset"],
                     "done": False, "pair": pair}
            con.execute("BEGIN IMMEDIATE")
            db.set_control(con, key, json.dumps(state, sort_keys=True))
            con.execute("COMMIT")
    finally:
        con.close()
    rows_now = embeddings.stats(coll)["vectors"]
    out = {"collection": name, "producer": producer, "kept": state["kept"],
           "dropped": state["dropped"], "documents_reset": state["documents_reset"],
           "vectors": rows_now, "verified": rows_now == state["kept"]}
    log(f"[carry] {name}: kept {state['kept']} vector(s) of {producer}, dropped "
        f"{state['dropped']}, {state['documents_reset']} document(s) to embed again; the "
        f"table holds {rows_now}")
    if not out["verified"]:
        raise CarryMismatch(
            f"{name}: the vector table holds {rows_now} rows and {state['kept']} were kept — "
            f"rows whose book_id is no document of the manifest were never visited")
    return out


#: values in one delete predicate at most: few passes over the table, a bounded string
DELETE_BATCH = 50_000
#: A Lance delete's filter costs memory per value PER FRAGMENT, not per row:
#: measured on wikipedia-v8 (3,247 fragments, 146 M rows, 2026-10-22) with
#: `count_rows(filter=book_id IN (...))`, 0.85 GB at 1,000 values and 3.5 GB
#: at 5,000 — ~0.22 kB a value a fragment — and the keep's first 50,000-value
#: delete was OOM-killed at 33.8 GB. So a batch is sized from the table's
#: fragment count to this budget (`_delete_batch`): 1,231 values there.
DELETE_MEM_KB = 1_000_000
DELETE_KB_PER_VALUE_FRAGMENT = 0.25


def _delete_batch(fragments: int) -> int:
    """Values per delete predicate on a table of `fragments`, within DELETE_MEM_KB."""
    return max(100, min(DELETE_BATCH, int(DELETE_MEM_KB / (DELETE_KB_PER_VALUE_FRAGMENT * max(1, fragments)))))
#: ids sorted in memory per run file of the keep's merge (~150 MB of strings)
SORT_RUN = 2_000_000


def _sorted_runs(rows, workdir: Path, prefix: str, *, run: int) -> list[Path]:
    """`rows` (lines without a newline) as sorted run files in `workdir`."""
    paths: list[Path] = []
    buf: list[str] = []

    def flush() -> None:
        if not buf:
            return
        buf.sort()
        p = workdir / f"{prefix}-{len(paths):05d}"
        with p.open("w", encoding="utf-8", newline="\n") as f:
            f.writelines(line + "\n" for line in buf)
        paths.append(p)
        buf.clear()
    for line in rows:
        buf.append(line)
        if len(buf) >= run:
            flush()
    flush()
    return paths


def _merged(paths: list[Path]):
    """The lines of sorted run files, in one sorted stream."""
    import heapq
    files = [p.open(encoding="utf-8") for p in paths]
    try:
        yield from (line.rstrip("\n") for line in heapq.merge(*files))
    finally:
        for f in files:
            f.close()


def keep_producer_scan(root, to_ref: str, producer: str, *, run: int = SORT_RUN,
                       log: Callable[[str], None] = print) -> dict[str, Any]:
    """`keep_producer` by SORT-MERGE, for a table too large to visit by
    document (2026-10-21, wikipedia's parser-5 carry: 146 M rows, 53 M
    documents; the windowed walk read each window's books from the table, ~4
    GB a window, 0.17 % done in 3 h — ~1,800 h; then a per-id lookup among
    the marks cost ~66 ms a lookup, the 60 GB manifest's chunk_id index read
    at random — months, measured 2026-10-22). Every read is SEQUENTIAL: the
    producer's marks (`chunk_verification`, in table order) and the vector
    table's `id` and `book_id` are each written as sorted run files beside
    the manifest, and one merge of the two streams finds every row not the
    producer's. The order is invariant 2's: the documents that lose a row
    are marked not embedded FIRST, then the rows go — a book whose rows are
    all dropped by `book_id`, the rest by `id`, in few large predicates —
    and the end requires the table to hold exactly the producer's rows
    (CarryMismatch). A producer with no marks at all is refused: it would
    drop the whole table. Interrupted, it is run again: the scan recomputes
    what is left."""
    import shutil
    from . import collection as col, records as rec
    from app.store import db, embed_marks
    from app.engines import embeddings

    root = Path(root)
    name, codex = col.resolve(root, to_ref, exact=True)
    coll = rec.local_collection(root, name, codex)
    con = db.connect(coll)
    workdir = Path(coll.manifest_path).parent / "carry-keep-runs"
    shutil.rmtree(workdir, ignore_errors=True)
    workdir.mkdir(parents=True)
    try:
        from app.store import vector_parts
        split = vector_parts.is_split(coll)
        tbl = None if split else embeddings._conn(coll).open_table(embeddings.TABLE)
        states = ",".join("?" * len(KEPT_STATES))
        marks = _sorted_runs((r[0] for r in con.execute(
            f"SELECT chunk_id FROM chunk_verification NOT INDEXED WHERE producer=? "
            f"AND state IN ({states})", (producer, *KEPT_STATES))), workdir, "marks", run=run)
        if not marks:
            raise CarryMismatch(f"{name}: no chunk of {producer} is marked in chunk_verification — "
                                f"keeping its rows would drop the whole table (is the producer right?)")
        log(f"[carry] {name}: {producer}'s marks read in {len(marks)} sorted run(s)")

        def rows():
            for batch in embeddings.scan_columns(coll, ["id", embeddings.BOOK_COLUMN_NAME],
                                                 batch_size=SCAN_ROWS):
                yield from (f"{i}\t{b}" for i, b in zip(batch.column(0).to_pylist(),
                                                        batch.column(1).to_pylist()))
        table = _sorted_runs(rows(), workdir, "rows", run=run)
        log(f"[carry] {name}: the table's ids read in {len(table)} sorted run(s)")
        kept = 0
        seen = 0
        drop_ids: dict[int, list[str]] = {}      # book -> its unmarked ids
        mark_it = _merged(marks)
        mark = next(mark_it, None)
        for line in _merged(table):
            cid, _, b = line.partition("\t")
            while mark is not None and mark < cid:
                mark = next(mark_it, None)
            if mark == cid:
                kept += 1
            else:
                drop_ids.setdefault(int(b), []).append(cid)
            seen += 1
            if seen % (SCAN_ROWS * 160) == 0:
                log(f"[carry] {name}: merged {seen} rows, {kept} the producer's, "
                    f"{sum(len(v) for v in drop_ids.values())} to drop")
        shutil.rmtree(workdir, ignore_errors=True)
        # a book that loses rows and holds none of the producer's goes whole, by
        # book_id; one that holds both loses its unmarked ids alone
        whole, partial = [], []
        for b, v in drop_ids.items():
            uid = v[0].rsplit(":", 2)[0]
            n = con.execute(f"SELECT COUNT(*) FROM chunk_verification WHERE uid=? AND producer=? "
                            f"AND state IN ({states})", (uid, producer, *KEPT_STATES)).fetchone()[0]
            (partial if n else whole).append(b)
        whole.sort()
        partial.sort()
        whole_uids = sorted({c.rsplit(":", 2)[0] for b in whole for c in drop_ids[b]})
        dropped = sum(len(v) for v in drop_ids.values())
        log(f"[carry] {name}: {seen} rows read, {kept} kept, {dropped} to drop — "
            f"{len(whole)} document(s) whole, {len(partial)} in part")

        # step 1: the documents marked not done FIRST, a dropped chunk's
        # provenance going with it (as `keep_producer`)
        uids = sorted({c.rsplit(":", 2)[0] for v in drop_ids.values() for c in v})
        for i in range(0, len(uids), 10_000):
            part = uids[i:i + 10_000]
            con.execute("BEGIN IMMEDIATE")
            for j in range(0, len(part), 500):
                p = part[j:j + 500]
                con.execute(f"UPDATE documents SET embed_done=0 WHERE uid IN ({','.join('?' * len(p))})", p)
            con.execute("COMMIT")
        gone = [c for v in drop_ids.values() for c in v]
        for i in range(0, len(gone), 10_000):
            part = gone[i:i + 10_000]
            con.execute("BEGIN IMMEDIATE")
            for j in range(0, len(part), 500):
                p = part[j:j + 500]
                con.execute(f"DELETE FROM chunk_verification WHERE chunk_id IN ({','.join('?' * len(p))})", p)
            con.execute("COMMIT")
        # step 2: the rows, under the vector write lock, in few predicates
        with embeddings._write_lock(con):
            if split:
                # each document's rows in its part (app/store/vector_parts.py)
                embeddings.delete_books(whole, coll)
                embeddings.delete_chunks([c for b in partial for c in drop_ids[b]], coll)
                log(f"[carry] {name}: dropped the rows of {len(whole)} whole document(s) and "
                    f"{sum(len(drop_ids[b]) for b in partial)} chunk(s), by part")
                whole, partial = [], []
            frags = embeddings.fragment_count(coll)
            batch = _delete_batch(frags)
            log(f"[carry] {name}: {batch} value(s) a delete ({frags} fragments, "
                f"{DELETE_MEM_KB // 1000} MB budget)")
            for i in range(0, len(whole), batch):
                part = whole[i:i + batch]
                tbl.delete(f"{embeddings.BOOK_COLUMN_NAME} IN ({','.join(str(b) for b in part)})")
                if (i // batch) % 20 == 0 or i + len(part) == len(whole):
                    log(f"[carry] {name}: dropped the rows of {i + len(part)} of {len(whole)} whole document(s)")
            ids_part = [c for b in partial for c in drop_ids[b]]
            for i in range(0, len(ids_part), batch):
                part = ids_part[i:i + batch]
                quoted = ",".join("'" + c.replace("'", "''") + "'" for c in part)
                tbl.delete(f"id IN ({quoted})")
        # step 3: a document deleted WHOLE, by book_id, holds no row and so no
        # earlier version: version 0, AFTER the deletes (embed_marks, "NOT
        # HELD"); one in part keeps its producer's rows and its version. A stop
        # before this leaves the versions (the scan run again drops nothing
        # more): `louise dev superseded-repair` finds them
        unheld = embed_marks.mark_unheld(con, whole_uids)
    finally:
        con.close()
        shutil.rmtree(workdir, ignore_errors=True)
    rows_now = embeddings.stats(coll)["vectors"]
    out = {"collection": name, "producer": producer, "kept": kept, "dropped": dropped,
           "documents_reset": len(uids), "vectors": rows_now, "verified": rows_now == kept}
    if unheld:
        log(f"[carry] {name}: {unheld} document(s) left with no row set to embed_version 0")
    log(f"[carry] {name}: kept {kept} vector(s) of {producer}, dropped {dropped}, "
        f"{len(uids)} document(s) to embed again; the table holds {rows_now}")
    if not out["verified"]:
        raise CarryMismatch(f"{name}: the vector table holds {rows_now} rows and {kept} were kept")
    return out


# ---- A1e: the rows the character cut shortened --------------------------------

#: An archive's rows (02 §2.4 A1b): made by its producer at the token cut the
#: archive declares, never through this platform's character cut.
ARCHIVE_PREFIX = "genesis:"
#: Rows read from the vector table at a time, a few MB of text each.
SCAN_ROWS = 65_536


def _dense_pattern() -> str:
    """embeddings._dense_script as an RE2 class: a batch holding one such
    character was cut to a budget below `ctx` x 4 that nothing recorded."""
    from app.engines import embeddings
    return "[" + "".join(rf"\x{{{lo:04X}}}-\x{{{hi:04X}}}"
                         for lo, hi in embeddings.DENSE_RANGES) + "]"


def embedded_alone(codex: Codex) -> bool:
    """Was every input of this collection embedded in a request of its own?
    A pair layer is admitted only on a chunker that makes one chunk per record
    (09 §9.3), and the worker embeds one document at a time, so each pair was
    its own batch: no neighbour's characters set its budget."""
    from .codex import INPUT_PAIR
    return bool(codex.layers) and all(l.input == INPUT_PAIR for l in codex.layers)


def recut(root, to_ref: str, *, budget: int, apply: bool = False, window: int = WINDOW,
          log: Callable[[str], None] = print) -> dict[str, Any]:
    """A1e (RULE 1, 2026-10-18): after a carry from a space cut by characters
    into one cut by tokens, drop the rows the two cuts make unalike, and mark
    their documents to be embedded again. A row is the same vector under both
    when the character cut left its input whole: an input within `budget`
    (the source's `ctx` x 4) went to the encoder whole, and the encoder cut it
    at `ctx` itself — so a row longer than the budget is dropped, unless an
    ARCHIVE made it (a `chunk_verification` row of a `genesis:` producer, A1b:
    the archive cut by tokens). A row holding a dense-script character is the
    case nothing decides — its batch's budget was lowered by an amount not
    recorded, its neighbours' too — so finding one refuses the recut, nothing
    written; EXCEPT where every input was embedded alone (`embedded_alone`:
    a pair layer, one chunk per record), where there were no neighbours and
    such a row is dropped too, its own cut uncertain and such rows few
    (pubmed, 2026-10-18: 102 of 4.58 M).

    One read of the table (id, text), the drops then a window of documents at
    a time: the reset committed first (a document marked not done whose rows
    still exist is embedded again, never lost), the rows deleted under the
    vector write lock. A second run recomputes what is left, so nothing needs
    a cursor. The caller holds the target's write lock."""
    import pyarrow.compute as pc

    from . import collection as col, records as rec
    from app.store import db
    from app.engines import embeddings

    root = Path(root)
    name, codex = col.resolve(root, to_ref, exact=True)
    if codex.space is None or codex.space.cut != TOKEN_CUT:
        raise CodexError(f"recut: {name} does not cut by tokens; there is nothing to recut")
    coll = rec.local_collection(root, name, codex)
    dense_re = _dense_pattern()
    con = db.connect(coll)
    try:
        before = embeddings.stats(coll)["vectors"]
        drop: list[str] = []
        long_rows = archive_rows = dense_rows = 0
        for part in embeddings.scan_columns(coll, ("id", "text"), batch_size=SCAN_ROWS):
            text = part.column("text")
            dense = pc.match_substring_regex(text, dense_re)
            hit = pc.or_(pc.greater(pc.utf8_length(text), budget), dense)
            ids = pc.filter(part.column("id"), hit).to_pylist()
            if not ids:
                continue
            dense_ids = set(pc.filter(part.column("id"), dense).to_pylist())
            archive: set[str] = set()
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                archive.update(r[0] for r in con.execute(
                    f"SELECT chunk_id FROM chunk_verification WHERE chunk_id IN "
                    f"({','.join('?' * len(chunk))}) AND producer LIKE ?",
                    (*chunk, ARCHIVE_PREFIX + "%")))
            long_rows += len(ids)
            archive_rows += len(archive)
            for c in ids:
                if c in archive:
                    continue
                dense_rows += c in dense_ids
                drop.append(c)
        alone = embedded_alone(codex)
        out: dict[str, Any] = {
            "collection": name, "budget_chars": budget, "vectors": before,
            "over_budget_or_dense": long_rows, "kept_archive": archive_rows,
            "dense_not_archive": dense_rows, "embedded_alone": alone, "to_drop": len(drop)}
        if dense_rows and not alone:
            raise CodexError(
                f"recut: {name} holds {dense_rows} row(s) not an archive's with dense-script "
                f"characters (CJK, kana, hangul): the character cut lowered their batch's "
                f"budget by an amount nothing recorded, so which of their neighbours it "
                f"shortened is unknown. Nothing was written ({out})")
        if not apply:
            log(f"[carry] {name}: --recut would drop {len(drop)} row(s) the character cut "
                f"shortened (over {budget} characters, not an archive's) and embed their "
                f"documents again; {archive_rows} archive row(s) over it stay; nothing "
                f"written (--yes)")
            return {**out, "apply": False}
        reset = _drop_and_reset(con, coll, drop, window=window,
                                log=lambda m: log(f"[carry] {name}: recut {m}"))
    finally:
        con.close()
    rows_now = embeddings.stats(coll)["vectors"]
    out.update(apply=True, dropped=len(drop), documents_reset=reset, vectors_now=rows_now,
               verified=rows_now == before - len(drop))
    log(f"[carry] {name}: dropped {len(drop)} row(s) the character cut shortened, {reset} "
        f"document(s) to embed again; the table holds {rows_now} (was {before}). Before use: "
        f"`hold check {name} --checks vectors-sample` (A1e)")
    if not out["verified"]:
        raise CarryMismatch(
            f"{name}: the table holds {rows_now} rows, {before} - {len(drop)} expected; run "
            f"the recut again (it recomputes what is left)")
    return out


def _drop_and_reset(con, coll, ids: list[str], *, window: int,
                    log: Callable[[str], None]) -> int:
    """`ids`' rows dropped and their documents marked to embed again, a window
    of rows at a time, each in three steps that can be repeated: the reset
    committed FIRST (a document marked not done whose rows still exist is
    embedded again, never lost), with a bundle's provenance of the rows; then
    the rows, under the vector write lock; then the documents left with no
    row at all, version 0 (`_unheld_after`). Returns the documents reset."""
    from app.engines import embeddings
    ids = sorted(ids)
    reset = 0
    for i in range(0, len(ids), window):
        part_ids = ids[i:i + window]
        uids = sorted({c.rsplit(":", 2)[0] for c in part_ids})
        con.execute("BEGIN IMMEDIATE")
        con.execute(f"UPDATE documents SET embed_done=0 WHERE uid IN "
                    f"({','.join('?' * len(uids))})", uids)
        con.execute(f"DELETE FROM chunk_verification WHERE chunk_id IN "
                    f"({','.join('?' * len(part_ids))})", part_ids)
        con.execute("COMMIT")
        reset += len(uids)
        embeddings.delete_chunks(part_ids, collection=coll, lock_con=con)
        _unheld_after(con, coll, uids, log)
        if (i // window) % 200 == 0:
            log(f"{i + len(part_ids)}/{len(ids)} row(s)")
    return reset


def drop_and_reset(coll, ids: list[str], *, window: int = WINDOW,
                   log: Callable[[str], None] = print) -> int:
    """`_drop_and_reset` on `coll`'s own manifest connection — for `hold
    vectors check --drop` (louise.cmd_vectors_check), which empties a
    failing row and, since 2026-11-07, marks its document not embedded as
    drop-rows does: still `embed_done = 1` it would never be embedded again
    and dense search would miss the row without a word. The caller holds
    the collection's write lock (no worker writes it meanwhile), so the mark
    goes FIRST, the safe direction this module argues: a stop after it
    leaves a document embedded again, never one marked done without its
    rows. What follows is the collection's embed setting: `all` embeds it
    again (the rows left reused), `p2p` if rendezvous gives the part to this
    node, `lazy` when a search needs it, `off` leaves it waiting — counted
    as waiting, not done. Returns the documents reset."""
    from app.store import db
    con = db.connect(coll)
    try:
        return _drop_and_reset(con, coll, sorted(set(ids)), window=window, log=log)
    finally:
        con.close()


def _unheld_after(con, coll, uids: list[str], log: Callable[[str], None]) -> int:
    """Of `uids`, whose rows a delete just took in part or whole, those of
    which the table now holds NO row: version 0 (embed_marks, "NOT HELD").
    A row list names chunks, not documents, so the table is asked once, after
    the delete (`books_with_vectors`, strict: `book_id IN (…)`, the one
    column) — a document whose rest lies in the next window is reset by that
    window's ask. An ask that cannot be read keeps every version and says so:
    the grey then overstates by those, and `louise dev superseded-repair`
    resets them. Returns how many were reset."""
    from app.store import embed_marks
    from app.engines import embeddings
    by_book: dict[int, list[str]] = {}
    for u in uids:
        try:
            by_book.setdefault(int(u.rsplit(":", 1)[1]), []).append(u)
        except (IndexError, ValueError):
            continue                       # no numeric book id: never a row of the table
    if not by_book:
        return 0
    try:
        held = embeddings.books_with_vectors(by_book, coll, strict=True, batch=len(by_book))
    except Exception as e:                 # noqa: BLE001 — not proven gone: the versions stay
        log(f"{len(by_book)} document(s)' rows could not be read after the delete "
            f"({type(e).__name__}: {e}); their versions are kept — `louise dev "
            f"superseded-repair` resets them")
        return 0
    return embed_marks.mark_unheld(con, [u for b, us in by_book.items() if b not in held for u in us])


def drop_rows(root, ref: str, ids: list[str], *, window: int = WINDOW,
              log: Callable[[str], None] = print) -> dict[str, Any]:
    """02 §2.4's remedy for rows that are not this space's function — an
    archive's vector of an input other than the one its record cuts to — with
    their documents embedded again, as `vectors check --drop` also does since
    2026-11-07 (`drop_and_reset`). `louise dev drop-rows`. The caller holds
    the collection's write lock. Rows not in the table are no work."""
    from . import collection as col, records as rec
    from app.store import db
    from app.engines import embeddings

    name, codex = col.resolve(Path(root), ref, exact=True)
    coll = rec.local_collection(Path(root), name, codex)
    want = set(ids)
    present = want & set(embeddings.chunk_ids_of_books(
        {int(c.rsplit(":", 3)[1]) for c in want}, collection=coll))
    before = embeddings.stats(coll)["vectors"]
    con = db.connect(coll)
    try:
        reset = _drop_and_reset(con, coll, sorted(present), window=window,
                                log=lambda m: log(f"[drop] {name}: {m}"))
    finally:
        con.close()
    now = embeddings.stats(coll)["vectors"]
    out = {"collection": name, "asked": len(set(ids)), "dropped": len(present),
           "documents_reset": reset, "vectors": now, "verified": now == before - len(present)}
    log(f"[drop] {name}: dropped {len(present)} row(s), {reset} document(s) to embed again; "
        f"the table holds {now} (was {before})")
    if not out["verified"]:
        raise CarryMismatch(f"{name}: the table holds {now} rows, {before} - {len(present)} "
                            f"expected; run it again")
    return out
