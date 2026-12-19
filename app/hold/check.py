"""`hold check` — the validation plan of 03 §3.2, run and attested.

Migration plan step 5. The plan is the Codex's `validation` block: which
checks apply, and how much each sampled one draws. NOTHING EXECUTABLE
TRAVELS INSIDE A COLLECTION — the checks are platform code, open, the
same for everyone and pinned by the Codex's toolchain digest — so a
publisher who wants weaker checks has to publish a different collection.

THREE OUTCOMES, NOT TWO (03 §3.1). `pass`, `fail` and INCONCLUSIVE:
"neither a failure nor a pass — it produces no attestation and no flag,
it is reported with its reason, and it is retried". Every check here can
return the third, and several of them do nothing else yet, because their
prerequisites are later steps. That is reported as what it is rather than
skipped silently: a plan naming `centres` on a peer with no vector index
must say so, not quietly shrink to the checks that happen to be built.

`validation.json` IS CHECKED AGAINST THE CODEX, not read instead of it.
02 §2.6 puts the block in the SHARD for tools; the Codex is the plan, and
a copy where the two differ is refused before any check runs. Otherwise
the file is a place to publish a weaker plan than the one the identity
covers.

AN ATTESTATION IS THE SIGNED RESULT OF ONE COMPLETED CHECK (09 §9.8),
written per check and never per run — a run that failed one check of six
still proves the other five, and a peer that could only attest whole runs
would publish nothing whenever one check was inconclusive.
"""
from __future__ import annotations

import math
import re

import contextlib
import dataclasses
import hashlib
import json
import time
from array import array
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from . import codex as cx
from . import shard as shard_mod
from . import envelope as env
from . import records as rec
from . import snapshot as snap
from .codex import CodexError

PASS, FAIL, INCONCLUSIVE = "pass", "fail", "inconclusive"

#: 03 §3.2's default: "the fraction of shards per sampled check … the
#: default is `"0.05"`, always at least one shard".
DEFAULT_FRACTION = "0.05"

#: What ONE `records-vs-origin` run may read of the origin, in bytes (03 §3.2;
#: operator, 2026-09-20: "10.5 GiB are too much, limit the test to some
#: hundred MB"). The shard sample alone does not bound it: a record shard is
#: cut by the COLLECTION's slices and an origin file by the ORIGIN's, so 5 % of
#: PubMed's shards — 68 of 1,358, sliced by year — reach into about 249 of its
#: baseline files, 10.5 GiB to fetch for every check on every peer. Fixed by
#: the platform and not by the plan, for 09 §9.3's reason: a creator who could
#: set it could set it backwards. A run may RAISE it (`--origin-mib`), never
#: lower it.
ORIGIN_BYTES = 256 << 20
#: A network origin that does not list this many units IN A ROW is away: the
#: check stops asking rather than spending a request per sampled unit
UNWEIGHED_STOP = 8
#: A unit whose re-fetch ran out its own bound (unit_origin.UNIT_DEADLINE_S,
#: 120 s) is an origin that answers too slowly to weigh: this many IN A ROW
#: stop the check asking — 3 × 120 s, not UNWEIGHED_STOP's 8 × 120 s = 16 min
#: (review of be1d2cad, N1)
AWAY_STOP = 3


class CheckError(CodexError):
    """The plan could not be run — not a verdict about the collection."""


@dataclass(frozen=True)
class Outcome:
    check: str
    result: str
    detail: dict[str, Any] = field(default_factory=dict)
    seed: bytes | None = None
    shards: tuple[str, ...] = ()
    why: str = ""
    #: how long the check took, wall clock — the report's and the log's, never
    #: the attestation's (signed and published, 09 §9.8): a split of a run's
    #: time by check is measured, not inferred (München, 2026-11-28: a 36.5-min
    #: scheduled check whose report named no time)
    secs: float | None = field(default=None, compare=False)
    #: the id of THIS PEER'S OWN attestation the outcome is read from, the
    #: check not run again (`seeded_checks.kept`, 03 §3.2 amended 2026-12-18):
    #: nothing new is attested for it — the report names that attestation
    kept: str | None = field(default=None, compare=False)

    @property
    def attestable(self) -> bool:
        """09 §9.8: "A check that could not run — *inconclusive* (03 §3.1)
        — produces no attestation.\""""
        return self.result in (PASS, FAIL)


@dataclass(frozen=True)
class Report:
    collection_id: str
    snapshot_id: str
    snapshot_hash: str
    outcomes: tuple[Outcome, ...]
    attestations: dict[str, str] = field(default_factory=dict)  # check -> id

    @property
    def ok(self) -> bool:
        return not any(o.result == FAIL for o in self.outcomes)

    def outcome(self, check: str) -> Outcome | None:
        return next((o for o in self.outcomes if o.check == check), None)

    def to_json(self) -> dict[str, Any]:
        """09 §9.8's `hold check --json`."""
        return {"collection_id": self.collection_id,
                "snapshot_id": self.snapshot_id,
                "snapshot_hash": self.snapshot_hash,
                "checks": [{"check": o.check, "result": o.result,
                            "detail": o.detail,
                            "attestation": self.attestations.get(o.check),
                            "secs": None if o.secs is None else round(o.secs, 1)}
                           for o in self.outcomes]}


# --------------------------------------------------------------------------
# the plan

def plan_of(root, name: str, codex) -> tuple[str, ...]:
    """The checks this collection's plan names, `validation.json` agreeing.

    03 §3.2: "`validation.json` in the SHARD (02 §2.6) is that block
    written out for tools, and `hold check` refuses a copy where the two
    differ". The Codex is the plan; the file is a convenience, and a
    convenience that could disagree with the identity would be a place to
    publish a weaker plan than the one the identity covers.
    """
    want = cx.canonical_json(codex.validation.to_dict())
    p = Path(root) / name / "shard" / shard_mod.VALIDATION_PATH
    if p.is_file():
        got = p.read_bytes()
        if got != want:
            raise CheckError(
                f"{name}: shard/{shard_mod.VALIDATION_PATH} differs from the "
                f"Codex's `validation` block. The Codex is the plan and the "
                f"file is a copy of it for tools (03 §3.2); a copy that may "
                f"differ is a place to publish a weaker plan than the "
                f"identity covers. `hold records validation {name}` rewrites "
                f"it")
    unknown = [c for c in codex.validation.checks if c not in cx.PLAN_CHECKS]
    if unknown:
        raise CheckError(
            f"{name}: the plan names {', '.join(unknown)}, which is no row of "
            f"03 §3.2's table. A plan may name only those, and a collection "
            f"whose plan names another is refused at create and at check "
            f"alike")
    return tuple(codex.validation.checks)


def fraction_for(codex, check: str, override: str | None = None) -> str:
    """The plan's shard fraction for a sampled check, raised by `--sample`.

    07 §7.3: "`--sample F` raises the plan's sample for this run and
    cannot lower it".
    """
    from decimal import Decimal
    s = codex.validation.sample or {}
    entry = s.get(check)
    if not isinstance(entry, dict) and check == "vectors-sample":
        entry = s.get("chunks")            # the recipe's spelling (09 §9.3)
    want = Decimal(str(entry.get("shards"))) if isinstance(entry, dict) \
        and entry.get("shards") else Decimal(DEFAULT_FRACTION)
    if override is not None:
        want = max(want, Decimal(str(override)))
    return str(want)


def sampled_shards(codex, snapshot: snap.Snapshot, check: str, *, seed: bytes,
                   override: str | None = None) -> list[snap.Shard]:
    names = {f"{s.slice}/{s.n:05d}": s for s in snapshot.shards}
    if not names:
        return []
    n = cx.sample_size(fraction_for(codex, check, override), len(names))
    return [names[k] for k in cx.sample(seed, n, iter(sorted(names)))]


_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def shard_name(text) -> str | None:
    """`<slice>/<NNNNN>` from what names a part: that itself, an
    attestation's `<collection_id>/<slice>/<NNNNN>`, or the member path
    `records/<slice>/<NNNNN>.<container suffix>`. THE SLICE AS THE SNAPSHOT
    NAMES IT, "/" and all (München, 2026-11-13: legi's slices are
    `kind=…/year=…`, and the last two segments alone named none of its
    parts — "this peer holds none of the sampled shards"). None when it
    names no part."""
    s = str(text)
    if s.startswith("records/"):
        s = s[len("records/"):]
        for suffix in shard_mod.PART_SUFFIX.values():
            if s.endswith(suffix):
                s = s[:-len(suffix)]
                break
    head, sep, rest = s.partition("/")
    if sep and _DIGEST.fullmatch(head):
        s = rest
    slice_, sep, n = s.rpartition("/")
    if not sep or not slice_ or len(n) != 5 or not n.isdigit():
        return None
    return s


def _none_held(ctx) -> str:
    """Why a check ran on no part: none of the sample is held here, or the
    parts it was asked for are not parts of this snapshot."""
    if ctx.only_shards is None:
        return "this peer holds none of the sampled shards"
    listed = {f"{s.slice}/{s.n:05d}" for s in ctx.snapshot.shards}
    unknown = sorted(str(x) for x in ctx.only_shards if (shard_name(x) or str(x)) not in listed)
    if unknown:
        return (f"snapshot {ctx.snapshot.snapshot_id} lists no part named {', '.join(unknown[:5])}"
                + (f" (+{len(unknown) - 5})" if len(unknown) > 5 else "")
                + ": a part is `<slice>/<NNNNN>`, its slice as the snapshot names it")
    return "this peer holds none of the parts asked for"


def _shards(ctx, check: str, *, every: bool = False) -> list[snap.Shard]:
    """The shards a check runs on: the named ones when a claim is being
    reproduced (`only_shards`), else every shard (`roots`) or the seeded
    sample of the plan."""
    if ctx.only_shards is not None:
        want = {shard_name(x) or str(x) for x in ctx.only_shards}
        return [s for s in ctx.snapshot.shards if f"{s.slice}/{s.n:05d}" in want]
    if every:
        return list(ctx.snapshot.shards)
    return sampled_shards(ctx.codex, ctx.snapshot, check, seed=ctx.seed, override=ctx.override)


# --------------------------------------------------------------------------
# the context every check gets

