"""hold.seed — a SHARD seeded from another collection's byte-identical parts.

`louise hold snapshot create <to> --shards-from <from>[:<snapshot>]` (07 §7.3;
docs/notes/v5-migration.md G3). RULE 1: a new collection whose records are, by
its Codex, the records another collection already holds does not parse its
origin again. Its parts are the source snapshot's parts, COPIED (never a
hard link: operator, 2026-11-27, app/format/file_copy.py; a reflink where the
filesystem clones blocks), after a preflight of the bytes they need, each one
checked against the source snapshot's own `root` before it is put in place;
its staging claim and build database are written as a build of it would have
left them; and the snapshot that follows is the normal `snapshot create`.
The result is indistinguishable from a build: the same bytes, the same roots,
the same build database rows.

THE AGREEMENT IS THE RECORDS' (02 §2.7): every field that decides a record
byte — `plugin`, `origin`, `toolchain.platform_image`, `parser`,
`cleaning_version`, `slicing`, `license`, `privacy`, `erasure`, `modality` —
and `record_line` and the layers' chunkers, parameters and rules (`facets` decide no record byte, 2026-11-11)
(the chunk counts and `chunks_root` the build database carries are theirs).
Anything else may differ: that is what a new space is.

Resumable and idempotent (invariant 2): a part already in place with the
entry's root is left; one with another root is refused, never overwritten; a
build database already written is compared with the snapshot, never rewritten.

HER OWN COPY (operator, 2026-11-27, choice B of three; München measured tank
at 4.5 TB free, gutenberg's SHARD is 95 GB, about 2 %): A was a relative link
a part into her sister's SHARD (her sister's re-issue or forget then had to
be followed by every read and hand-over: the independent read of 534b9d48
found four defects in that machinery), C the standard below.

THE STANDARD, ADOPTED 2026-12-20 (operator, choice A; B1 of
docs/notes/sisters-share-the-work.md: ~298 GB held twice on tank):
CONTENT-ADDRESSED STORAGE, app/hold/part_store.py — one store of parts per
filesystem named by their pieces root, as git's object store names objects
by their hash. Where both SHARDs reach one store, a seeded part is a link to
the stored bytes, the source's own copy renamed into the store once its
bytes hashed to the snapshot's root: no byte is copied. Neither tree's link
follows the other's: a re-issue replaces its own path, a forget removes its
own links, and the stored file stays while any tree names it. Elsewhere (two
filesystems), the copy below, as before.
"""
from __future__ import annotations

import os
import re
import sqlite3
from functools import partial
from pathlib import Path
from typing import Any, Callable

from .codex import JSONL, SNAPSHOT_ID_FORM, Codex, CodexError

#: 09 §9.4's snapshot ids: `YYYY-MM`, `YYYY-Www`, either with `.NN` (codex.py)
SNAPSHOT_ID_RE = re.compile(rf"^{SNAPSHOT_ID_FORM}$")

#: The shard entry's fields the build database carries, as (snapshot, build db).
_ROW_FIELDS = (("root", "root"), ("records_root", "records_root"),
               ("chunks_root", "chunks_root"), ("first_id", "first_native_id"),
               ("last_id", "last_native_id"), ("records", "records"),
               ("chunks", "chunks"), ("bytes", "bytes"))


def split_ref(ref: str) -> tuple[str, str | None]:
    """`<from>[:<snapshot>]`. A collection id carries a colon of its own
    (`sha256:…`), so only a trailing segment that IS a snapshot id splits."""
    head, sep, tail = ref.rpartition(":")
    if sep and SNAPSHOT_ID_RE.match(tail):
        return head, tail
    return ref, None


def records_slicing(c: Codex) -> Any:
    """The slicing as it decides record bytes. `slicing.container` "jsonl" is
    what its absence below GRAPH_VERSION means (09 §9.5), so a version-9+
    Codex declaring it and an older one leaving it out hold the same parts
    (wikidata re-created in a version-11 space from its version-8 Codex,
    2026-11-03); "parquet" is other parts. The rule is codex.parts_slicing's,
    which the sister's own check reads too."""
    from .codex import parts_slicing
    return parts_slicing(c.slicing)