@dataclass(frozen=True)
class Ctx:
    root: Path
    name: str
    codex: Any
    snapshot: snap.Snapshot
    seed: bytes
    override: str | None = None
    embed: Callable[[list[str]], list[list[float]]] | None = None
    vectors_for: Callable[[list[str]], dict[str, list]] | None = None
    reference: Any = None
    #: `(uid, origin locator) -> the record line that origin produces now`.
    #: Injected, like every other outside thing here: the re-parse needs
    #: the plugin and the corpus machinery, and `app/hold/` stays free of
    #: both so a peer that is only checking needs neither.
    reparse: Callable[[str, str], bytes] | None = None
    #: `origin locator -> (the origin unit it points into, that unit's size in
    #: bytes, or None where it cannot be had)`. A unit is what is FETCHED to
    #: answer for a record: a file of the origin. Given by whoever gives
    #: `reparse`; without it nothing can be bounded and every sampled record
    #: is compared, as before 2026-09-20.
    origin_unit: Callable[[str], tuple[str, int | None]] | None = None
    origin_bytes: int = ORIGIN_BYTES
    #: `image-equivalence`: the reference image's re-parse of a sample, as
    #: tools/reparse_lines.py wrote it under the Codex's own image —
    #: `{collection_id, snapshot_hash, image, lines: {uid: [origin, sha256]}}`.
    against: dict | None = None
    #: a received claim reproduced here (03 §3.6): every check runs on these
    #: shards alone — `slice/NNNNN` — in place of its sample
    only_shards: tuple[str, ...] | None = None
    #: `origin-seal` in live mode: a directory of the sealed files in hand
    live: Path | None = None
    #: `origin unit -> its size, or None where the origin will not say`, for
    #: a network origin whose `origin_unit` leaves the size out: weighing is
    #: a listing on the network, so only the units the bound reaches are
    #: weighed (app/acquire/file_origin.py)
    weigh_unit: Callable[[str], int | None] | None = None
    #: `records-vs-origin`'s comparisons for MANY records, in order:
    #: `(uid, locator, line)` items in, `(uid, outcome, error)` out, where
    #: outcome is `verdict`'s or "unreachable"/"errored". Given (by the CLI)
    #: where the origin is local, it runs them in the parse pool's processes
    #: (CLAUDE.md, multi-core: one wikidata check re-parsed 3.7 M records at
    #: 38/s on one core, ~27 h; München, 2026-11-01). None: `reparse`, one
    #: record at a time — and the outcome is the same either way.
    reparse_many: Callable[[Any], Any] | None = None
    #: where a check says what it is about to do, before it does it — the
    #: run's log (`run`'s `log`): a check killed for memory leaves no outcome,
    #: and its last line must name what it was holding (CLAUDE.md, "an OOM
    #: kill is not relaunched until its cause is known")
    log: Callable[[str], None] | None = None
    #: the origin base IS the copy this node keeps (its corpus directory):
    #: re-parsing it proves the parser and the copy agree, never that the
    #: origin still serves those bytes (louise._reparse_from's docstring).
    #: The nightly check ran so on every collection and called it a pass of
    #: records-vs-origin (München, 2026-11-14: NeuRIS "passed", 339 of 339,
    #: while its origin re-renders every law nightly)
    origin_is_copy: bool = False
    #: `calibration`: the context its gate is asked under — the run's kept
    #: answers where its exact statement and a tripwire allow
    #: (`run_check.check_answers`). None: every answer asked of the encoder.
    calibration_answers: Callable[[], Any] | None = None
    #: `roots`: a part's path in the SHARD -> the pieces root THIS PROCESS
    #: hashed its bytes to a moment ago — the seed's own check of every part
    #: it copied or found in place (app/hold/seed.py `_copy`). A part whose
    #: listed root is the one hashed is not read a second time (RULE 1;
    #: gutenberg-nemo's roots re-read 1,643 parts, 250 s, right after the
    #: seed had hashed every one of them, München 2026-12-18); any other is
    #: read as before.
    verified: Mapping[str, str] | None = None

    @property
    def shard_tree(self) -> Path:
        return self.root / self.name / "shard"

    def records_of(self, shard: snap.Shard) -> list[dict]:
        from app.pack import records as pack_records
        p = self.shard_tree / shard.path
        if not p.is_file():
            raise FileNotFoundError(str(p))
        # a generator, one record at a time: a shard decoded whole into a
        # list was the floor under every record check's memory
        return pack_records.iter_records(p)


def _shard_ids(codex, shards: Sequence[snap.Shard], space: str | None = None
               ) -> tuple[str, ...]:
    """09 §9.8's `shards`: `"<collection_id>/<slice>/<n>"` for a record
    check and `"<collection_id>/<space>/<slice>/<n>"` for a vector one."""
    mid = f"/{space}" if space else ""
    return tuple(sorted(f"{codex.collection_id}{mid}/{s.slice}/{s.n:05d}"
                        for s in shards))


# --------------------------------------------------------------------------
# the checks

# --------------------------------------------------------------------------
# PER PART, IN PROCESSES: every part's check is independent of every other's,
# and in one process the check of wikipedia-v8 took 46 min (2026-10-28) —
# the pieces root of 89 GB, every sampled record decoded and re-cut. The
# parts go to spawned processes, the outcomes come back in the parts' order
# (operator, 2026-10-30: "multi threading is a must"). Serial where the node
# allows one process (PARSE_PROCESSES; the tests pin it to 1).

def _map_parts(fn, tasks: list[tuple]):
    """`fn(*task)` for every task, in order, in the pass's processes — an
    ITERATOR, never a list (2026-12-18): a caller holds no more of the
    results than `parallel.each_part`'s window, 2n, while it works on them.
    Until today this was `list(...)`, which held every result at once in
    this process: records-vs-origin's second pass held the canonical line
    of every record it would compare before comparing the first —
    wikipedia-nemo's scheduled check, one process at 18.8 GiB, killed by
    the worker cgroup's memory limit after 2,649 s (München, 2026-12-18).
    The standard is the bounded producer–consumer pipeline (backpressure):
    the children compute ahead by the window and wait for the caller."""
    from app.engines import parallel
    return parallel.each_part(fn, tasks)


# --------------------------------------------------------------------------
# records-vs-origin's passes, A FRAME A PROCESS (2026-12-16): each task is one
# frame of a sampled part — `(path, k, its row of the index)` — so a part of
# 3,700 frames keeps every process busy where a part a process left seven
# idle, and no process holds more than one frame's lines at a time.

def _frame_tasks(ctx: "Ctx", shards) -> tuple[list[snap.Shard], list[tuple]]:
    """The parts held of `shards` and one task per frame of each, in order.
    A part not held is passed over, as `Ctx.records_of` would refuse it."""
    from app.pack import records as pack_records
    ran, tasks = [], []
    for s in shards:
        p = ctx.shard_tree / s.path
        if not p.is_file():
            continue
        ran.append(s)
        for k, entry in enumerate(pack_records.read_index(p).frames):
            tasks.append((str(p), k, tuple(entry[:4])))
    return ran, tasks


def _origins_part(path: str, k: int, entry: tuple) -> list[str | None]:
    """The `origin` of every record of one frame, in order, none decoded
    whole (`pack_records.line_origin`)."""
    from app.pack import records as pack_records
    return [pack_records.line_origin(line)[1]
            for line in pack_records.read_frame_entry(Path(path), k, entry)]


def _uids_part(path: str, k: int, entry: tuple, marks: bytes) -> list[tuple[int, str]]:
    """`(position, uid)` of the records of one frame `marks` marks."""
    from app.pack import records as pack_records
    lines = pack_records.read_frame_entry(Path(path), k, entry)
    return [(p, pack_records.line_origin(lines[p])[0]) for p, m in enumerate(marks) if m]


def _lines_part(path: str, k: int, entry: tuple, shape: int,
                marks: bytes | None) -> list[tuple[int, str, str, bytes]]:
    """`(position, uid, origin, its canonical line)` of the records of one
    frame `marks` marks — every record with an origin where it is None —
    each decoded whole here, and no other."""
    from app.pack import records as pack_records
    out = []
    for p, line in enumerate(pack_records.read_frame_entry(Path(path), k, entry)):
        if marks is not None and not marks[p]:
            continue
        r = json.loads(line)
        if not r.get("origin"):
            continue
        out.append((p, r["uid"], r["origin"], pack_records.canonical_line(r, record_line=shape)))
    return out


def _root_part(path: str, root: str) -> bool | None:
    """None where the part is not held; else whether its bytes have `root`."""
    p = Path(path)
    if not p.is_file():
        return None
    return shard_mod.pieces_root_of(p) == root


#: this process's parsed family maps, by their sha256: the member is read
#: and hashed on every call, only the parse is kept
_maps: dict[str, Any] = {}


def _family_map_at(tree: Path, codex):
    """`_family_map` for a SHARD tree and a Codex: `(map or None, failure or None)`."""
    from app.pack import slicing as sl
    named = sl.family_map_of(getattr(codex, "slicing", None))
    if named is None:
        return None, None
    p = Path(tree) / sl.map_member(named)
    if not p.is_file():
        return None, f"{sl.map_member(named)}:missing"
    raw = p.read_bytes()
    if "sha256:" + hashlib.sha256(raw).hexdigest() != named:
        return None, f"{sl.map_member(named)}:hash"
    if named not in _maps:
        from app.plugins.wikidata import families
        _maps[named] = families.load_map(raw)
    return _maps[named], None


def _records_part(tree: str, codex, path: str, name: str, records_root: str,
                  last_of_slice: bool) -> tuple[int | None, list[str]]:
    """One sampled part's records check: `(records seen, failures)`, or
    `(None, [])` where the part is not held."""
    from app.pack import records as pack_records, slicing as sl
    p = Path(tree) / path
    if not p.is_file():
        return None, []
    fmap, _broken = _family_map_at(Path(tree), codex)     # the parent reports a broken map
    rule = sl.parts_rule_of(getattr(codex, "slicing", None))
    slice_ = name.rsplit("/", 1)[0]
    gaps_said = int(getattr(codex, "record_line", 1) or 1) >= 3
    seen, failed = 0, []
    hashes: list[str] = []
    uids: list[str] = []
    for r in pack_records.iter_records(p):
        seen += 1
        hashes.append(r["content_hash"])
        uids.append(r["uid"])
        sections = [tuple(x) for x in r.get("sections") or []]
        if rec.content_hash(r.get("title") or "", sections) != r["content_hash"]:
            failed.append(r["uid"])
        elif not r.get("origin_hash"):
            # invariant 11: a record with no `origin_hash` is
            # permanently unverifiable against its source, which is the
            # worst artefact we could ship.
            failed.append(r["uid"])
        elif fmap is not None and _slice_unless_walked(fmap, r) not in (None, slice_):
            failed.append(f"{r['uid']}:slice")
        elif gaps_said and not _gaps_as_said(r):
            # 09 §9.5 line 3: what the origin did not give, in the format's
            # one shape and order — a record lacking the key, or saying a gap
            # the format cannot, is not a line-3 record
            failed.append(f"{r['uid']}:origin_gaps")
    if rec.records_root(hashes) != records_root:
        failed.append(f"{name}:records_root")
    if rule is not None and not _cut_by_content(rule, uids, last_of_slice):
        failed.append(f"{name}:cut")
    return seen, failed


def _gaps_as_said(record: dict) -> bool:
    from app.pack import records as pack_records
    if "origin_gaps" not in record:
        return False
    try:
        return pack_records.origin_gaps(record["origin_gaps"]) == record["origin_gaps"]
    except pack_records.ShardFormatError:
        return False


def _chunks_part(tree: str, codex, path: str, name: str, chunks: int,
                 chunks_root: str) -> tuple[int | None, list[str]]:
    """One sampled part's chunks check: `(records seen, failures)`, or
    `(None, [])` where the part is not held."""
    from ..format import layers as layers_mod
    from app.pack import records as pack_records
    p = Path(tree) / path
    if not p.is_file():
        return None, []
    failed: list[str] = []
    n = {"records": 0, "chunks": 0}

    def pairs():
        # ONE RECORD AT A TIME, hashed as cut (2026-11-17): every chunk's
        # text of the part was held for one root, ~6 KB a record here
        for r in pack_records.iter_records(p):
            n["records"] += 1
            row = {"uid": r["uid"], "native_id": r.get("native_id", 0)}
            sections = [tuple(x) for x in r.get("sections") or []]
            for c in layers_mod.chunks_for_document(codex, row, sections, title=r.get("title")):
                n["chunks"] += 1
                yield c["id"], c["text"]
    root = rec.chunks_root(pairs())
    if n["chunks"] != chunks:
        failed.append(f"{name}:chunks={n['chunks']} not {chunks}")
    if root != chunks_root:
        failed.append(f"{name}:chunks_root")
    return n["records"], failed


def check_roots(ctx: Ctx) -> Outcome:
    """"every shard's bytes have the `root` the snapshot lists" (03 §3.2).

    Exhaustive and deterministic: no sample, and `seed` is null in the
    attestation (09 §9.8). A shard this peer does not hold is not a
    failure — it is a shard this peer does not hold — so it is counted
    and the check stays honest about what it covered.
    """
    failed, held = [], []
    shards = _shards(ctx, "roots", every=True)
    known = ctx.verified or {}
    hashed = [s for s in shards if known.get(s.path) == s.root]
    read = [s for s in shards if known.get(s.path) != s.root]
    held.extend(hashed)                       # hashed to its root by this process just now
    for s, ok in zip(read, _map_parts(_root_part, [(str(ctx.shard_tree / s.path), s.root)
                                                   for s in read])):
        if ok is None:
            continue
        held.append(s)
        if not ok:
            failed.append(f"{s.slice}/{s.n:05d}")
    # THE RELATIONS PARTS TOO (09 §9.14: each listed with its `root`, §9.4;
    # 2026-11-11, when records builds began writing them): unchecked, a
    # corrupted edge part would pass every check while the graph it serves
    # is wrong
    rels = tuple(r for r in getattr(ctx.snapshot, "relations", ()) or ()
                 if known.get(shard_mod.relations_path(r.slice, r.n)) != r.root)
    for r, ok in zip(rels, _map_parts(_root_part, [(str(ctx.shard_tree / shard_mod.relations_path(r.slice, r.n)),
                                                    r.root) for r in rels])):
        if ok is not None and not ok:
            failed.append(f"relations/{r.slice}/{r.n:05d}")
    # THE SELECTION RULES an annotations Codex pins (09 §9.4, operator
    # 2026-11-23: "A"): carried in the SHARD and hashing to their pins, or
    # what the claims are about cannot be read from the copy
    if getattr(ctx.codex, "annotates", None) is not None:
        from . import annotations as ann_mod
        failed += ann_mod.select_failures(ctx.shard_tree, ctx.codex)
    if not held:
        return Outcome("roots", INCONCLUSIVE,
                       why="this peer holds none of the snapshot's shards")
    return Outcome("roots", FAIL if failed else PASS, {"failed": sorted(failed)},
                   None, _shard_ids(ctx.codex, held),
                   why=f"{len(held)} shard(s) held, {len(failed)} whose bytes "
                       f"are not the snapshot's root"
                       + (f"; {len(hashed)} hashed by this process's seed a moment ago, "
                          f"not read again" if hashed else ""))


def _family_map(ctx: Ctx):
    """The family map the Codex's slicing names, read from its SHARD member
    and checked against the sha256 (pack-format.md §2, amended
    2026-10-24): `(map or None, the failure or None)`. The map's reader is
    pure (app/plugins/wikidata/families.py: JSON and hashlib), so a peer that
    is only checking still needs no plugin machinery."""
    return _family_map_at(ctx.shard_tree, ctx.codex)


def _slice_unless_walked(fmap, record: dict) -> str | None:
    """The slice the map gives a record, or None when one of its classes is
    newer than the map (placed by the dump's own links, which a record
    alone does not carry: not checked here)."""
    from app.plugins.wikidata import families
    x = record.get("extra") or {}
    classes = list(families.item_values((x.get("claims") or {}).get("P31")))
    if any(q > fmap.max_item and q not in fmap.classes for q in classes):
        return None
    return families.slice_name(families.family_code(x, fmap), str(x.get("id") or ""), fmap.families)


def _cut_by_content(rule, uids: list[str], last_of_slice: bool) -> bool:
    """A part cut by content ends at its first record the rule ends a part
    with, and nowhere else; the slice's last part may end with the slice."""
    from app.pack import slicing as sl
    for i, uid in enumerate(uids, 1):
        if sl.ends_part(uid, i, rule):
            return i == len(uids)
    return last_of_slice


def check_records(ctx: Ctx) -> Outcome:
    """"every sampled record's `content_hash` recomputes from its own title
    and sections and it carries an `origin_hash`; each sampled shard's
    `records_root` recomputes from its records' `content_hash` values in
    order" (03 §3.2) — and, where the Codex slices by a family map
    (2026-10-24), the map member hashes to it and every sampled record whose
    classes the map knows sits in the slice the map gives it; where it cuts
    parts by content (02 §2.2, amended 2026-10-24), each sampled part ends
    at its first record the rule ends a part with — the last part of a
    slice at the slice's end."""
    from app.pack import slicing as sl
    shards = _shards(ctx, "records")
    seen, failed, ran = 0, [], []
    fmap, broken = _family_map(ctx)
    if broken:
        failed.append(broken)
    rule = sl.parts_rule_of(getattr(ctx.codex, "slicing", None))
    last_n: dict[str, int] = {}
    for s in ctx.snapshot.shards if rule is not None else ():
        last_n[s.slice] = max(last_n.get(s.slice, 0), s.n)
    tasks = [(str(ctx.shard_tree), ctx.codex, s.path, f"{s.slice}/{s.n:05d}", s.records_root,
              s.n == last_n.get(s.slice)) for s in shards]
    for s, (n_seen, part_failed) in zip(shards, _map_parts(_records_part, tasks)):
        if n_seen is None:
            continue
        ran.append(s)
        seen += n_seen
        failed.extend(part_failed)
    if not ran:
        return Outcome("records", INCONCLUSIVE,
                       why=_none_held(ctx))
    return Outcome("records", FAIL if failed else PASS,
                   {"records": seen, "failed": sorted(failed)},
                   ctx.seed, _shard_ids(ctx.codex, ran),
                   why=f"{seen} record(s) over {len(ran)} sampled shard(s), "
                       f"{len(failed)} failing")


def check_chunks(ctx: Ctx) -> Outcome:
    """"recomputing chunks from the records reproduces each sampled shard's
    `chunks_root` and its `chunks` count … deriving each document's layer
    from the Codex's rules, never reading it from the record" (03 §3.2).

    THIS IS THE CHECK `chunks_root` EXISTS FOR. A count alone cannot see
    a chunker that moved its boundaries without changing how many pieces
    it cut — the vectors would then be of different text under the same
    ids, which is exactly the drift nothing else notices.
    """
    shards = _shards(ctx, "chunks")
    seen, failed, ran = 0, [], []
    tasks = [(str(ctx.shard_tree), ctx.codex, s.path, f"{s.slice}/{s.n:05d}", s.chunks, s.chunks_root)
             for s in shards]
    for s, (n_seen, part_failed) in zip(shards, _map_parts(_chunks_part, tasks)):
        if n_seen is None:
            continue
        ran.append(s)
        seen += n_seen
        failed.extend(part_failed)
    if not ran:
        return Outcome("chunks", INCONCLUSIVE,
                       why=_none_held(ctx))
    return Outcome("chunks", FAIL if failed else PASS,
                   {"records": seen, "failed": sorted(failed)},
                   ctx.seed, _shard_ids(ctx.codex, ran),
                   why=f"{seen} record(s) re-cut over {len(ran)} sampled "
                       f"shard(s), {len(failed)} failing")


def check_license(ctx: Ctx) -> Outcome:
    """"the terms member `LICENSE-TERMS` hashes to the Codex's
    `license.terms_sha256` (09 §9.13); absent for a green collection\".
    A step-sister's two texts are each checked against their own pin
    (`_check_step_license`)."""
    if getattr(ctx.codex.license, "terms", None):
        return _check_step_license(ctx)
    want = getattr(ctx.codex.license, "terms_sha256", None)
    p = ctx.shard_tree / "LICENSE-TERMS"
    if not want:
        if p.is_file():
            return Outcome("license", FAIL, {},
                           why="the Codex records no terms hash and the SHARD "
                               "carries a LICENSE-TERMS: one of the two is "
                               "wrong, and a terms text nothing pins is a "
                               "terms text anyone may replace")
        return Outcome("license", PASS, {},
                       why="green: the Codex records no terms text")
    if not p.is_file():
        return Outcome("license", FAIL, {},
                       why=f"the Codex pins terms {want[:16]}… and the SHARD "
                           f"carries no LICENSE-TERMS")
    # 09 §9.2's id form, which is what the Codex stores and what
    # `collection.write_terms` compares against — `"sha256:" + hexdigest`.
    # This computed a BARE digest and compared it to the prefixed one, so
    # the check could never pass on any yellow or red collection. It
    # failed pubmed with the two halves of one identical hash side by side
    # in its own message: "hashes to 77d605f1c9080f8b… and the Codex pins
    # sha256:77d605f1c…". Invariant 9's check, unable to succeed.
    got = "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest()
    if got != want:
        return Outcome("license", FAIL, {},
                       why=f"LICENSE-TERMS hashes to {got[:23]}… and the "
                           f"Codex pins {want[:23]}…. Terms are byte-exact "
                           f"and never converted — a CRLF checkout would "
                           f"silently invalidate every recorded ack")
    return Outcome("license", PASS, {}, why="the terms are the Codex's")


def _check_step_license(ctx: Ctx) -> Outcome:
    """A step-sister's terms (09 §9.13, amended 2026-12-06): `LICENSE-TERMS`
    (her source's) and `LICENSE-TERMS-OWN` (her own, ODbL 1.0), each present
    exactly where her `license.terms` pins it and hashing to that pin. Her
    `terms_sha256`, the hash over both pins, is the Codex's own validation."""
    from . import shard as shard_mod
    bad: list[str] = []
    for path, want in shard_mod.terms_members(ctx.codex):
        p = ctx.shard_tree / path
        if not want:
            if p.is_file():
                bad.append(f"{path} is carried and her license.terms pins none")
            continue
        if not p.is_file():
            bad.append(f"her license.terms pins {path} at {want[:23]}… and the SHARD carries none")
            continue
        got = "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest()
        if got != want:
            bad.append(f"{path} hashes to {got[:23]}… and her license.terms pins {want[:23]}…")
    if bad:
        return Outcome("license", FAIL, {"members": bad},
                       why="; ".join(bad) + ". Terms are byte-exact and never converted")
    return Outcome("license", PASS, {}, why="both terms texts are the Codex's")


def check_signature(ctx: Ctx) -> Outcome:
    """"the snapshot's sidecar carries a valid signature by the key that
    claims it" (03 §3.2, 09 §9.4).

    The sidecar is the one signed object in the design that is NOT §9.2's
    envelope: it is a set of `{key, time, sig}` that two peers merge by
    union, each `sig` over the domain and the snapshot's 32 raw hash
    bytes. A body signed whole could not gain a signature without
    invalidating the ones already there.
    """
    import json
    p = ctx.shard_tree / shard_mod.snapshot_sig_path(ctx.snapshot.snapshot_id)
    if not p.is_file():
        return Outcome("signature", INCONCLUSIVE,
                       why=f"no sidecar at {p.name}: this copy carries the "
                           f"snapshot unsigned, which 09 §9.4 allows — such a "
                           f"snapshot is held and not adopted")
    try:
        doc = json.loads(p.read_bytes())
    except Exception as e:                              # noqa: BLE001
        return Outcome("signature", FAIL, {"keys": []},
                       why=f"the sidecar is not JSON: {e}")
    keys, bad = snap.sidecar_keys(doc, ctx.snapshot.hash)
    return Outcome("signature", FAIL if bad or not keys else PASS,
                   {"keys": sorted(keys)},
                   why="; ".join(bad) if bad else
                       f"{len(keys)} signature(s) over this snapshot's hash")


def check_anchor(ctx: Ctx) -> Outcome:
    """"a certifier's key against its anchor" (03 §3.7; 09 §9.11's
    `{state}`): judged from the document this peer last fetched
    (app/hold/anchor.py) — the check itself fetches nothing; `hold key
    anchor` and the worker's daily refresh do. `mismatch` fails;
    `anchored` and `stale` pass, stale being age and never a mismatch; no
    document yet is inconclusive."""
    from . import anchor as anchor_mod
    if ctx.codex.publication != "certified" or ctx.codex.certifier is None:
        return Outcome("anchor", INCONCLUSIVE, why="an open collection has no anchor to check (02 §2.8)")
    st = anchor_mod.status(ctx.root, ctx.name, ctx.codex)
    if st["state"] == anchor_mod.UNKNOWN:
        return Outcome("anchor", INCONCLUSIVE, why=f"{st['why']}; `hold key anchor` fetches it")
    return Outcome("anchor", FAIL if st["state"] == anchor_mod.MISMATCH else PASS,
                   {"state": st["state"]}, why=st["why"])