def record_differences(a: Codex, b: Codex) -> list[str]:
    """What decides a record byte and differs between two Codexes: 02 §2.7's
    list, `record_line`, and each layer's chunker (id, version,
    params), rule and what that rule reads beyond the record
    (`layers.rule_input`: an `archive:` rule's coverage, from the credits).
    `[]` means their records are the same records, cut the same way."""
    from app.format import layers as layers_mod

    def fields(c: Codex) -> dict[str, Any]:
        return {
            "plugin": c.plugin,
            "origin": c.origin.to_dict(),
            "toolchain.platform_image": c.toolchain.platform_image,
            "parser": c.parser.to_dict(),
            "cleaning_version": c.cleaning_version,
            "slicing": records_slicing(c),
            "license": c.license.to_dict(),
            "privacy": c.privacy,
            "erasure": c.erasure,
            "modality": c.modality,
            "record_line": int(c.record_line or 1),
            # the rule's INPUT too (2026-12-18): one rule over two coverages
            # puts one document in two layers (wikipedia-nemo's chunks FAIL)
            "layers": [(l.chunker.to_dict(), l.rule, layers_mod.rule_input(c, l.rule))
                       for l in c.layers],
        }
    fa, fb = fields(a), fields(b)
    return [k for k in fa if fa[k] != fb[k]]


def refuse_unless_same_records(src: Codex, dst: Codex, what: str) -> None:
    if src.collection_id == dst.collection_id:
        raise CodexError(f"{what}: the source and the target are one collection")
    diff = record_differences(src, dst)
    if diff:
        raise CodexError(
            f"{what}: {dst.collection_id} and {src.collection_id} differ in "
            f"{', '.join(diff)}, which decide record bytes or chunks (02 §2.7) — their "
            f"parts are not the same parts, and nothing is carried")


def snapshot_ids(root: Path, name: str) -> list[str]:
    """The snapshots `name`'s SHARD holds, oldest first; [] where it holds
    none — a collection that holds no records (EUR-Lex5, 2026-11-20). Asks
    only whether they exist, never loads one: a snapshot that does not load
    is an error of its own, not "no records"."""
    from . import collection as col
    d = col.shard_dir_of(Path(root), name) / "snapshots"
    return sorted(p.stem for p in d.glob("*.json") if not p.name.endswith(".sig.json")) if d.is_dir() else []


def latest_snapshot(root: Path, name: str, snapshot_id: str | None = None):
    """The named snapshot of `name`'s SHARD, or its latest."""
    from . import collection as col, shard as shard_mod, snapshot as sn
    d = col.shard_dir_of(Path(root), name)
    if snapshot_id:
        p = d / shard_mod.snapshot_path(snapshot_id)
        if not p.is_file():
            raise CodexError(f"{name} holds no snapshot {snapshot_id!r}")
        return sn.load(p)
    ids = snapshot_ids(root, name)
    if not ids:
        raise CodexError(f"{name} holds no snapshot: there are no parts to name")
    return sn.load(d / "snapshots" / f"{ids[-1]}.json")


def parts_of(snap) -> list[tuple[str, int, str]]:
    """Every part a snapshot names, as (path, bytes, root)."""
    out = [(s.path, s.bytes, s.root) for s in snap.shards]
    out += [(r.path, r.bytes, r.root) for r in snap.relations]
    out += [(f.path, f.bytes, f.root) for f in snap.figures]
    return out


def source_parts_of(snap) -> list[tuple[str, int, str]]:
    """The parts a seeded snapshot holds AS ITS SOURCE'S — its record shards
    and figures containers — as (path, bytes, root). Not its relations: a
    snapshot writes them for its own id (each edge names the snapshot it was
    first seen in, 09 §9.14), so one seeded under P.01 (09 §9.4) holds
    relations of its own beside its source's identical records."""
    out = [(s.path, s.bytes, s.root) for s in snap.shards]
    out += [(f.path, f.bytes, f.root) for f in snap.figures]
    return out


def unlisted_figures(src_shard: Path, snap) -> list[tuple[str, int]]:
    """THE FIGURES CONTAINERS THE SOURCE HOLDS AND ITS SNAPSHOT DOES NOT LIST,
    beside a record shard the snapshot does list: (path, bytes). A collection
    whose figures are ORIGIN-ONLY (the Louvre: app/rage/origin_only.py
    `figures_line`) builds and holds its containers like the Met's and
    publishes none, so its snapshots list no figures part — and a seed that
    copied the snapshot's parts alone left them behind (#240's sibling,
    München 2026-12-17: louvre's re-creation held no figures/, its figures
    embed met 36,635 FileNotFoundError; the predecessor's 5.4 GB went with
    its forget). Held bytes are carried as the records that name them are."""
    from . import shard as shard_mod
    listed = {f.path for f in snap.figures}
    out = []
    for s in snap.shards:
        path = shard_mod.figures_path(s.slice, s.n)
        p = Path(src_shard) / path
        if path not in listed and p.is_file():
            out.append((path, p.stat().st_size))
    return out