def check_origin_seal(ctx: Ctx) -> Outcome:
    """"the origin's own seal on the source file validates, and the record
    was parsed from that file" (03 §3.2, §3.7; 09 §9.15).

    ARCHIVAL (the default): every entry of the snapshot's seals member —
    the signature over the digest it commits to, the certificate path at
    the captured moment against the captured chain, revocation (hard-fail
    when the entry carries any) and the trusted list this peer holds by
    the hash the entry names, that list's own signature verified against
    the LOTL held beside it. Nothing is fetched; a peer that holds no seals
    member, or not the list, is inconclusive.

    LIVE (`ctx.live`, a directory of sealed files in hand): each file the
    member lists re-validated now against the current lists and fresh
    revocation responses (app/hold/seals_live.py).

    Either way, over the sampled shards, every record's `extra.seal` names
    an entry that is there."""
    from . import seals as seals_mod, tsl
    if ctx.codex.publication != "certified":
        return Outcome("origin-seal", INCONCLUSIVE, why="an open collection carries no seals (09 §9.15)")
    mode = "live" if ctx.live is not None else "archival"
    try:
        doc = seals_mod.read(ctx.shard_tree, ctx.snapshot.snapshot_id)
    except seals_mod.SealError as e:
        return Outcome("origin-seal", FAIL, {"mode": mode, "entries": 0, "failed": []},
                       why=f"the seals member does not read: {e}")
    if doc is None:
        return Outcome("origin-seal", INCONCLUSIVE,
                       why=f"no seals member held for snapshot {ctx.snapshot.snapshot_id}; `share fetch "
                           f"--kinds seals` brings it, and a peer holding neither the sealed file nor the "
                           f"entry reports inconclusive (03 §3.7)")
    entries = {e["file_hash"]: e for e in doc["entries"]}
    failed: list[str] = []
    why: list[str] = []
    if ctx.live is not None:
        from . import seals_live
        status, detail, said = seals_live.check(ctx.root, ctx.name, entries, ctx.live)
        failed.extend(detail["failed"])
        if said:
            why.append(said)
    else:
        detail = {"mode": "archival", "entries": len(entries), "failed": [], "trusted_list_signature": {}}
        status = PASS
        anchors_by_tl: dict[str, list[bytes] | None] = {}
        for fh, e in entries.items():
            tl, lotl = e["trusted_list"]["tl_sha256"], e["trusted_list"]["lotl_sha256"]
            if tl not in anchors_by_tl:
                data = seals_mod.held_trusted_list(ctx.root, ctx.name, tl)
                anchors_by_tl[tl] = None if data is None else seals_mod.anchors_from_trusted_list(data)
                lotl_data = seals_mod.held_trusted_list(ctx.root, ctx.name, lotl) if lotl != tl else None
                if data is not None and lotl_data is not None:
                    try:
                        said = tsl.verify_against_lotl(data, lotl_data)
                        detail["trusted_list_signature"][tl] = f"signed by {said['signer']}"
                    except tsl.XmlSigError as ex:
                        detail["trusted_list_signature"][tl] = f"FAILED: {ex}"
                        anchors_by_tl[tl] = []
                        why.append(f"the trusted list {tl[:23]}…: {ex}")
                elif data is not None:
                    detail["trusted_list_signature"][tl] = ("not re-verified: the LOTL is not held; the list is "
                                                            "pinned by its hash in the certifier-signed member")
            anchors = anchors_by_tl[tl]
            if anchors is None:
                return Outcome("origin-seal", INCONCLUSIVE, {"mode": "archival", "entries": len(entries),
                                                             "failed": []},
                               why=f"the trusted list {tl[:23]}… the entries name is not held under "
                                   f"{seals_mod.TRUSTED_LISTS}/ (the seals member carries it); archival mode validates against it and "
                                   f"nothing else (03 §3.7)")
            got = seals_mod.validate(e, anchors=anchors)
            if not got["ok"]:
                failed.append(fh)
                why.append(f"{fh[:12]}…: {got['why']}")
    # the records parsed from a sealed file name its entry (09 §9.5 extra.seal)
    shards = _shards(ctx, "origin-seal")
    ran: list[snap.Shard] = []
    unplaced = 0
    for s in shards:
        try:
            records = ctx.records_of(s)
        except FileNotFoundError:
            continue
        ran.append(s)
        for r in records:
            named = (r.get("extra") or {}).get("seal")
            if isinstance(named, str) and named not in entries:
                unplaced += 1
                if named not in failed:
                    failed.append(named)
    if unplaced:
        why.append(f"{unplaced} sampled record(s) name a seal entry the member does not carry")
    detail["failed"] = sorted(failed)
    if failed:
        status = FAIL
    elif mode == "archival" and not why:
        why.append(f"{len(entries)} seal(s) verified offline against the captured evidence and the trusted "
                   f"list held")
    return Outcome("origin-seal", status, detail, ctx.seed, _shard_ids(ctx.codex, ran), why="; ".join(why))


def check_calibration(ctx: Ctx) -> Outcome:
    """The gate of 03 §3.3, run for this collection's space."""
    from . import embedder as emb
    if ctx.embed is None:
        return Outcome("calibration", INCONCLUSIVE,
                       why="no compliant encoder reachable on this peer")
    if ctx.reference is None:
        return Outcome("calibration", INCONCLUSIVE,
                       why="this peer holds no calibration member (09 §9.12), "
                           "so there is nothing to compare against")
    from . import calibration as cal, shard as shard_mod
    # the set as the space's encoder is fed it: a pair space's travels in its
    # member (09 §9.12, amended 2026-10-08). One that cannot be read is a
    # checker that could not run — `run` makes it inconclusive, as ever.
    items = cal.items(ctx.codex, ctx.shard_tree / shard_mod.calibration_paths(
        ctx.codex.space.calibration.set)[0])
    kept = ctx.calibration_answers() if ctx.calibration_answers is not None else contextlib.nullcontext()
    try:
        with kept:
            run = emb.run_gate(ctx.codex, reference=ctx.reference, embed=ctx.embed,
                               seed=ctx.seed, items=items)
    except emb.GateDeferred as e:
        return Outcome("calibration", INCONCLUSIVE, why=str(e))
    return Outcome("calibration", PASS if run.ok else FAIL,
                   {"n": len(run.sampled), "passed": run.passed,
                    "median": f"{run.median:.6f}"},
                   ctx.seed, (), why=run.why())


def check_vectors_sample(ctx: Ctx) -> Outcome:
    """Step 4h's check, under the plan (03 §3.2)."""
    from . import vectors_check as vck
    if ctx.vectors_for is None:
        return Outcome("vectors-sample", INCONCLUSIVE,
                       why="no vector store on this peer")
    # each sampled part cut and sampled in the pool, while the parent embeds
    r = vck.check(ctx.codex, ctx.snapshot, seed=ctx.seed, shard_tree=ctx.shard_tree,
                  vectors_for=ctx.vectors_for, embed=ctx.embed,
                  fraction=ctx.override)
    checked = sum(s.checked for s in r.shards)
    passed = sum(s.passed for s in r.shards)
    medians = [s.median for s in r.shards if s.checked]
    detail = {"chunks": checked, "passed": passed,
              "median": f"{sorted(medians)[len(medians) // 2]:.6f}" if medians
                        else None,
              "failed": list(r.failing), "producers": []}
    space = shard_mod._segment(ctx.codex.space_id)
    return Outcome("vectors-sample", r.verdict, detail, ctx.seed,
                   tuple(sorted(f"{ctx.codex.collection_id}/{space}/{s.shard}"
                                for s in r.shards)),
                   why=r.why)


def verdict(line: bytes, got: bytes) -> str:
    """A re-parsed line against the record's: "same", "moved", "changed" or
    "failed" (03 §3.2) — the same rules wherever the re-parse ran."""
    if got == line:
        return "same"
    if _moved_only(line, got):
        # MOVED, not failed (03 §3.2, amended 2026-10-07): the origin unit
        # changed since the build and the record re-parsed from it is
        # otherwise identical. The mirror rewrote half of a sample of
        # gutenberg's book folders on 2026-10-05 without changing one parsed
        # record, and every one of them failed.
        return "moved"
    if _origin_changed(line, got):
        # CHANGED AT THE ORIGIN, not failed (03 §3.2, amended 2026-10-11): the
        # origin unit is no longer the bytes the record was parsed from, so the
        # record cannot be reproduced from it — and it is no evidence against
        # the record either. Gutenberg revises texts and catalogue entries
        # upstream; 17 of 4,055 sampled records were such on 2026-10-11, and
        # the check failed for every image, the Codex's own included.
        return "changed"
    # The FIRST differing record, named — §9.8's detail asks for exactly that,
    # because a list of every difference between two parsers is a diff and
    # not a finding. Only a record whose origin unit is the very bytes it was
    # parsed from can fail.
    return "failed"


class OriginAway(FileNotFoundError):
    """A record's origin unit cannot be re-fetched, and the origin said why
    (it does not answer, it no longer serves the run, the copy that places
    the unit is not there): UNREACHABLE, a deferral, its reason said in the
    outcome. A plain FileNotFoundError is a unit not there, as before."""


def _compared_here(reparse, items):
    """`Ctx.reparse_many` in this process, one record at a time."""
    for uid, locator, line in items:
        try:
            got = reparse(uid, locator)
        except OriginAway as e:
            # the origin's own reason travels, and is said where none was
            # reached (app/acquire/block_origin.py)
            yield uid, "unreachable", (str(e) or None)
            continue
        except FileNotFoundError:
            yield uid, "unreachable", None
            continue
        except Exception as e:                          # noqa: BLE001
            yield uid, "errored", f"{uid}: {type(e).__name__}: {e}"[:200]
            continue
        yield uid, verdict(line, got), None


def check_records_vs_origin(ctx: Ctx) -> Outcome:
    """"a seeded sample of shards, RE-FETCHED FROM THE ORIGIN by the
    locator each record carries and re-parsed with the Codex's toolchain,
    reproduces every record line of the shard byte for byte — the
    decompressed lines in order, not merely the same `records_root`"
    (03 §3.2).

    BYTE FOR BYTE, and the emphasis is the specification's. Comparing
    `records_root` would not do it: that root is over the records'
    `content_hash` values, and `content_hash` is over title and sections
    alone (09 §9.5), so every field outside it — `creators`, `date`,
    `subjects`, `keys`, `extra`, `origin` — could differ from what the
    origin says while the root still matched. The line is the unit.

    IT NEEDS AN ORIGIN, and the absence of one is INCONCLUSIVE and never a
    pass: 03 §3.2's `needs` column says "the origin, the platform image",
    and a check that passed for want of an origin would certify the copy
    against itself.

    A record with no `origin` locator is likewise inconclusive rather than
    failing. That was every record this platform wrote before 2026-09-10
    (`docs/notes/records-origin-gap.md`), and such a record is not a bad
    record — it is one nobody can put a question to.
    """
    shards = _shards(ctx, "records-vs-origin")
    seen, missing = 0, 0
    # TWO PASSES, NOTHING KEPT BETWEEN THEM BUT THE ORIGIN UNITS (2026-10-08)
    # AND EACH RECORD'S UNIT AS A NUMBER (2026-12-16, below): the first counts
    # what the sampled records point into, the bound picks the units exactly
    # as before, the second compares each chosen record and lets it go. The
    # one-pass form held every sampled line until the bound had run —
    # pubmed's 2 million, 13 GB, to compare a few thousand.
    size_of: dict[str, int | None] = {}
    per_unit: dict[str, int] = {}
    # WHAT A VERIFIER READS (03 §3.2, amended 2026-11-17): beside a unit's own
    # bytes, the pieces it shares with other units — read once a check — and
    # the group (layer, wiki) the report breaks the reach down by
    shared_of: dict[str, tuple] = {}
    group_of: dict[str, tuple[str, str]] = {}
    per_group: dict[tuple[str, str], int] = {}
    sampled_records = 0
    # ON EVERY CORE (München's py-spy, 2026-12-16: `hold check wikidata` at
    # 100 % of one core for 50+ min, every sampled record decoded whole by
    # `json.loads` for its locator, in each of three passes). The sampled
    # parts' FRAMES go to spawned processes (`_map_parts`), each reading its
    # records' locators alone (`pack_records.line_origin`); this process
    # weighs the units — `ctx.origin_unit` keeps its listings and lookups
    # here — and keeps the UNIT OF EACH RECORD, four bytes a record (pubmed's
    # 2 M: 8 MB), so the later passes take records by position and never
    # weigh or decode one they do not compare. The outcome is the one-process
    # pass's: the same records, the same units, the same order.
    ran, tasks = _frame_tasks(ctx, shards)
    unit_id: dict[str, int] = {}
    of_task: list = []
    for origins in _map_parts(_origins_part, tasks):
        ids = array("i") if ctx.origin_unit is not None else None
        for origin in origins:
            seen += 1
            if not origin:
                missing += 1
                if ids is not None:
                    ids.append(-1)
                continue
            sampled_records += 1
            if ids is not None:
                got = ctx.origin_unit(origin)
                unit, size = got[0], got[1]
                size_of.setdefault(unit, size)
                per_unit[unit] = per_unit.get(unit, 0) + 1
                shared = getattr(got, "shared", ())
                if shared and unit not in shared_of:
                    shared_of[unit] = shared
                group = getattr(got, "group", None)
                if group is not None:
                    group_of.setdefault(unit, group)
                    per_group[group] = per_group.get(group, 0) + 1
                u = unit_id.get(unit)
                if u is None:
                    u = unit_id[unit] = len(unit_id)
                ids.append(u)
        of_task.append(ids)
    if not ran:
        return Outcome("records-vs-origin", INCONCLUSIVE,
                       why=_none_held(ctx))
    if missing:
        return Outcome(
            "records-vs-origin", INCONCLUSIVE,
            {"records": seen, "failed": [], "origin": "unlocatable"},
            ctx.seed, _shard_ids(ctx.codex, ran),
            why=f"{missing} of {seen} sampled record(s) carry no `origin` "
                f"locator, which 09 §9.5 requires of every record. There is "
                f"nothing to put a question to; records built before "
                f"2026-09-10 are all of them "
                f"(docs/notes/records-origin-gap.md)")
    if ctx.reparse is None:
        return Outcome("records-vs-origin", INCONCLUSIVE,
                       {"records": seen, "failed": [], "origin": "not given"},
                       ctx.seed, _shard_ids(ctx.codex, ran),
                       why="no origin to re-fetch from — `--origin DIR` names "
                           "one. 03 §3.2 needs "
                           "\"the origin, the platform image\", and a check "
                           "that passed without one would certify the copy "
                           "against itself")

    passed: set[str] = set()
    keep, bound = _origin_units_taken(ctx, size_of, shared_of, passed)
    in_part, drawn = _compared_in_part(ctx, tasks, of_task, unit_id, keep, size_of,
                                       per_unit, bound, shared_of)
    compared_in: dict[tuple[str, str], int] = {}
    # THE CODEX'S SHAPE, on both sides. `canonical_line` defaults
    # to `record_line` 1, which drops the `figures` key — so on a
    # plates collection this re-canonicalised a shape-2 record as
    # shape 1 and compared it against a shape-2 re-parse. Every
    # record differed, and the difference was this line (caught on
    # a six-book trial over real illustrated epubs).
    shape = int(getattr(ctx.codex, "record_line", 1) or 1)
    units: dict[int, str] = {}
    owners: list = []
    if keep is None:
        jobs = [(*t, shape, None) for t in tasks]
        to_compare = sampled_records
    else:
        units = {unit_id[u]: u for u in keep}        # a taken unit's id -> the unit
        heavy = {unit_id[u] for u in in_part}
        jobs, to_compare = [], 0
        for i, (t, ids) in enumerate(zip(tasks, of_task)):
            marks = bytes(1 if u in units and (u not in heavy or (i, p) in drawn) else 0
                          for p, u in enumerate(ids))
            if any(marks):
                jobs.append((*t, shape, marks))
                owners.append(ids)
                to_compare += sum(marks)
    # WHAT THE BOUND TOOK, SAID BEFORE THE FIRST COMPARISON (2026-12-18):
    # the outcome says it too, but a check killed on the way says nothing
    # else. A unit whose size nobody could give is taken as 0 bytes
    # (`_origin_units_taken`), so a run of them is a bound that bounds
    # nothing — counted here, by name.
    if ctx.log is not None:
        if keep is None:
            ctx.log(f"records-vs-origin: {to_compare:,} sampled record(s) to compare, every one "
                    f"(no origin unit is given, so nothing bounds the run)")
        else:
            blind = sum(1 for u in keep if size_of.get(u) is None) if ctx.weigh_unit is None else 0
            ctx.log(f"records-vs-origin: {to_compare:,} of {sampled_records:,} sampled record(s) to "
                    f"compare, from {len(keep):,} of {len(size_of):,} origin unit(s), "
                    f"{_mib(int(bound.get('origin_bytes') or 0))} of the bound's "
                    f"{_mib(int(bound.get('origin_bytes_bound') or ctx.origin_bytes))}"
                    + (f"; {blind:,} unit(s) taken with no size known, each counted as 0 bytes"
                       if blind else ""))

    def chosen():
        """The sampled records of the taken units, as (uid, origin, line),
        their frames read again in the processes and only the taken records
        decoded there — STREAMED: a frame's lines are compared and let go
        while the next frames are read, never all held at once."""
        if keep is None:
            for got in _map_parts(_lines_part, jobs):
                for _pos, uid, origin, line in got:
                    yield uid, origin, line
            return
        for ids, got in zip(owners, _map_parts(_lines_part, jobs)):
            for pos, uid, origin, line in got:
                unit = units[ids[pos]]
                if unit in group_of:
                    compared_in[group_of[unit]] = compared_in.get(group_of[unit], 0) + 1
                yield uid, origin, line

    # "DIFFERS FROM ITS ORIGIN" AND "COULD NOT BE RE-PARSED" ARE NOT THE
    # SAME FINDING, and conflating them produces the most damaging kind of
    # wrong answer this check can give. A record that differs is a fidelity
    # failure and names the record; a re-parse that could not run proves
    # nothing at all, and 03 §3.1 has a word for that — inconclusive.
    #
    # Live 2026-09-12: a check run with the origin mounted READ-ONLY
    # reported "2,028,614 record(s) re-parsed from the origin, 1,640,709
    # differing". Not one of them differed. The pubmed plugin writes a
    # parse cache beside the origin, the mount refused it with errno 30,
    # and every OSError went onto the `failed` list. An operator reading
    # that had every reason to believe 1.6M records had drifted from
    # PubMed, and the collection's own records were perfect.
    failed, moved, changed, errored, unreachable, compared = [], [], [], [], 0, 0
    # WHY, where the origin said: the first reason an unreachable or a changed
    # record came with (an origin away, a run no longer served, a block whose
    # bytes are not the copy's — app/acquire/block_origin.py), said in the
    # outcome; a verdict's own "changed" carries none
    why_unreachable = why_changed = None
    for uid, outcome, error in (ctx.reparse_many(chosen()) if ctx.reparse_many is not None
                                else _compared_here(ctx.reparse, chosen())):
        compared += 1
        if outcome == "unreachable":
            unreachable += 1
            why_unreachable = why_unreachable or error
        elif outcome == "errored":
            errored.append(error)
        elif outcome == "moved":
            moved.append(uid)
        elif outcome == "changed":
            changed.append(uid)
            why_changed = why_changed or error
        elif outcome == "failed":
            failed.append(uid)
    if errored and not failed:
        return Outcome(
            "records-vs-origin", INCONCLUSIVE,
            {"records": seen, "failed": [], "errored": len(errored),
             "origin": "unreadable"},
            ctx.seed, _shard_ids(ctx.codex, ran),
            why=f"{len(errored)} of {compared} sampled record(s) could not "
                f"be re-parsed from the origin, and none of the rest differed "
                f"— so nothing was proved either way. First: {errored[0]}")
    if unreachable == compared:
        return Outcome("records-vs-origin", INCONCLUSIVE,
                       {"records": seen, "failed": [],
                        "origin": "unreachable"},
                       ctx.seed, _shard_ids(ctx.codex, ran),
                       why=f"none of the {compared} sampled record(s) could "
                           f"be re-fetched from the origin given"
                           + (f": {why_unreachable}" if why_unreachable else ""))
    reach = _reach(ctx, per_group, compared_in, group_of, shared_of, keep, passed, in_part)
    reproduced = compared - unreachable - len(errored) - len(changed)
    if not failed and changed and (reproduced <= 0
                                   or len(changed) > CHANGED_AT_ORIGIN_SHARE * (reproduced + len(changed))):
        # TOO MUCH CHANGED TO SAY. A record whose `origin_hash` no longer
        # matches its origin is either one the origin revised or one written
        # with a hash that never matched — the check cannot tell which. A few
        # in a sample is what a live origin looks like; a large share proves
        # nothing about the copy, so the check passes nothing.
        return Outcome(
            "records-vs-origin", INCONCLUSIVE,
            {"records": seen, "compared": compared, "failed": [],
             "changed": sorted(changed)[:64], "moved": sorted(moved)[:64],
             "errored": len(errored), "origin": "changed", **bound},
            ctx.seed, _shard_ids(ctx.codex, ran),
            why=f"{len(changed)} of {compared} sampled record(s) changed at the origin "
                f"since the build (more than {CHANGED_AT_ORIGIN_SHARE:.0%} of those "
                f"re-parsed), so the sample proves nothing either way"
                + (f" — first: {why_changed}" if why_changed else "") + reach)
    said = ""
    if bound:
        said = (f" — read {bound['origin_units']} of the {bound['origin_units_sampled']} "
                f"origin unit(s) the sampled shards reach into, {_mib(bound['origin_bytes'])} "
                f"of the {_mib(bound['origin_bytes_bound'])} one check may read of "
                f"the origin, a piece several units share counted once ({compared} of "
                f"{sampled_records} sampled records)")
        for u in bound.get("origin_units_in_part", ()):
            said += (f"; {u['unit']} ({_mib(u['weight'])}) heavier than the bound, compared "
                     f"in part: {u['compared']} of its {u['sampled']} sampled records, drawn by "
                     f"the seed (03 §3.2, amended 2026-11-01)")
    if ctx.origin_is_copy and not failed:
        # THE KEPT COPY IS NOT THE ORIGIN. What reproduced is the copy and the
        # parser agreeing; whether the origin still serves these bytes was not
        # asked, so this is no pass of records-vs-origin (03 §3.2: "re-fetched
        # from the origin"), and no attestation counts it as one. A failure on
        # the copy stays a failure: the copy does not give its own records
        return Outcome(
            "records-vs-origin", INCONCLUSIVE,
            {"records": seen, "compared": compared, "failed": [],
             "moved": sorted(moved)[:64], "changed": sorted(changed)[:64],
             "errored": len(errored), "origin": "kept copy",
             "copy_reproduced": compared - unreachable - len(errored), **bound},
            ctx.seed, _shard_ids(ctx.codex, ran),
            why=f"re-parsed from the copy this node keeps, not re-fetched from the origin: "
                f"{compared - unreachable - len(errored)} record(s) reproduced from it (the "
                f"parser and the copy agree); whether the origin still serves these bytes was "
                f"not asked (03 §3.2)" + reach)
    return Outcome("records-vs-origin", FAIL if failed else PASS,
                   {"records": seen, "compared": compared,
                    "failed": sorted(failed)[:64], "moved": sorted(moved)[:64],
                    "changed": sorted(changed)[:64],
                    "errored": len(errored), "origin": "reachable", **bound},
                   ctx.seed, _shard_ids(ctx.codex, ran),
                   why=f"{compared - unreachable - len(errored)} record(s) "
                       f"re-parsed from the origin, {len(failed)} differing"
                       + (f", {len(moved)} moved (their origin unit changed since the build, "
                          f"the record re-parsed from it identical but for origin_hash)"
                          if moved else "")
                       + (f", {len(changed)} changed at the origin (their origin unit "
                          f"revised since the build: not reproducible, no evidence against "
                          f"them" + (f"; first: {why_changed}" if why_changed else "") + ")"
                          if changed else "")
                       + (f", {unreachable} not there" + (f" ({why_unreachable})" if why_unreachable else "")
                          if unreachable else "")
                       # named, never folded into the count above: a record
                       # that could not be read is not a record that agreed
                       + (f", {len(errored)} unreadable ({errored[0]})"
                          if errored else "")
                       + said + reach)