def _copy(src: Path, dst: Path, root: str, *, trees: tuple[Path, Path] | None = None,
          hashed: str | None = None) -> str:
    """`dst` holding `src`'s bytes, checked against `root` before it
    appears: "copied", or "present" when it already was.

    HELD ONCE (B1, app/hold/part_store.py): where the two SHARD `trees`
    (source, target) share a store on one filesystem, `src` is held by the
    store — renamed into it once its own bytes hashed to `root` — and `dst`
    is a link to it: no byte is copied. Elsewhere, a COPY as before.
    `hashed`: this pass's root of `src`'s bytes, when it computed one."""
    from . import part_store, shard as shard_mod
    from ..format.file_copy import _cp
    if dst.exists():
        held = part_store.stored_target(dst)
        if held is not None and part_store.root_of_stored(held) == root:
            return "present"                  # its name is its root, hashed when it was stored
        if shard_mod.pieces_root_of(dst) == root:
            return "present"
        raise CodexError(
            f"{dst} exists and its pieces root is not the source snapshot's "
            f"{root[:23]}…; a part is never overwritten here — move it aside")
    part_store.heal(src)
    if not src.is_file():
        raise CodexError(f"{src}: the source snapshot names this part and the source "
                         f"SHARD does not hold it")
    if trees is not None and part_store.is_part_name(dst.name) and part_store.shares_store(*trees):
        held = part_store.stored_target(src)
        got = part_store.root_of_stored(held) if held is not None else (hashed or shard_mod.pieces_root_of(src))
        if got != root:
            raise CodexError(
                f"{src}: its pieces root is {got[:23]}… and the source snapshot "
                f"names {root[:23]}… — the source SHARD no longer holds that "
                f"snapshot's part (re-issued since?); nothing is seeded from it")
        part_store.link(dst, part_store.store(src, trees[0], root, hashed=got))
        return "copied"
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.seed")
    tmp.unlink(missing_ok=True)
    try:
        _cp(src, tmp)
        got = shard_mod.pieces_root_of(tmp)
        if got != root:
            raise CodexError(
                f"{src}: its pieces root is {got[:23]}… and the source snapshot "
                f"names {root[:23]}… — the source SHARD no longer holds that "
                f"snapshot's part (re-issued since?); nothing is seeded from it")
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)
    return "copied"


def _copy_hashed(verified: dict[str, str], path: str, src: Path, dst: Path, root: str, *,
                 trees: tuple[Path, Path] | None = None) -> str:
    """`_copy`, and `path` -> `root` in `verified` once the bytes in place
    hashed to it — which `_copy` checks of every part, copied or present.
    The seeded snapshot's `roots` reads that instead of hashing every part a
    second time (`check.Ctx.verified`; seeded_checks.attest_seeded). Threads
    write distinct keys: one dict assignment each, atomic under the GIL."""
    got = _copy(src, dst, root, trees=trees)
    verified[path] = root
    return got


#: SHARD PARTS COPIED AT ONCE (München, 2026-12-17: gutenberg-nemo's re-create
#: seeded 104 GB one part at a time at ~33 MB/s, tank's four raidz1 HDDs at
#: ~55 % busy — 12–21 MB/s read each, block cloning working, 422G cloned —
#: so a single stream of copy-then-verify left the pool idle half the time).
#: Threads, not processes: each copy is `cp` and a read of its bytes, I/O
#: that releases the GIL. Bounded by the node profile's `parallel.processes()`
#: (the suite pins it to 1, which keeps every caller serial there).
SEED_COPIES = 4