def check_image_equivalence(ctx: Ctx) -> Outcome:
    """03 §3.4, amended 2026-10-07 (operator: "the source compliancy is
    after the parsing of the useless information, that only matters").
    THIS image re-parses the same origin bytes into the same record lines as
    the Codex's reference image did, record by record — a proof about the
    IMAGE that holds whatever the origin has become since the build. Where
    the origin moved in content (gutenberg: texts corrected and catalogue
    entries changed by Project Gutenberg after the build), `records-vs-origin`
    rightly fails under every image, the reference included, and so could
    never show a new one equivalent.

    It is not `records-vs-origin`: it says nothing about whether the records
    still match their origin, so no trust level counts it
    (`coverage.DETERMINISTIC` does not name it). Never planned; run on demand
    with `--against`, beside `chunks`."""
    ref = ctx.against
    if ref is None or ctx.reparse is None:
        return Outcome("image-equivalence", INCONCLUSIVE,
                       why="needs `--origin DIR` and `--against FILE`: the reference image's "
                           "re-parse of a sample (tools/reparse_lines.py run under the Codex's image)")
    if ref.get("collection_id") != ctx.codex.collection_id or ref.get("snapshot_hash") != ctx.snapshot.hash:
        twin_why = _record_twin(ctx, ref)
        if twin_why:
            return Outcome("image-equivalence", INCONCLUSIVE,
                           why=f"the reference lines are about another collection or snapshot ({twin_why})")
    reference = ctx.codex.toolchain.platform_image
    if ref.get("image") != reference:
        return Outcome("image-equivalence", INCONCLUSIVE,
                       why=f"the reference lines were made by {str(ref.get('image'))[:19]}…, not by "
                           f"{reference[:19]}…, the image the Codex names")
    lines = ref.get("lines") or {}
    compared, failed, errored = 0, [], []
    for uid in sorted(lines):
        origin, digest = lines[uid]
        try:
            got = ctx.reparse(uid, origin)
        except FileNotFoundError:
            errored.append(f"{uid}: not there")
            continue
        except Exception as e:                          # noqa: BLE001
            errored.append(f"{uid}: {type(e).__name__}: {e}"[:200])
            continue
        compared += 1
        if hashlib.sha256(got).hexdigest() != digest:
            failed.append(uid)
    detail = {"against": "reference-image", "reference_image": reference, "records": len(lines),
              "compared": compared, "failed": sorted(failed)[:64], "errored": len(errored),
              "reference_errored": len(ref.get("errors") or {})}
    shards = tuple(ref.get("shards") or ())
    if failed:
        return Outcome("image-equivalence", FAIL, detail, ctx.seed, shards,
                       why=f"{len(failed)} of {compared} record(s) re-parsed otherwise than the reference "
                           f"image re-parsed them from the same origin bytes; first: {sorted(failed)[0]}")
    if errored or not compared:
        return Outcome("image-equivalence", INCONCLUSIVE, detail, ctx.seed, shards,
                       why=(f"{len(errored)} record(s) could not be re-parsed here — nothing proved either "
                            f"way. First: {errored[0]}" if errored else "the reference holds no lines"))
    return Outcome("image-equivalence", PASS, detail, ctx.seed, shards,
                   why=f"{compared} record(s) re-parsed byte for byte as the reference image "
                       f"{reference[:19]}… re-parsed them from the same origin bytes")


def _record_twin(ctx: Ctx, ref: dict) -> str | None:
    """None when `ref` was made for a RECORD TWIN of this collection — a
    collection held here whose record-deciding fields (seed.record_differences:
    02 §2.7's list, record_line, facets, the layers' chunkers and rules, and
    the reference image) agree with this Codex, at a snapshot whose parts are
    this snapshot's, part for part. Its records are these records and the
    re-parse is of the same origin bytes, so its reference lines are this
    collection's (RULE 1, 2026-10-09: the reference image cannot read a newer
    Codex — gutenberg6, version 6 — but reads its twin's). Otherwise why not."""
    from . import collection as col, seed
    try:
        twin_name, twin = col.resolve(ctx.root, str(ref.get("collection_id") or ""))
    except Exception as e:                                  # noqa: BLE001
        return f"no collection here is {str(ref.get('collection_id'))[:19]}…: {e}"[:200]
    diffs = seed.record_differences(twin, ctx.codex)
    if diffs:
        return f"{twin_name} is not a record twin: {', '.join(diffs)}"
    try:
        twin_snap = next(s for s in _snapshots_of(ctx.root, twin_name)
                         if s.hash == ref.get("snapshot_hash"))
    except StopIteration:
        return f"{twin_name} holds no snapshot {str(ref.get('snapshot_hash'))[:19]}…"
    parts = lambda s: sorted((x.slice, x.n, x.root, x.records_root) for x in s.shards)  # noqa: E731
    if parts(twin_snap) != parts(ctx.snapshot):
        return f"{twin_name}'s snapshot {twin_snap.snapshot_id} holds other parts than this one"
    return None


def _snapshots_of(root: Path, name: str):
    d = Path(root) / name / "shard" / "snapshots"
    for p in sorted(d.glob("*.json")) if d.is_dir() else []:
        if not p.name.endswith(".sig.json"):
            yield snap.load(p)


#: the most records of a sample that may have changed at the origin for the
#: check still to say anything (03 §3.2, amended 2026-10-11). Gutenberg's
#: live share was 0.4% (17 of 4,055).
CHANGED_AT_ORIGIN_SHARE = 0.10


def _origin_changed(line: bytes, got: bytes) -> bool:
    """The record and its re-parse name different `origin_hash` values: the
    origin unit is no longer the bytes the record was parsed from."""
    try:
        a, b = json.loads(line), json.loads(got)
    except ValueError:
        return False
    return (isinstance(a, dict) and isinstance(b, dict)
            and bool(a.get("origin_hash")) and bool(b.get("origin_hash"))
            and a["origin_hash"] != b["origin_hash"])


def _moved_only(line: bytes, got: bytes) -> bool:
    """Every field of the two record lines equal but `origin_hash`: the
    origin unit was rewritten and parses to the same record (03 §3.2)."""
    try:
        a, b = json.loads(line), json.loads(got)
    except ValueError:
        return False
    if not isinstance(a, dict) or not isinstance(b, dict) or a.get("origin_hash") == b.get("origin_hash"):
        return False
    a.pop("origin_hash", None)
    b.pop("origin_hash", None)
    return a == b


def _weight(unit: str, size_of: dict, shared_of: dict) -> int:
    """What reading `unit` alone weighs: its own bytes and every piece it
    shares (09 §9.8's `origin_units_in_part` weight)."""
    return (size_of.get(unit) or 0) + sum(s or 0 for _, s in shared_of.get(unit, ()))


def _compared_in_part(ctx: Ctx, tasks: list[tuple], of_task: list, unit_id: dict,
                      keep, size_of: dict, per_unit: dict, bound: dict,
                      shared_of: dict | None = None) -> tuple[dict[str, set[str]], set]:
    """A UNIT HEAVIER THAN THE BOUND IS COMPARED IN PART (03 §3.2, amended
    2026-11-01, operator, RULE 1): of its `n` sampled records, the
    ⌈n × bound / weight⌉ — at least one — that `sample(seed, …)` ranks first
    over their uids. Only the first unit taken can be one (the rest are
    taken within the bound). wikidata's every record points into its one
    dump file, so its check re-parsed all 3.7 M sampled records, ~27 h at
    38/s; the share is ~6,800. The seed still decides which records, and
    the report names, for each such unit, its weight, `n` and the share.
    A unit's weight counts the pieces it shares with others too (amended
    2026-11-17): enwiki's page_props alone, 458 MB, is over the bound, so a
    stream of enwiki taken first is compared in part rather than not at all.

    The uids are read in the processes, a frame each, and only those of the
    unit's records (`of_task`: each frame's record units, by `unit_id`); the
    draw keeps each drawn uid with its place (`cx.sample_by`, the same draw).
    Returns ({unit: the uids compared}, {(task, position) of each});
    `bound` gets the record."""
    if keep is None:
        return {}, set()
    shared_of = shared_of or {}
    heavy = [u for u in sorted(keep) if _weight(u, size_of, shared_of) > ctx.origin_bytes]
    if not heavy:
        return {}, set()
    weight = {u: _weight(u, size_of, shared_of) for u in heavy}
    shares = {u: min(per_unit[u], max(1, math.ceil(per_unit[u] * ctx.origin_bytes / weight[u])))
              for u in heavy}

    def records_of(unit):
        """`(uid, task, position)` of the unit's every sampled record."""
        uid = unit_id[unit]
        jobs, where = [], []
        for i, (t, ids) in enumerate(zip(tasks, of_task)):
            marks = bytes(1 if x == uid else 0 for x in ids)
            if any(marks):
                jobs.append((*t, marks))
                where.append(i)
        for i, got in zip(where, _map_parts(_uids_part, jobs)):
            for p, u in got:
                yield u, i, p
    out, drawn = {}, set()
    for u in heavy:
        picked = cx.sample_by(ctx.seed, shares[u], records_of(u), lambda x: x[0])
        out[u] = {x[0] for x in picked}
        drawn.update((x[1], x[2]) for x in picked)
    bound["origin_units_in_part"] = [
        {"unit": u, "weight": weight[u], "sampled": per_unit[u], "compared": shares[u]}
        for u in heavy]
    return out, drawn


def _weighed(weigh, units, size_of: dict, threads: int):
    """`(unit, size, asked)` for the units in their seeded order: `size`
    the unit's known size, or — where none is known and `weigh` is given —
    what `weigh` answers (`asked`). With `threads` > 1 the next `threads`
    units are weighed at once, in threads that carry the caller's context
    (its transfer bindings; each its own deadline), and still yielded in
    the seeded order, so every decision of the bound is the one taken one
    unit at a time. Closed early (the bound is reached), the units not
    started are cancelled and those started finish (each within its own
    bound, unit_origin.UNIT_DEADLINE_S): at most `threads` units are
    fetched that the check does not take.

    THE STANDARD ALTERNATIVE: `concurrent.futures`' map is the order-keeping
    pool, but it submits every unit before the first answer; a bound that
    stops after 1,820 of 9,206 would fetch them all. A window of futures is
    the bounded form (block_origin.many_with keeps one too)."""
    if weigh is None or threads <= 1:
        for u in units:
            size = size_of[u]
            if size is None and weigh is not None:
                yield u, weigh(u), True
            else:
                yield u, size, False
        return
    import contextvars
    from collections import deque
    from concurrent.futures import ThreadPoolExecutor
    window: deque = deque()
    ex = ThreadPoolExecutor(max_workers=threads, thread_name_prefix="origin-weigh")

    def settled(item):
        u, got = item
        if isinstance(got, tuple):
            return (u, *got)
        return u, got.result(), True
    try:
        for u in units:
            size = size_of[u]
            if size is None:
                window.append((u, ex.submit(contextvars.copy_context().run, weigh, u)))
            else:
                window.append((u, (size, False)))
            while sum(1 for _u, got in window if not isinstance(got, tuple)) > threads or (
                    window and (isinstance(window[0][1], tuple) or window[0][1].done())):
                yield settled(window.popleft())
        while window:
            yield settled(window.popleft())
    finally:
        ex.shutdown(wait=True, cancel_futures=True)


def _origin_units_taken(ctx: Ctx, size_of: dict, shared_of: dict | None = None,
                        passed: set | None = None) -> tuple[set | None, dict]:
    """The origin units this run reads — `size_of` is unit -> its own bytes
    for every unit the sampled records point into — and the bound's record.
    None when nothing bounds the run (no `origin_unit`): every sampled record
    is compared. The units are ranked by the ONE sampling rule (09 §9.1)
    under the shards' seed and taken in that order, the first whatever it
    weighs (`_compared_in_part` then compares a share of a unit heavier than
    the bound), each other while the sum of what is read stays within
    `ctx.origin_bytes`.

    A PIECE SEVERAL UNITS SHARE IS READ ONCE (03 §3.2, amended 2026-11-17):
    `shared_of` is unit -> its `(piece, bytes)` read beside its own bytes —
    wikipedia's page_props and multistream index, read whole by every
    record of a wiki's run — counted when the first unit needing it is
    taken and never again. A unit whose OWN bytes do not fit ends the take,
    as before; one that does not fit only for a shared piece not yet read is
    PASSED OVER (`passed`), so the units whose pieces are already read are
    still taken: the first frwiki unit after a dewiki one no longer ends a
    check that has paid for dewiki's index. The seed still decides every
    unit; a unit with no shared piece is taken exactly as before."""
    if ctx.origin_unit is None or not size_of:
        return None, {}
    shared_of = shared_of or {}
    taken: list[str] = []
    paid: set[str] = set()
    used = unweighed = in_a_row = away_in_a_row = 0
    # the units whose re-fetch the origin did not finish within its bound, and
    # why (unit_origin.UnitOrigin.unreachable): counted apart from the units
    # the origin did not list, and the first reason said in the outcome
    # (review of be1d2cad, B3)
    weigher = getattr(ctx.weigh_unit, "__self__", None)
    away = getattr(weigher, "unreachable", None)
    away_of = getattr(weigher, "away_of", None)
    away_at = len(away) if isinstance(away, list) else 0
    # units weighed AT ONCE only where the origin says which unit was away
    # (`away_of`): the units' answers come in any order, the decisions below
    # are taken in the seeded order
    threads = int(getattr(weigher, "weigh_threads", 1) or 1) if isinstance(away_of, dict) else 1
    away_seen: list[str] = []

    def away_reason(unit: str) -> str | None:
        nonlocal away_at
        if isinstance(away_of, dict):
            return away_of.get(unit)
        if isinstance(away, list) and len(away) > away_at:
            away_at = len(away)
            return away[-1]
        return None

    order = cx.sample(ctx.seed, len(size_of), iter(sorted(size_of)))
    with contextlib.closing(_weighed(ctx.weigh_unit, order, size_of, threads)) as weighed:
        for unit, size, asked in weighed:
            if asked:
                if size is None:
                    # the origin did not list it, or did not finish it within
                    # its bound: not taken. A run of them is an origin that is
                    # away, and asking on is a request per unit for nothing —
                    # the check stops asking
                    unweighed += 1
                    in_a_row += 1
                    why = away_reason(unit)
                    if why is not None:
                        away_seen.append(why)
                        away_in_a_row += 1
                    else:
                        away_in_a_row = 0
                    if in_a_row >= UNWEIGHED_STOP or away_in_a_row >= AWAY_STOP:
                        break
                    continue
                in_a_row = away_in_a_row = 0
            size = size or 0
            new = {p: (w or 0) for p, w in shared_of.get(unit, ()) if p not in paid}
            extra = sum(new.values())
            if taken:
                if used + size > ctx.origin_bytes:
                    break
                if used + size + extra > ctx.origin_bytes:
                    if passed is not None:
                        passed.add(unit)
                    continue
            taken.append(unit)
            used += size + extra
            paid.update(new)
    return set(taken), {"origin_units": len(taken), "origin_units_sampled": len(size_of),
                        "origin_bytes": used, "origin_bytes_bound": ctx.origin_bytes,
                        **({"origin_units_unlisted": unweighed - len(away_seen)} if unweighed > len(away_seen) else {}),
                        **({"origin_units_unreachable": len(away_seen),
                            "origin_unreachable_why": away_seen[0]} if away_seen else {})}


def _mib(n: int) -> str:
    return f"{n / (1 << 20):,.0f} MiB" if n >= 1 << 20 else f"{n / 1024:,.0f} KiB"


def _reach(ctx: Ctx, per_group: dict, compared_in: dict, group_of: dict,
           shared_of: dict, keep, passed: set, in_part: dict) -> str:
    """WHAT THE CHECK REACHED, BY LAYER AND GROUP, AND WHY NOT THE REST (03
    §3.2, amended 2026-11-17) — said in the outcome, never left for the
    reader to infer: a check that compared no record of a layer says so
    first, so a pass on wikipedia's archive records alone cannot read as a
    pass of its dump layer (München, 2026-11-17: 2 records, both from
    fa/001.parquet, and ~30 M dump-layer records never compared). Empty
    where the origin's units name no group."""
    if not per_group:
        return ""
    units: dict[tuple, list[str]] = {}
    for u, g in group_of.items():
        units.setdefault(g, []).append(u)
    layers: dict[str, list[tuple]] = {}
    for g in sorted(per_group):
        layers.setdefault(g[0], []).append(g)
    said, missing = [], []
    for layer, groups in layers.items():
        n = sum(per_group[g] for g in groups)
        got = sum(compared_in.get(g, 0) for g in groups)
        parts = []
        for g in groups:
            us = units.get(g, ())
            if compared_in.get(g):
                part = f"{g[1]} {compared_in[g]:,} of {per_group[g]:,}"
                if any(u in in_part for u in us):
                    part += " (in part: its unit read is heavier than the bound)"
                parts.append(part)
                continue
            pieces: dict[str, int] = {}
            for u in us:
                for p, w in shared_of.get(u, ()):
                    pieces[p] = w or 0
            weight = sum(pieces.values())
            names = ", ".join(sorted(p.rsplit("/", 1)[-1] for p in pieces))
            if any(u in passed for u in us):
                why = (f"its shared pieces alone ({names}, {_mib(weight)}) are heavier than the "
                       f"bound: read only when the seed ranks one of its units first"
                       if weight > ctx.origin_bytes else
                       f"its shared pieces ({names}, {_mib(weight)}) did not fit beside what "
                       f"was read before them")
            elif keep is not None and any(u in keep for u in us):
                why = "its units were read and none of its records was compared"
            else:
                why = "the bound was spent before the seed reached it"
            parts.append(f"{g[1]} none of {per_group[g]:,}: {why}")
        said.append(f"{layer} {got:,} of {n:,} sampled record(s) compared ({'; '.join(parts)})")
        if not got:
            missing.append(f"no {layer}-layer record was compared")
    head = (" — " + "; ".join(missing).upper()) if missing else ""
    return head + " — by layer: " + " · ".join(said)


def check_figures(ctx: Ctx) -> Outcome:
    """Every plate the sampled shards' records name and this peer HOLDS
    hashes to the name the record gave it (03 §3.2, 09 §9.8).

    `named - held` IS NOT A FAILURE, and that is the whole shape of this
    check. The figures containers are a member like any other: a peer may
    hold the records of a shard and not its plates — 04 §4.4 lets it ask
    to be spared them, and 51 GB is a reason someone would. What would be
    a failure is a plate whose bytes disagree with the record, because
    that is the one thing the hash on the record line exists to catch.

    A `carried: false` entry names a plate the ORIGIN has and this
    collection did not carry — a record written before 08 §8.7's amendment
    of 2026-10-25 ("Every plate"), which left SVGs behind; every plate is
    carried since. It is not counted as named: there is nothing to hold and
    never will be, and counting it would make `named - held` grow with
    every such entry.
    """
    from . import figures as figures_mod

    shards = _shards(ctx, "figures")
    if int(getattr(ctx.codex, "record_line", 1) or 1) < 2:
        return Outcome("figures", INCONCLUSIVE, {"shards": 0, "named": 0,
                                                 "held": 0, "failed": []},
                       why="this collection's `record_line` is 1, so its "
                           "records carry no `figures` key and there are no "
                           "plates to check (09 §9.5)")
    # THE SNAPSHOT LISTS THE CONTAINER of a shard whose records name plates
    # (09 §9.4: a file no snapshot lists is not served). A record_line 3
    # snapshot made before snapshot.FIGURES_LISTED_FROM listed none, and this
    # check passed it — on a peer, named N and held 0 reads as "spared the
    # images" (EUR-Lex5, 2026-12-17). Read from the records, so a peer that
    # holds no container finds it too; none for an origin-only collection,
    # whose snapshots list none by RAGE's rule
    from app.rage import origin_only as rage_origin_only
    listed = ({(f.slice, f.n) for f in ctx.snapshot.figures}
              if rage_origin_only.figures_listed(ctx.codex) else None)
    named = held = 0
    failed, ran = [], []
    for s in shards:
        try:
            records = ctx.records_of(s)
        except FileNotFoundError:
            continue
        ran.append(s)
        want: set[str] = set()
        for r in records:
            if len(r.get("figures") or []) > figures_mod.MAX_PER_RECORD:
                failed.append(f"{r.get('uid')}:names {len(r['figures'])} figures, over "
                              f"{figures_mod.MAX_PER_RECORD} (08 §8.7)")
            for f in r.get("figures") or []:
                if f.get("carried") is False:
                    continue
                want.add(figures_mod.bare(f["hash"]))
        named += len(want)
        if want and listed is not None and (s.slice, s.n) not in listed:
            failed.append(f"{s.slice}/{s.n:05d}: its records name {len(want)} plate(s) and snapshot "
                          f"{ctx.snapshot.snapshot_id} lists no container for it (made before "
                          f"{snap.FIGURES_LISTED_FROM}?): a new snapshot lists it")
        container = ctx.shard_tree / shard_mod.figures_path(s.slice, s.n)
        if not container.is_file():
            continue
        try:
            stored = set(figures_mod.read_index(container))
            read, bad = figures_mod.verify(container)
        except figures_mod.FigureError as e:
            # the container itself, not one plate in it
            failed.append(f"{s.slice}/{s.n:05d}: {e}")
            continue
        held += read
        failed += sorted(bad)
        # a plate in the container that no record names: the container is
        # the shard's, so this is the two coming apart in the other
        # direction, and it is as much a fault as a missing one
        failed += [f"{h}:unnamed" for h in sorted(stored - want)]
    if not ran:
        return Outcome("figures", INCONCLUSIVE,
                       why=_none_held(ctx))
    return Outcome("figures", FAIL if failed else PASS,
                   {"shards": len(ran), "named": named, "held": held,
                    "failed": sorted(failed)[:64]},
                   ctx.seed, _shard_ids(ctx.codex, ran),
                   why=f"{named} plate(s) named over {len(ran)} sampled "
                       f"shard(s), {held} held, {len(failed)} failing")


def _not_yet(check: str, why: str):
    def run(_ctx: Ctx) -> Outcome:
        return Outcome(check, INCONCLUSIVE, why=why)
    return run


#: Every row of 03 §3.2's table, so a plan naming one that is not built
#: gets INCONCLUSIVE with a reason rather than silence. 03 §3.1: an
#: inconclusive check "is reported with its reason, and it is retried".
CHECKS: dict[str, Callable[[Ctx], Outcome]] = {
    "roots": check_roots,
    "records": check_records,
    "chunks": check_chunks,
    "license": check_license,
    "signature": check_signature,
    "calibration": check_calibration,
    "vectors-sample": check_vectors_sample,
    "records-vs-origin": lambda ctx: check_records_vs_origin(ctx),
    "image-equivalence": lambda ctx: check_image_equivalence(ctx),
    "centres": _not_yet(
        "centres", "needs `hold index build --vector` and the centres member "
                   "of 02 §2.4 (migration plan step 5); not built"),
    "labels": _not_yet(
        "labels", "needs the published centres this collection has none of "
                  "(02 §2.4); not built"),
    "figures": check_figures,
    "anchor": lambda ctx: check_anchor(ctx),
    "origin-seal": lambda ctx: check_origin_seal(ctx),
    "evaluation": _not_yet(
        "evaluation", "needs the suite `space.evaluation` names; this "
                      "collection declares none" ),
    "model-agreement": _not_yet(
        "model-agreement", "re-runs a `model` method's claims (02 §2.10); "
                           "not built — no collection has a `model` method "
                           "yet, and its floor is measured before the first"),
    # the step-sister's (02 §2.7, 03 §3.2; amended 2026-11-29): rows of the
    # table, built with the read run (stage c) — inconclusive until then
    "consistency": _not_yet(
        "consistency", "a step-sister's record against its figure and text "
                       "(02 §2.7); built with the read run, not yet"),
    "read-gate": _not_yet(
        "read-gate", "a step-sister's describer reproducing its own bytes on "
                     "the read set (02 §2.7); built with the read run, not yet"),
}