def _copy_parts(jobs: list[Callable[[], str]], counts: dict[str, int], *,
                copies: int | None = None) -> None:
    """Run the part copies `jobs` (each `_copy`, returning "copied" or
    "present") up to `copies` at a time, counting their outcomes.

    A stop (SIGTERM raises KeyboardInterrupt in the main thread, louise.py
    `_stopped`) or a refusal cancels the copies not started; those in flight
    finish whole — each is a hidden tmp renamed into place only once its root
    matches — so a stop loses nothing and a resume finds them "present"
    (invariant 2). The first failure in the parts' order is the one raised.

    THE STANDARD: `concurrent.futures.ThreadPoolExecutor` with
    `shutdown(cancel_futures=True)`; the house pattern is `forget.stores_under`.
    `cancel_futures` acts only once the main thread reaches it: until then a
    free copy thread takes the next job (the suite of 2026-12-26 saw all 20
    start behind a refusal while the main thread was descheduled). So the
    failing copy's own thread, and the main thread on a stop, set `ended`,
    and a job taken after it returns at once without starting."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from app.engines import parallel
    if not jobs:
        return
    n = max(1, min(int(copies or SEED_COPIES), parallel.processes(), len(jobs)))
    if n == 1:
        for job in jobs:
            counts[job()] += 1
        return
    ended = threading.Event()

    def guarded(job: Callable[[], str]) -> Callable[[], str | None]:
        def run() -> str | None:
            if ended.is_set():
                return None                          # not started: a resume copies it
            try:
                return job()
            except BaseException:
                ended.set()
                raise
        return run
    pool = ThreadPoolExecutor(max_workers=n, thread_name_prefix="seed-copy")
    try:
        futures = [pool.submit(guarded(job)) for job in jobs]
        for f in futures:
            outcome = f.result()
            if outcome is not None:
                counts[outcome] += 1
    except BaseException:
        ended.set()
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def _carry_unlisted(src_shard: Path, dst_shard: Path, snap, from_name: str, to_name: str,
                    counts: dict[str, int]) -> int:
    """The source's held figures containers its snapshot does not list
    (`unlisted_figures`), carried beside the parts: by a creator's seed and a
    HOLDER's alike (eurlex5-nemo-1024, 2026-12-17: seeded from EUR-Lex5
    before eb6fd088, it held none of EUR-Lex5's 12,600 containers, and a
    second `--shards-from` took the holder's path — its snapshot names
    EUR-Lex5's parts — which copied listed parts only). Only what the source
    HOLDS: a holder whose source has no container (Perugia's gutenberg) gets
    none. The number carried."""
    held = unlisted_figures(src_shard, snap)
    if held:
        _preflight(src_shard, dst_shard, [(p, b, "") for p, b in held],
                   f"carrying {from_name}'s held figures containers to {to_name}")
        _copy_parts([partial(_copy_unlisted, src_shard / path, dst_shard / path,
                             trees=(src_shard, dst_shard))
                     for path, _bytes in held], counts)
    return len(held)


def _copy_unlisted(src: Path, dst: Path, *, trees: tuple[Path, Path] | None = None) -> str:
    """A held figures container no snapshot lists: the source's own root,
    read before the copy — it has no published root to hold it to, and its
    copy must give back the same bytes."""
    from . import part_store, shard as shard_mod
    part_store.heal(src)
    held = part_store.stored_target(src)
    root = part_store.root_of_stored(held) if held is not None else shard_mod.file_root(src)[0]
    return _copy(src, dst, root, trees=trees, hashed=root)


def _preflight(src_shard: Path, dst_shard: Path, parts: list[tuple[str, int, str]], what: str) -> None:
    """The bytes of the parts the target does not hold yet, against the free
    space on its SHARD's filesystem (app/format/file_copy.py): nothing is copied
    when they do not fit. None where the two trees share a store (B1): each
    part is then a link to the bytes held once."""
    from . import part_store
    from ..format.file_copy import preflight
    if part_store.shares_store(src_shard, dst_shard):
        return
    need = sum(int(b) for path, b, _r in parts
               if not (dst_shard / path).exists() and (src_shard / path).is_file())
    preflight(need, dst_shard, what)


def _rows(con) -> dict[tuple[str, int], dict]:
    con.row_factory = sqlite3.Row
    return {(r["slice"], r["n"]): dict(r) for r in con.execute("SELECT * FROM shards")}


def _mismatch(rows: dict[tuple[str, int], dict], snap) -> list[str]:
    """Snapshot shards the build database rows do not describe exactly."""
    out = []
    for s in snap.shards:
        r = rows.get((s.slice, s.n))
        if r is None:
            out.append(f"{s.slice}/{s.n:05d}: no row")
            continue
        bad = [a for a, b in _ROW_FIELDS if getattr(s, a) != r.get(b)]
        if r.get("path") != s.path:
            bad.append("path")
        if bad:
            out.append(f"{s.slice}/{s.n:05d}: {', '.join(bad)}")
    return out


def part_record_dates(plugin: str, path: str) -> tuple[str | None, str | None]:
    """One part's newest per-record cutoff date and the uid of its first
    record with none, by THE BUILD'S OWN KEY (app/pack/cutoff.py
    `record_key`, what `pack.build._newest_key` and `_first_undated` take
    over the records a part holds) — streamed, one record at a time.
    Module-level: `parallel.each_part` runs it in its children."""
    from app.pack import cutoff as cutoff_mod
    from app.pack.records import iter_records
    newest: str | None = None
    undated: str | None = None
    for record in iter_records(Path(path)):
        key = cutoff_mod.record_key(plugin, record)
        if key is None:
            if undated is None:
                undated = str(record.get("uid"))
        elif newest is None or key > newest:
            newest = key
    return newest, undated


def _record_dates(plugin: str, dst_shard: Path, snap) -> tuple[str, str]:
    """The two facts a build records about its records' dates (build.db
    meta `newest_key`, `undated_uid`; 06 §6.2 record-date), computed over
    the snapshot's parts in the build's order of parts, as the build folds
    them: the newest key ("" for none dated) and the first record kept with
    none ("" for none). A plugin with no per-record rule has neither."""
    from app.engines import parallel
    from app.pack import cutoff as cutoff_mod
    if plugin not in cutoff_mod.KEY_OF:
        return "", ""
    tasks = [(plugin, str(Path(dst_shard) / s.path))
             for s in sorted(snap.shards, key=lambda s: (s.slice, s.n))]
    newest, undated = "", ""
    for n, u in parallel.each_part(part_record_dates, tasks):
        if n is not None and n > newest:
            newest = n
        if u is not None and not undated:
            undated = u
    return newest, undated


def _stamp_record_dates(db: Path, plugin: str, dst_shard: Path, snap, *, always: bool) -> str:
    """A SEEDED BUILD SAYS HOW NEW ITS RECORDS ARE, as a build of them would
    (München, 2026-12-17: gutenberg-nemo's re-create, its build database
    seeded from one written before 2026-12-12, was refused by `snapshot
    create` — "does not say how new its records are" — after 16 minutes of
    seeding). RULE 1: the parts are the source snapshot's bytes, each
    checked against its root, so their records are the ones a build wrote;
    the facts are computed from those records with the build's own key,
    never stamped from the snapshot's cut — a seed that ASSERTED the
    records sit within a period's cutoff would pass a snapshot that holds
    records past it. `snapshot create` then judges them as it judges a
    build's. Recomputed on a fresh seed (`always`: a source built after
    2026-12-12 folded in the parts it cut after the snapshot too); on a
    database already seeded, only where absent."""
    from app.pack import build as pack_build
    con = sqlite3.connect(db, isolation_level=None)
    try:
        con.row_factory = sqlite3.Row
        have = {k: pack_build._meta(con, k) for k in (pack_build.NEWEST_KEY, pack_build.UNDATED_KEY)}
    finally:
        con.close()
    if not always and None not in have.values():
        return ""
    newest, undated = _record_dates(plugin, dst_shard, snap)
    con = sqlite3.connect(db, isolation_level=None)
    try:
        con.execute("BEGIN IMMEDIATE")
        pack_build._set_meta(con, pack_build.NEWEST_KEY, newest)
        pack_build._set_meta(con, pack_build.UNDATED_KEY, undated)
        con.execute("COMMIT")
    finally:
        con.close()
    return (f"; its records' dates read from its parts: newest {newest or 'none dated'}, "
            f"first undated {undated or 'none'}")


def seeded_snapshot_id(codex, src_id: str, staging: Path) -> tuple[str, str | None]:
    """The id a seeded snapshot takes, and why where it is not its source's.

    Its source's (09 §9.4: a FIRST snapshot takes the id it is given; a
    carry names its predecessor's) — UNLESS the seeded records reach past
    that period's record-date cutoff (06 §6.2), which a source snapshot made
    before 2026-12-12 can: no build cut at the cutoff then, and gutenberg-
    nemo's "2026-10", made mid-November, holds 121 books issued 2026-11-01..15
    (München, 2026-12-17). Those records are what was held at an instant
    after the cutoff, and 09 §9.4 names that snapshot since 2026-12-08: one
    WITHIN the period that followed, `P.01`, whose cutoff is the instant it
    was made ("every record held then belongs"). The id is the first such
    period whose own cutoff the records do not pass — `2026-10.01` for
    records newest 2026-11-15 — so it says what they are, never a closed
    period they would claim whole. RULE 1 (amendment, 2026-12-17, recorded
    at 09 §9.4): the predecessor's id would force a records build that
    leaves those books out where the identical parts can be kept.

    Where the staged build does not say how new its records are, or the
    Codex has no per-record cutoff, the source's id stands and `snapshot
    create` judges it in its own words."""
    from . import records as rec, snapshot as sn
    from app.pack import build as pack_build
    want = rec.build_until(codex, src_id)
    if want is None:
        return src_id, None
    newest, undated = pack_build.staged_newest(staging), pack_build.staged_undated(staging)
    if newest is None or undated is None or (newest <= want and not undated):
        return src_id, None
    period = sn.period_of(src_id)
    for _ in range(10_000):                       # bounded: a cutoff past `newest` is reached
        nxt = sn.next_snapshot_id(period)
        until = rec.build_until(codex, nxt)
        if undated or until is None or newest <= until:
            break
        period = nxt
    sid = sn.next_within_id(period)
    past = f"its records reach {newest}" if newest > want else ""
    none = f"it holds a record with no cutoff date ({undated})" if undated else ""
    return sid, (f"{src_id} is cut at {want} and {' and '.join(x for x in (past, none) if x)}: they are "
                 f"the records held at an instant after it, a snapshot within the period that followed "
                 f"(09 §9.4)")


def _write_build_db(src_db: Path, dst_db: Path, snap, *, plugin: str, dst_shard: Path) -> str:
    """The target's build database: the source's, as SQLite's backup copies
    it (plan, cursor, meta — a later `records build` of the target resumes
    exactly where the source's would), its shard rows those of the
    snapshot. Rows the source cut after the snapshot are left out: those
    parts are not in the target's SHARD, and its next build cuts them. The
    records' dates (`_stamp_record_dates`) are its parts'."""
    if dst_db.is_file():
        con = sqlite3.connect(dst_db)
        try:
            bad = _mismatch(_rows(con), snap)
            extra = set(_rows(con)) - {(s.slice, s.n) for s in snap.shards}
        finally:
            con.close()
        if bad or extra:
            detail = bad[:3] + ([f"{len(extra)} row(s) beyond it"] if extra else [])
            raise CodexError(
                f"{dst_db} exists and does not describe the source snapshot "
                f"({'; '.join(detail)}); the target's staging holds another build "
                f"— move it aside")
        return "present" + _stamp_record_dates(dst_db, plugin, dst_shard, snap, always=False)
    if not src_db.is_file():
        raise CodexError(
            f"{src_db}: the source has no build database, so nothing says how its "
            f"parts were cut (the plan and cursor a later build resumes from); a "
            f"source whose parts were fetched, not built, cannot seed a build")
    tmp = dst_db.with_name(dst_db.name + ".seed")
    for p in (tmp, Path(f"{tmp}-wal"), Path(f"{tmp}-shm"), Path(f"{tmp}-journal")):
        p.unlink(missing_ok=True)
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{src_db.as_posix()}?mode=ro", uri=True)
    dst = sqlite3.connect(tmp, isolation_level=None)
    try:
        src.backup(dst)
        bad = _mismatch(_rows(dst), snap)
        if bad:
            raise CodexError(
                f"{src_db} does not describe the source snapshot ({'; '.join(bad[:3])}); "
                f"its parts' entries cannot be taken from it")
        keep = {(s.slice, s.n) for s in snap.shards}
        later = [k for k in _rows(dst) if k not in keep]
        dst.execute("BEGIN IMMEDIATE")
        dst.executemany("DELETE FROM shards WHERE slice=? AND n=?", later)
        dst.execute("COMMIT")
    finally:
        src.close()
        dst.close()
    # the dates in the tmp, before it is put in place: a seeded database
    # never stands without them
    said = _stamp_record_dates(tmp, plugin, dst_shard, snap, always=True)
    con = sqlite3.connect(tmp, isolation_level=None)
    try:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        con.close()
    os.replace(tmp, dst_db)
    for p in (Path(f"{tmp}-wal"), Path(f"{tmp}-shm")):
        p.unlink(missing_ok=True)
    return "written" + said


def holds_the_snapshot(root, to_name: str, snap) -> bool:
    """Does `to_name` already hold a snapshot of `snap`'s id naming the same
    parts — fetched, signed by the peer that created it? Then this peer is a
    HOLDER of that snapshot, not its creator (`seed_holder`)."""
    try:
        mine = latest_snapshot(root, to_name, snap.snapshot_id)
    except CodexError:
        return False
    return sorted(parts_of(mine)) == sorted(parts_of(snap))


def seed_holder(root, to_ref: str, from_ref: str, *, from_snapshot: str | None = None,
                log: Callable[[str], None] = print) -> dict[str, Any]:
    """A HOLDER's seeding (Perugia, 2026-10-21): the target already holds the
    snapshot (fetched and signed by the peer that created it, `share fetch`
    of a records twin), so nothing is created or signed here — the parts
    this peer's source holds are copied into the target's SHARD, checked
    against the snapshot's roots, and a part the source does not hold is
    ABSENT, not a refusal: a holder holds a selection (`kinds`, `slices`),
    and the fetch beat takes what its file asks for. The creator's seeding
    (`seed_shards`) still requires every part, because its snapshot is
    computed from them. Perugia never held gutenberg's 1,530 figures
    containers (101 GB; its file takes records and vectors), and the
    creator's rule stopped its adoption of the twin at the first one."""
    from . import collection as col, records as rec
    root = Path(root)
    to_name, to = col.resolve(root, to_ref)
    from_name, src = col.resolve(root, from_ref)
    refuse_unless_same_records(src, to, "--shards-from")
    rec.local_collection(root, from_name, src)            # invariant 9: through THE gate
    rec.local_collection(root, to_name, to)
    snap = latest_snapshot(root, from_name, from_snapshot)
    mine = latest_snapshot(root, to_name, snap.snapshot_id)
    if sorted(parts_of(mine)) != sorted(parts_of(snap)):
        raise CodexError(f"{to_name}'s snapshot {mine.snapshot_id} does not name the parts {from_name}'s "
                         f"names; a holder copies only the parts of the snapshot it holds")
    src_shard, dst_shard = col.shard_dir_of(root, from_name), col.shard_dir_of(root, to_name)
    _preflight(src_shard, dst_shard, parts_of(snap), f"seeding {to_name}'s SHARD from {from_name}")
    counts = {"copied": 0, "present": 0, "absent": 0}
    absent: list[str] = []
    jobs: list[Callable[[], str]] = []
    verified: dict[str, str] = {}
    for path, _bytes, part_root in parts_of(snap):
        if not (src_shard / path).is_file() and not (dst_shard / path).exists():
            counts["absent"] += 1
            absent.append(path)
            continue
        jobs.append(partial(_copy_hashed, verified, path, src_shard / path, dst_shard / path, part_root,
                            trees=(src_shard, dst_shard)))
    _copy_parts(jobs, counts)
    unlisted = _carry_unlisted(src_shard, dst_shard, snap, from_name, to_name, counts)
    log(f"[snapshot create] {to_name}: holds {snap.snapshot_id} already (fetched, signed by its creator); "
        f"seeded from {from_name} — {counts['copied']} copied, "
        f"{counts['present']} already in place, {counts['absent']} not held by {from_name}"
        + (f" (e.g. {absent[0]}): a holder's selection, fetched if its file asks for them" if absent else "")
        + (f"; {unlisted} held figures container(s) its snapshot does not list, carried beside them "
           f"(in the counts above)" if unlisted else ""))
    return {"from": src.collection_id, "to": to.collection_id, "snapshot_id": snap.snapshot_id,
            "snapshot": mine.hash, "parts": counts, "holder": True, "verified": verified}


def seed_shards(root, to_ref: str, from_ref: str, *, from_snapshot: str | None = None,
                log: Callable[[str], None] = print) -> dict[str, Any]:
    """Seed `to_ref`'s SHARD and staging from `from_ref`'s snapshot (G3). The
    caller holds `to_ref`'s write lock; `snapshot create` follows."""
    from . import collection as col, records as rec
    from app.pack import build as pack_build

    root = Path(root)
    to_name, to = col.resolve(root, to_ref)
    from_name, src = col.resolve(root, from_ref)
    refuse_unless_same_records(src, to, "--shards-from")
    # invariant 9: the source's records are USED here, and the target's are
    # about to be — each through THE gate
    rec.local_collection(root, from_name, src)
    rec.local_collection(root, to_name, to)
    snap = latest_snapshot(root, from_name, from_snapshot)
    if snap.collection_id != src.collection_id:
        raise CodexError(f"{from_name}: snapshot {snap.snapshot_id} names "
                         f"{snap.collection_id}, not its Codex {src.collection_id}")

    staging = root / to_name / rec.STATE / rec.BUILD
    # the claim first: it says what this staging is a build OF, and a staging
    # holding another build is refused here as `records build` refuses it
    rec._claim_staging(staging, to)

    src_shard, dst_shard = col.shard_dir_of(root, from_name), col.shard_dir_of(root, to_name)
    _preflight(src_shard, dst_shard, parts_of(snap), f"seeding {to_name}'s SHARD from {from_name}")
    counts = {"copied": 0, "present": 0}
    verified: dict[str, str] = {}
    _copy_parts([partial(_copy_hashed, verified, path, src_shard / path, dst_shard / path, part_root,
                         trees=(src_shard, dst_shard))
                 for path, _bytes, part_root in parts_of(snap)], counts)
    _carry_unlisted(src_shard, dst_shard, snap, from_name, to_name, counts)

    db = _write_build_db(root / from_name / rec.STATE / rec.BUILD / pack_build.BUILD_DIR
                         / pack_build.BUILD_DB,
                         staging / pack_build.BUILD_DIR / pack_build.BUILD_DB, snap,
                         plugin=to.plugin, dst_shard=dst_shard)
    sid, why = seeded_snapshot_id(to, snap.snapshot_id, staging)
    out = {"from": src.collection_id, "to": to.collection_id,
           "snapshot_id": sid, "source_snapshot_id": snap.snapshot_id, "snapshot": snap.hash,
           "parts": counts, "build_db": db, "verified": verified}
    if why:
        out["snapshot_id_why"] = why
    log(f"[snapshot create] {to_name}: seeded from {from_name} {snap.snapshot_id} — "
        f"{counts['copied']} copied, "
        f"{counts['present']} already in place; build database {db}"
        + (f"; its snapshot is {sid}, not {snap.snapshot_id}: {why}" if why else ""))
    return out


#: what a seeded part must reproduce of its source part, beyond its bytes.
#: NOT `tokens`: it is chunks × the SPACE's ctx (snapshot.Shard), so a sister
#: in another space — an encoder sister, `--encoder-from` — states it for her
#: own ctx (München, 2026-11-28: gutenberg-nemo's carry withdrawn for
#: "lang=ar/1: tokens 32764 != 32768", 4 chunks × 8191 against × 8192). It is
#: held to `chunks × ctx` of HER Codex instead (`part_differences`)
SAME = ("root", "records_root", "first_id", "last_id", "records", "chunks", "chunks_root", "bytes")


def part_differences(have: dict, want: dict, ctx: int) -> list[str]:
    """What the seeded parts `have` (by (slice, n)) do not reproduce of the
    source's `want`: a part missing or extra, a SAME field that differs, or a
    `tokens` that is not its own `chunks × ctx`."""
    bad = [f"{k[0]}/{k[1]}: {'missing' if k not in have else 'extra'}"
           for k in sorted(set(have) ^ set(want))]
    for k in sorted(set(have) & set(want)):
        for f in SAME:
            if getattr(have[k], f) != getattr(want[k], f):
                bad.append(f"{k[0]}/{k[1]}: {f} {getattr(have[k], f)!r} != {getattr(want[k], f)!r}")
        if have[k].tokens != have[k].chunks * ctx:
            bad.append(f"{k[0]}/{k[1]}: tokens {have[k].tokens!r} != chunks × ctx "
                       f"{have[k].chunks * ctx!r}")
    return bad


def same_parts_or_withdraw(root, to_name: str, snap, from_ref: str,
                           from_snapshot: str | None = None) -> list[str]:
    """After `snapshot create --shards-from`: every part of the new snapshot
    must equal the source snapshot's (03 §3.4, amended 2026-10-09 — seeding
    builds nothing, so what this image computed over the parts must be what
    the reference computed). Returns the differences; when there are any,
    the new snapshot's files are removed, so nothing names a cut this image
    alone produced."""
    from . import collection as col, shard as shard_mod
    root = Path(root)
    from_name, _ = col.resolve(root, from_ref)
    src = latest_snapshot(root, from_name, from_snapshot or snap.snapshot_id)
    have = {(s.slice, s.n): s for s in snap.shards}
    want = {(s.slice, s.n): s for s in src.shards}
    _to, mine = col.resolve(root, to_name)
    bad = part_differences(have, want, mine.space.ctx)
    if bad:
        d = col.shard_dir_of(root, to_name)
        for p in (d / shard_mod.snapshot_path(snap.snapshot_id),
                  (d / shard_mod.snapshot_path(snap.snapshot_id)).with_suffix(".sig.json")):
            if p.is_file():
                p.unlink()
    return bad