# --------------------------------------------------------------------------
# the run

def run(root, name: str, codex, snapshot: snap.Snapshot, *, seed: bytes,
        checks: Sequence[str] | None = None, sample: str | None = None,
        embed=None, vectors_for=None, reference=None, reparse=None,
        origin_unit=None, origin_bytes: int | None = None,
        weigh_unit=None,
        against: dict | None = None,
        only_shards: Sequence[str] | None = None,
        live: Path | None = None,
        log=None, reparse_many=None, origin_is_copy: bool = False,
        calibration_answers=None, verified: Mapping[str, str] | None = None,
        keep: Callable[[str], Outcome | None] | None = None,
        on_outcome: Callable[[Outcome], None] | None = None) -> Report:
    """Run the plan and report. Writes nothing — `attest` does that, or
    `on_outcome`, called with each check's outcome AS IT ENDS (2026-12-18:
    wikidata's roots and chunks PASSED on 12-16, 509 s and 1,482 s, and the
    run was ended at its 3 h bound during the next check, so nothing was
    attested and the copy stayed in quarantine for a pass it had made).

    `origin_bytes` RAISES what `records-vs-origin` may read of the origin for
    this run and cannot lower it — 07 §7.3's rule for `--sample`, for the same
    reason: a peer may always check more than the rule asks, never less.

    `verified`: `Ctx.verified`. `keep(check)`: this peer's own attestation of
    the check on this very snapshot, as an Outcome naming it (`kept`), where
    the check need not run again (`seeded_checks.kept`); None runs it."""
    say = log or (lambda *_a: None)
    planned = plan_of(root, name, codex)
    want = tuple(checks) if checks else planned
    unknown = [c for c in want if c not in CHECKS]
    if unknown:
        raise CheckError(
            f"{', '.join(unknown)}: no such check. 03 §3.2's table is "
            f"{', '.join(sorted(CHECKS))}")
    if checks:
        outside = [c for c in want if c not in planned]
        if outside:
            # Running a check the plan does not name is allowed and is what
            # `hold records check` does; it is said aloud because the
            # attestation it produces is about a check this collection does
            # not require, and a reader has to be able to tell.
            say(f"note: {', '.join(outside)} is not in this collection's plan")

    ctx = Ctx(Path(root), name, codex, snapshot, seed, sample, embed,
              vectors_for, reference, reparse, origin_unit,
              max(ORIGIN_BYTES, int(origin_bytes or 0)), against, tuple(only_shards) if only_shards else None,
              Path(live) if live else None, weigh_unit, reparse_many=reparse_many,
              origin_is_copy=bool(origin_is_copy), calibration_answers=calibration_answers,
              verified=verified)
    outcomes = []
    ctx = dataclasses.replace(ctx, log=say)
    # the SEED, said first: a run whose report is never written (a kill, a
    # stop) can still be run again on the very same sample (`--seed`)
    say(f"{'seed':<13} {seed.hex()}")
    for c in want:
        began = time.monotonic()
        held = keep(c) if keep is not None else None
        if held is not None:
            say(f"{held.result.upper():<13} {held.check:<18} {held.why}")
            outcomes.append(dataclasses.replace(held, secs=time.monotonic() - began))
            if on_outcome is not None:
                on_outcome(outcomes[-1])
            continue
        try:
            # each check's START said with its UTC time (2026-12-18): a check
            # the kernel kills leaves no outcome line, and its kill must be
            # placed against the log and the cgroup's own events
            say(f"{'started':<13} {c:<18} {time.strftime('%H:%M:%SZ', time.gmtime())}")
            o = CHECKS[c](ctx)
        except CheckError:
            # the plan itself is wrong, which is not one check's verdict
            raise
        except Exception as e:                          # noqa: BLE001
            # A CHECKER THAT CRASHED PROVED NOTHING — so inconclusive, with
            # the reason, which is what 03 §3.1 asks for ("reported with
            # its reason, and it is retried"). Never FAIL: a defect in the
            # checker is not a defect in the collection, and this is the
            # report an operator decides to replace a collection on.
            #
            # And never the whole run: an attestation is per check (09
            # §9.8), so the other eight are independently worth having.
            # One unreadable file denying every result is the same mistake
            # the worker's round loop made with a malformed TOML.
            o = Outcome(c, INCONCLUSIVE, {"error": f"{type(e).__name__}"},
                        why=f"the check itself failed: {type(e).__name__}: "
                            f"{e}"[:400])
        o = dataclasses.replace(o, secs=time.monotonic() - began)
        say(f"{o.result.upper():<13} {o.check:<18} {o.why} ({_peaks()}; {o.secs:.0f} s)")
        if o.result == FAIL:
            # WHAT FAILED, SAID AS IT ENDS (2026-12-18): wikipedia-nemo's
            # chunks failed "14 failing" in a run the kernel killed later,
            # and the names were only in the JSON report it never wrote
            named = _failures(o.detail)
            if named:
                say(f"{'':<13} {o.check:<18} failing: {', '.join(named[:FAILURES_SAID])}"
                    + (f" and {len(named) - FAILURES_SAID} more" if len(named) > FAILURES_SAID else ""))
        outcomes.append(o)
        if on_outcome is not None:
            on_outcome(o)
    return Report(codex.collection_id, snapshot.snapshot_id, snapshot.hash,
                  tuple(outcomes))


#: how many of a failing check's names its line says
FAILURES_SAID = 40


def _failures(detail: Any) -> list[str]:
    """A failing outcome's names (its detail's `failed`), as strings."""
    got = detail.get("failed") if isinstance(detail, dict) else None
    return [str(x) for x in got] if isinstance(got, (list, tuple)) else []


def _peaks() -> str:
    """This process's high-water mark so far, and the largest of its children
    that have ended (`getrusage`, KiB on Linux) — said on each check's line,
    so the check that raised the peak is named by its own line."""
    import resource
    me = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    child = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return f"peak {me / (1 << 20):.1f} GiB here, {child / (1 << 20):.1f} GiB a child"


def landed_checks(codex) -> tuple[str, ...]:
    """What 03 §3.6's first test asks of a part this peer holds: `roots` and
    `chunks` for a collection with a space, `roots` alone for an annotations
    collection (its parts cut no chunks) — and `records` beside either, the
    cheap check of the bytes just landed (invariant 11's `origin_hash`)."""
    if getattr(codex, "annotates", None) is not None:
        return ("roots", "records")
    return ("roots", "records", "chunks")


def part_name(path: str) -> str | None:
    """`records/<slice>/<NNNNN>.<container suffix>` → `<slice>/<NNNNN>`, the
    name `only_shards` takes; None for any other member file. A slice may
    hold "/" (legi's `kind=…/year=…`): until 2026-11-13 such a part landed
    from a peer was never checked here (`attest_landed` found no part)."""
    text = str(path)
    if not text.startswith("records/"):
        return None
    return shard_name(text)


def attest_landed(root, name: str, codex, snapshot: snap.Snapshot, parts: Sequence[str], *,
                  key=None, platform_image: str | None = None, now: str | None = None,
                  log=None) -> dict[str, Any]:
    """A fetched copy's OWN checks over the parts that just landed (03 §3.6,
    test 1 — amended 2026-10-20): `landed_checks` run on `parts` alone and
    attested where this peer can sign and knows its image. Until today
    nothing ran them after a take: a copy taken from the offer sat in
    quarantine, "roots not yet run on this peer", until someone typed `hold
    check` (Perugia, gutenberg-book-editions, 2.5 h). The cost is the
    parts landed, never the collection: roots is one hash pass over each,
    records one decode, chunks one re-cut. Returns the results per check,
    the attestation ids written, and why nothing was written if so."""
    import os
    wanted = [p for p in (shard_name(x) for x in parts) if p]
    out: dict[str, Any] = {"parts": wanted, "results": {}, "attestations": {}, "why": ""}
    if not wanted:
        out["why"] = "no record part landed"
        return out
    report = run(root, name, codex, snapshot, seed=os.urandom(32), checks=landed_checks(codex),
                 only_shards=wanted, log=log)
    out["results"] = {o.check: o.result for o in report.outcomes}
    if key is None:
        out["why"] = "this peer has no key: checked, not attested (07 §7.8)"
    elif platform_image is None:
        out["why"] = ("this process does not know its image (LOUISE_PLATFORM_IMAGE): "
                      "checked, not attested (09 §9.8)")
    elif any(o.attestable for o in report.outcomes):
        from datetime import datetime, timezone
        when = now or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        out["attestations"] = write_attestations(root, name, report, codex, snapshot, key,
                                                 platform_image=platform_image, now=when)
    return out


def attestation(outcome: Outcome, codex, snapshot: snap.Snapshot, key, *,
                platform_image: str, now: str) -> dict[str, Any]:
    """09 §9.8's body, signed under `louise/attestation/v1`."""
    # ... and a `forgery` proof names the encoder that recomputed (09 §9.8,
    # amended 2026-10-07 with 03 §3.5: the recomputed hash means nothing
    # without the encoder that made it)
    statistical = outcome.check in ("vectors-sample", "calibration",
                                    "centres", "evaluation", "forgery")
    # 09 §9.8: from the engine amendment the body names the ENGINE used, by
    # its id, and is version 3 — "version 2 is this body with
    # `encoder_image`". A version-2 collection's attestations keep the shape
    # they have always been written in, image and all.
    from .codex import encoder_field
    engine_key, engine = encoder_field(codex)
    body = {
        "kind": "louise-attestation",
        "version": 3 if engine_key == "encoder_engine" else 1,
        "collection_id": codex.collection_id,
        "snapshot_id": snapshot.snapshot_id,
        "snapshot_hash": snapshot.hash,
        "check": outcome.check,
        "seed": outcome.seed.hex() if outcome.seed else None,
        "shards": list(outcome.shards),
        "result": outcome.result,
        "detail": outcome.detail,
        "platform_image": platform_image,
        engine_key: engine if statistical else None,
        "encoder_weights": codex.space.encoder.weights if statistical else None,
        "key": env.key_text(key.verify_key),
        "time": now,
    }
    return env.sign(env.ATTESTATION, body, key)


def write_attestations(root, name: str, report: Report, codex,
                       snapshot: snap.Snapshot, key, *, platform_image: str,
                       now: str) -> dict[str, str]:
    """One per COMPLETED check, at 09 §9.8's path.

    Per check and never per run: a run that failed one check of six still
    proves the other five, and a peer that could only attest whole runs
    would publish nothing whenever one check was inconclusive.
    """
    out: dict[str, str] = {}
    if not (Path(root) / name).is_dir():
        # never re-create a collection by name: a long check whose collection
        # was renamed or forgotten meanwhile writes nothing here (its caller
        # resolves the name by identity, `collection.where_now`)
        return out
    for o in report.outcomes:
        if o.kept:
            out[o.check] = o.kept             # attested already: nothing new is written
            continue
        if not o.attestable:
            continue
        doc = attestation(o, codex, snapshot, key, platform_image=platform_image,
                          now=now)
        out[o.check] = write_attestation(root, name, codex, doc)
    return out


def write_attestation(root, name: str, codex, doc: dict[str, Any]) -> str:
    """One signed attestation at 09 §9.8's path; its id."""
    aid = env.body_id(doc["body"])
    d = (Path(root) / name / "state" / "attestations" /
         shard_mod._hex(codex.collection_id))
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{shard_mod._hex(aid)}.json").write_bytes(cx.canonical_json(doc))
    return aid
