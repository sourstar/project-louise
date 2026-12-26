"""`hold figures embed` — a collection's figures, embedded into its own space
(docs/notes/figure-embeddings.md D2, D3; 09 §9.3 `space.figures`, §9.6 the
`figures` table; 07 amended 2026-12-13). The operator, 2026-12-13: "Add the
image embedding to each collection holding images".

THE UNIT (D2): one vector per CARRIED figure of a record, id `<uid>:f<seq>`,
its input the figure prepared by the space's rule (`space.figures.input`,
`describer.prepare` — the read stage's and the gate's own function) and sent
as `document.instruction` + the image (the client puts the instruction before
it, app/engines/embeddings.py `_documents`). A figure this node does not carry is not
embedded here (invariant 11: a slice a node may hold or not, embed or not). A
smaller rendition of another figure of the record (the plugin's `renditions`,
the Met's primaryImageSmall) and a second occurrence of the same bytes are
one picture, embedded once: the first `seq`.

WHAT IS HELD IS NOT EMBEDDED AGAIN. The pass reads the table's ids once
(`held`); a figure whose id is held with the same sha256 and the same record
(`source_hash`) is skipped, one held with another sha256 is replaced, and a
row whose record no longer names it is dropped — so the pass is resumable and
safe to re-run (invariant 2). A row whose figure is the same bytes but whose
record changed is MOVED: its `chunk` placed again in the record's new text and
rewritten with the vector it has (RULE 1: identical input, identical vector),
never embedded again.

WHERE A FIGURE IS READ (D6): each row names the chunk of its record that
places it — the chunk carrying its `[Illustration…]` marker, by the rule the
ask's figures use (app/ask/figures.py `placed`, the record cut by its layer,
invariant 3) — else the record's first chunk. A hit of the figure leg is then
that chunk, one lookup in the text index. Placing cuts the record again, so it
is done only for a record with a figure to write.

THE GATE PER ANSWER (03 §3.3): every batch's answers must name a run this
node validated for the space's FIGURES role (`before_write`, run_check.guard
with role "figures"); a run it has not tested is gated at once. Nothing is
written from an answer that names another.

A FIGURE THAT CANNOT BE PREPARED (an image Pillow cannot decode, a container
that does not hold it) is a FAULT of that figure, never of the record: kept in
`state/figure-faults.json` by id and sha256, skipped by every later pass while
its bytes are the same, and counted in the summary. Nothing else stops.

MULTI-THREADED (CLAUDE.md): a batch's figures are read and prepared on
`threads` threads (decoding and LANCZOS release the GIL in Pillow); the card
answers one figure a request (the figure load runs `parallel: 1`, D8).

THE COMMIT is every `commit` figures and at a stop: SIGTERM finishes the
request in flight, writes what was answered, exits 130 (invariant 2, 07 §7.7).
"""
from __future__ import annotations

import hashlib
import json
import os
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import describer, figures as figs_mod
from .codex import CodexError

def _container_fault(fault: dict) -> bool:
    """A fault kept for a container that was not there (before 2026-12-17 a
    missing container faulted every figure it holds): asked again, never
    skipped — the container is restored or the pass stops on it."""
    return str(fault.get("why", "")).startswith("FileNotFoundError")


#: figures a commit carries (the unit an interruption can lose to a kill)
COMMIT = 256
#: a wait before a write this long is said, with its time (the gate on a busy card)
GATE_SAY_S = 5.0
#: containers whose index is kept (a part's figures are read in a row)
INDEX_KEEP = 4
FAULTS_FILE = "figure-faults.json"


class FigureEmbedRefused(CodexError):
    """A rule stood in the way before anything was done (exit 2)."""


def figures_work_off(collection, *, unread_is_off: bool = True) -> str | None:
    """Why this node embeds none of the collection's images NOW, in words, or
    None. The embed mode first — it rules every kind of embedding (operator,
    2026-12-24; `db.model_work_off`, 2026-12-18) — then the grow profile's
    Images box (07 §7.8 `embed_figures`, `collections.figures_embed_of`), read
    from the collection's file as it is now: `hold figures embed` asks again
    every 30 s and the worker's figures keeper at each poll, so a box
    unchecked stops a pass between requests. A file that cannot be read FAILS
    CLOSED, as the mode does (`unread_is_off=False`: no change)."""
    import tomllib
    from app.engines import collections as collections_mod
    from app.store import db
    off = db.model_work_off(collection) if unread_is_off else db.model_work_off(collection, unread_is_off=False)
    if off:
        return off
    name = getattr(collection, "name", "?")
    stated = getattr(collection, "embed_figures", None)
    try:
        path = collections_mod.config_toml_path(name)
        if path.is_file():
            got = tomllib.loads(path.read_text(encoding="utf-8")).get("embed_figures")
            stated = got if isinstance(got, bool) else None
    except Exception as e:   # noqa: BLE001 — fail closed
        if not unread_is_off:
            return None
        return f"{name}: {db.MODE_UNREAD} ({type(e).__name__}: {e}): no image is embedded until it reads"
    if stated is False:
        return f"{name}: its images are not embedded (the grow profile's Images box: embed_figures = false)"
    return None


@dataclass(frozen=True)
class Figure:
    """One carried figure of a record, as the pass embeds it."""
    id: str
    book_id: int
    seq: int
    sha256: str              # bare hex, as the record's `figures` names it
    source: str | None       # the record's `content_hash`
    container: Path
    chunk: str = ""          # the chunk that places it (empty: nothing to write)


@dataclass
class Built:
    parts: int = 0
    seen: int = 0            # carried figures the parts name
    written: int = 0
    replaced: int = 0        # held with another figure, embedded again
    moved: int = 0           # the same figure, its record changed: placed again, its vector kept
    dropped: int = 0         # held, and no record names them any more
    left_out: int = 0        # held, of a figure the plugin's rule does not embed (`main_only`)
    left_out_dropped: int = 0  # of those, dropped (`drop_left_out`)
    faulted: int = 0         # could not be prepared (new this pass)
    skipped_faults: int = 0  # faulted before, bytes unchanged
    would_embed: int = 0     # a dry run's count of what a real pass would ask the encoder
    from_cursor: int = 0     # parts the cursor showed done, not read (`Cursor`)
    interrupted: bool = False
    faults: list[str] = field(default_factory=list)

    @property
    def nothing_to_do(self) -> bool:
        return (self.written == 0 and self.dropped == 0 and self.moved == 0
                and self.left_out_dropped == 0 and not self.interrupted)


def rule_of(codex) -> dict[str, Any]:
    """The space's figure input rule, refused where this platform would
    prepare other pixels (`calibration.figure_inputs`' check)."""
    fi = getattr(codex.space, "figures", None) if codex.space is not None else None
    if fi is None:
        raise FigureEmbedRefused(
            "this collection's space embeds no figures (09 §9.3 `space.figures`): "
            "it is re-created with a figures side to embed them (docs/notes/figure-embeddings.md D7)")
    rule = dict(fi.input)
    try:
        describer.rule_filter(rule)
    except ValueError as e:
        raise FigureEmbedRefused(str(e)) from None
    return rule


def source_hex(content_hash) -> str | None:
    """A record's `content_hash` as the table's `source_hash` holds it (hex)."""
    b = _source(content_hash)
    return b.hex() if b else None


def current(held_row, fig: "Figure") -> bool:
    """The table's row is this figure of this record as it is now."""
    return (held_row is not None and held_row[0] == fig.sha256
            and held_row[1] == source_hex(fig.source))


class Selected(tuple):
    """`figures_of`'s answer: (figures, book ids), and `left_out` — the ids of
    carried figures the plugin's rule does not embed (`MAIN_ONLY`)."""
    left_out: frozenset = frozenset()


def main_only(plugin) -> bool:
    """THE MAIN PICTURE ONLY (operator, 2026-12-24: "The met and the louvre
    collection types: when images are embedded only the main one is"): the
    plugin's `FIGURES_EMBEDDED = "main"`. Its main picture is the record's
    first figure that is not a smaller rendition of another — the Met's
    primaryImage where it served one, the Louvre's picture of lowest
    `position` — embedded where this node carries it."""
    return getattr(plugin, "FIGURES_EMBEDDED", "all") == "main"


def figures_of(records: Iterable[dict], container: Path, *,
               renditions: Callable[[dict], set] | None = None,
               place: Callable[[dict], tuple[dict[int, str], str]] | None = None,
               held: dict | None = None, main: bool = False) -> Selected:
    """The carried figures of `records` (D2) and the book ids of every record
    read, figures or none (a record that lost its figures drops its rows).
    `place(record)` -> ({index in its `figures`: chunk id}, its first chunk
    id), asked only of a record with a figure `held` does not hold as it is.
    `main`: the record's main figure only (`main_only`); the ids of the other
    carried ones are the answer's `left_out`."""
    from app.store import figure_vectors as fv
    out: list[Figure] = []
    books: set[int] = set()
    left: set[str] = set()
    for rec in records:
        book = int(rec.get("native_id", 0))
        books.add(book)
        smaller = renditions(rec) if renditions is not None else set()
        seen: set[str] = set()
        mine: list[tuple[int, Figure]] = []
        first = True
        for index, f in enumerate(rec.get("figures") or []):
            if f.get("seq") in smaller:
                continue
            if main and not first:
                if f.get("carried"):
                    left.add(fv.figure_id(rec["uid"], int(f["seq"])))
                continue
            first = False
            if not f.get("carried"):
                continue
            sha = figs_mod.bare(f["hash"])
            if sha in seen:
                continue
            seen.add(sha)
            mine.append((index, Figure(fv.figure_id(rec["uid"], int(f["seq"])), book, int(f["seq"]),
                                       sha, rec.get("content_hash"), container)))
        if mine and place is not None and (
                held is None or not all(current(held.get(f.id), f) for _, f in mine)):
            at, first = place(rec)
            mine = [(i, _with_chunk(f, at.get(i) or first)) for i, f in mine]
        out.extend(f for _, f in mine)
    got = Selected((out, books))
    got.left_out = frozenset(left)
    return got


def _with_chunk(f: Figure, chunk: str) -> Figure:
    from dataclasses import replace
    return replace(f, chunk=chunk)


def placer(collection) -> Callable[[dict], tuple[dict[int, str], str]]:
    """`place` for `figures_of`: the record cut by its layer (invariant 3:
    the chunks the text index holds) and its markers placed by the ask's
    own rule (app/ask/figures.py `placed`, overlaps included)."""
    def place(rec: dict) -> tuple[dict[int, str], str]:
        from app.format import layers
        from app.ask import figures as ask_figures
        uid = str(rec["uid"])
        row = {"uid": uid, "native_id": str(rec.get("native_id") or uid.split(":", 1)[1]),
               "lang": rec.get("lang")}
        chunks = sorted(layers.chunks_for_document(collection, row, ask_figures._sections(rec),
                                                   title=rec.get("title")),
                        key=lambda c: c["seq"])
        if not chunks:
            return {}, ""
        at: dict[int, str] = {}
        for c, indices in zip(chunks, ask_figures.placed([c["text"] for c in chunks])):
            for i in indices:
                at.setdefault(i, str(c["id"]))
        return at, str(chunks[0]["id"])
    return place


def book_of(figure_id: str) -> int:
    """The native id inside `<source>:<native id>:f<seq>`."""
    return int(figure_id.rsplit(":", 2)[1])


# ---- faults ---------------------------------------------------------------

def faults_path(root: Path, name: str) -> Path:
    return Path(root) / name / "state" / FAULTS_FILE


def read_faults(root: Path, name: str) -> dict[str, dict[str, str]]:
    try:
        got = json.loads(faults_path(root, name).read_text(encoding="utf-8"))
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def write_faults(root: Path, name: str, faults: dict[str, dict[str, str]]) -> None:
    p = faults_path(root, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(faults, sort_keys=True, indent=1), encoding="utf-8")
    os.replace(tmp, p)


PROGRESS_FILE = "figure-progress.json"
CURSOR_FILE = "figure-cursor.json"
CURSOR_VERSION = 1
#: parts a cursor gathers before it is written, where nothing is pending
CURSOR_EVERY = 64
_MOD = 1 << 256


# ---- THE PART CURSOR (operator, 2026-12-24: "Implement a cursor: avoid
# repetitive operations if the cost is small (i.e. implementing a cursor),
# anyway a rescan can be manually triggered") ----------------------------------
#
# A part whose content is the one a pass already finished, and whose figures
# the table holds as that pass left them, has nothing to embed, move or drop:
# it is not read again. What "the same" means, by content only (CLAUDE.md, a
# file's change is judged by its content):
#   - the part: its snapshot entry's `records_root` (09 §9.4: over its
#     records' content hashes, which name every figure's sha256 and the record's
#     source hash) and `root` (the stored file's BitTorrent v2 pieces root);
#   - the rule: the space's figure input rule and its figures side's calibration;
#   - the table: a digest of everything it holds (`HeldDigest`), compared with
#     the one the cursor was written beside. Anything else that changed the
#     table — a carry, a re-creation, a hand — discards the whole cursor, and
#     the pass walks every part, as before the cursor.
# A part is entered in the cursor only once what it wrote is committed (after
# the flush; invariant 2), and only when nothing of it is to be asked again:
# a fault kept for a missing container is asked again, so its part is not done.
# `hold figures embed <name> --rescan` walks every part whatever the cursor says
# (and writes it anew).
#
# STANDARD: the table's digest is an incremental multiset hash, AdHash
# (Bellare & Micciancio, "A New Paradigm for Collision-free Hashing", 1997):
# the sum mod 2^256 of each entry's SHA-256, so a write changes it by its
# entries alone and the pass never hashes the table twice. Not taken: Lance's
# own table version, which a compaction bumps and a re-created table restarts.


def _entry(i: str, value) -> int:
    fig, src = value[0], value[1]
    return int.from_bytes(hashlib.sha256(f"{i}\0{fig}\0{src or ''}".encode()).digest(), "big")


class HeldDigest(dict):
    """`held` ({id: (figure sha256, source hex)}) that keeps the AdHash of
    what it holds as it changes, and its ids by book: a part's stale rows are
    found among its own books' ids, never by a walk of the whole table (a
    per-part cost of the corpus' size, CLAUDE.md)."""

    def __init__(self, items=()) -> None:
        super().__init__(items)
        self.sum = sum(_entry(i, v) for i, v in self.items()) % _MOD
        self.books: dict[int, set[str]] = {}
        for i in self:
            self._book(i).add(i)

    def _book(self, key: str) -> set[str]:
        try:
            b = book_of(key)
        except (ValueError, IndexError):
            b = -1
        return self.books.setdefault(b, set())

    def of_books(self, books) -> list[str]:
        return [i for b in books for i in self.books.get(b, ())]

    def __setitem__(self, key, value) -> None:
        if key in self:
            self.sum = (self.sum - _entry(key, dict.__getitem__(self, key))) % _MOD
        else:
            self._book(key).add(key)
        super().__setitem__(key, value)
        self.sum = (self.sum + _entry(key, value)) % _MOD

    def __delitem__(self, key) -> None:
        self.sum = (self.sum - _entry(key, dict.__getitem__(self, key))) % _MOD
        self._book(key).discard(key)
        super().__delitem__(key)

    _absent = object()

    def pop(self, key, default=_absent):
        if key in self:
            v = dict.__getitem__(self, key)
            del self[key]
            return v
        if default is HeldDigest._absent:
            raise KeyError(key)
        return default

    def digest(self) -> str:
        return f"{self.sum:064x}"


def part_key(part) -> str:
    return f"{getattr(part, 'slice', '')}/{int(getattr(part, 'n', 0)):05d}"


def part_identity(part) -> str | None:
    """What a part's content is (its snapshot entry's two roots); None where
    the entry states neither, so a cursor never stands for it."""
    a, b = getattr(part, "records_root", None), getattr(part, "root", None)
    return f"{a}:{b}" if a and b else None


def rule_identity(codex, *, main: bool = False) -> str:
    fi = codex.space.figures
    body = {"input": rule_of(codex), "calibration": getattr(fi, "calibration", None)}
    if main:                     # the main picture only: another selection, every part read again
        body["figures"] = "main"
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def cursor_path(root: Path, name: str) -> Path:
    from app.store import collection_files as cf
    return cf.at(Path(root) / name, f"state/{CURSOR_FILE}")


def read_cursor(root: Path, name: str, *, rule: str, held: str) -> tuple[dict[str, dict], str | None]:
    """The parts done ({key: {id, figures, faults}}) and None, or {} and why the
    cursor stands for nothing (none yet, another rule, the table changed)."""
    p = cursor_path(root, name)
    try:
        got = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, "no cursor yet"
    except (OSError, ValueError) as e:
        return {}, f"its cursor is unreadable ({type(e).__name__}): every part is read"
    if not isinstance(got, dict) or got.get("version") != CURSOR_VERSION:
        return {}, "its cursor is of another version: every part is read"
    if got.get("rule") != rule:
        return {}, "the figure rule changed since its cursor: every part is read"
    if got.get("held") != held:
        return {}, "the figures table changed since its cursor was written: every part is read"
    parts = got.get("parts")
    return (dict(parts), None) if isinstance(parts, dict) else ({}, "its cursor names no parts")


def write_cursor(root: Path, name: str, *, rule: str, held: str, parts: dict[str, dict]) -> None:
    p = cursor_path(root, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": CURSOR_VERSION, "rule": rule, "held": held,
                               "parts": parts}, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


def progress_path(root: Path, name: str) -> Path:
    return Path(root) / name / "state" / PROGRESS_FILE


def write_progress(root: Path, name: str, *, target: int, faulted: int, at: float) -> None:
    """What the last whole pass counted: the figures the parts name (the
    card's target) and those faulted, WITH the time that count was true
    (CLAUDE.md "A count travels with the time it was true"). Counting the
    target means reading every part's records, so the card never does it;
    the live side — the vectors held — is read when the card is drawn."""
    _merge_progress(root, name, {"target": int(target), "faulted": int(faulted),
                                 "counted_at": float(at)})


def write_passed(root: Path, name: str, *, snapshot_id: str, at: float) -> None:
    """The snapshot the last WHOLE pass embedded — every part read, nothing
    interrupted, not a dry run — and when: what the worker's figures keeper
    asks before it starts another (`due`)."""
    _merge_progress(root, name, {"passed": {"snapshot_id": str(snapshot_id), "at": float(at)}})


def due(root: Path, name: str, latest_snapshot_id: str | None) -> str | None:
    """Why a pass over the collection's figures has work now, in words, or
    None (docs/notes/figures-embed-stage.md §3). A pass walks every part of
    the latest snapshot, a cost of the corpus' size, so the keeper starts one
    only when the latest snapshot is not the one the last whole pass embedded:
    a collection whose images are all embedded costs one read of this small
    file a beat. No snapshot: nothing to embed."""
    if not latest_snapshot_id:
        return None
    try:
        got = json.loads(progress_path(root, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        got = None
    passed = got.get("passed") if isinstance(got, dict) else None
    was = passed.get("snapshot_id") if isinstance(passed, dict) else None
    if was is None:
        return f"no whole pass has embedded its images yet (snapshot {latest_snapshot_id})"
    if was != latest_snapshot_id:
        return f"snapshot {latest_snapshot_id} is newer than the last whole pass's ({was})"
    return None


#: the progress file's MEMORY HOLD (CLAUDE.md, "An OOM kill is not relaunched
#: until its cause is known"): a pass a memory kill ended is not started again
#: — by the worker's figures keeper, by `hold figures embed`, or by a chain —
#: until `deploy/release-oom.sh <name>` releases it (`release_memory_hold`)
MEMORY_HOLD = "held_for_memory"


def memory_hold(root: Path, name: str) -> dict[str, Any] | None:
    try:
        got = json.loads(progress_path(root, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    held = got.get(MEMORY_HOLD) if isinstance(got, dict) else None
    return held if isinstance(held, dict) else None


def hold_for_memory(root: Path, name: str, *, code: int, peak: int, how: str, at: str,
                    samples: list[str] | None = None) -> str:
    """Hold the collection's figures passes after a memory kill; returns what
    is said of it."""
    said = (f"held for memory: its figures pass ended ({how}), its process tree at "
            f"{peak / 2 ** 30:.2f} GiB anon at most; not run again until "
            f"`deploy/release-oom.sh {name} --cause TEXT | --diagnostic TEXT`")
    _merge_progress(root, name, {MEMORY_HOLD: {"code": int(code), "peak": int(peak), "at": at,
                                               "says": said, "samples": list(samples or [])}})
    return said


def release_memory_hold(root: Path, name: str, *, cause: str | None = None,
                        diagnostic: str | None = None) -> dict[str, Any] | None:
    """The hold lifted, kept with its release in the collection's
    `state/oom-holds.log` (as `update.release_memory_hold` keeps its own).
    None: none held."""
    import time as _time
    if not (cause or diagnostic):
        raise ValueError("a release says its cause or the diagnostic added")
    held = memory_hold(root, name)
    if held is None:
        return None
    entry = {**held, "pass": "figures", "released": _time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime()),
             **({"cause": cause} if cause else {}), **({"diagnostic": diagnostic} if diagnostic else {})}
    from app.store import collection_files as cf
    log = cf.at(Path(root) / name, "state/oom-holds.log")
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, sort_keys=True) + "\n")
    p = progress_path(root, name)
    got = json.loads(p.read_text(encoding="utf-8"))
    got.pop(MEMORY_HOLD, None)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(got, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)
    return entry


def note_peak(root: Path, name: str, peak: int) -> None:
    """The largest a figures pass's process tree reached, kept: what the next
    pass is admitted at (`child_expected`)."""
    try:
        got = json.loads(progress_path(root, name).read_text(encoding="utf-8"))
        was = int((got or {}).get("child_peak") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        was = 0
    if peak > was:
        _merge_progress(root, name, {"child_peak": int(peak)})


def child_expected(root: Path, name: str, guess: int) -> int:
    """What a figures pass is admitted at: the largest one measured, else
    `guess` (config.FIGURES_CHILD_GUESS_BYTES)."""
    try:
        got = json.loads(progress_path(root, name).read_text(encoding="utf-8"))
        peak = int((got or {}).get("child_peak") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        peak = 0
    return peak or int(guess)


def write_held(root: Path, name: str, *, plates: int, snapshot_id: str, at: float) -> None:
    """The images a snapshot holds (09 §9.4 `figures`: DISTINCT plates), with
    the snapshot and the time that count was true — written by every
    snapshot of a collection whose records carry figures, figures side or
    none (operator, 2026-12-17: "It must be an architectural requirement"),
    so the card shows them without reading the snapshot."""
    _merge_progress(root, name, {"held": {"plates": int(plates), "snapshot_id": str(snapshot_id),
                                          "counted_at": float(at)}})


def plates_of(snap) -> int:
    """The distinct images a snapshot holds: its figures containers' counts."""
    return sum(int(getattr(f, "figures", 0) or 0) for f in (getattr(snap, "figures", None) or ()))


def _merge_progress(root: Path, name: str, update: dict[str, Any]) -> None:
    p = progress_path(root, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        got = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        got = {}
    got = {**(got if isinstance(got, dict) else {}), **update}
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(got, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


def read_progress(root: Path, name: str) -> dict[str, Any] | None:
    """The file as counted: `target` (an int, or None where no pass counted
    yet) beside `held` (a dict, or None where no snapshot counted yet); None
    where neither is."""
    try:
        got = json.loads(progress_path(root, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(got, dict):
        return None
    held = got.get("held")
    held = held if isinstance(held, dict) and isinstance(held.get("plates"), int) else None
    if not isinstance(got.get("target"), int):
        got = {k: v for k, v in got.items() if k not in ("target", "faulted", "counted_at")}
        got["target"] = None
    got["held"] = held
    if got["target"] is None and held is None:
        return None
    return got


# ---- the pass -------------------------------------------------------------

class _Indexes:
    """The containers' indexes, the last INDEX_KEEP kept."""

    def __init__(self) -> None:
        self._kept: OrderedDict[str, dict] = OrderedDict()

    def of(self, path: Path) -> dict:
        key = str(path)
        if key in self._kept:
            self._kept.move_to_end(key)
            return self._kept[key]
        idx = figs_mod.read_index(path)
        self._kept[key] = idx
        while len(self._kept) > INDEX_KEEP:
            self._kept.popitem(last=False)
        return idx



def _stale_and_left_out(got, held) -> tuple[list[str], list[str]]:
    """Of the held rows of a part's books that no figure of the part names:
    `(stale, left_out)` — the second the rows of pictures the plugin's rule
    leaves out (`figures_for`'s `left_out`), the first every other. One
    reading for `build` and `left_out_rows`, so a count and its deletion
    are of the same rows."""
    figs, books = got
    left_out = getattr(got, "left_out", frozenset())
    named = {f.id for f in figs}
    among = held.of_books(books) if isinstance(held, HeldDigest) else held
    stale = [i for i in among if i not in named and book_of(i) in books]
    return [i for i in stale if i not in left_out], [i for i in stale if i in left_out]


def left_out_rows(parts, *, figures_for, held, stop=None) -> tuple[list[str], bool]:
    """THE DELETION'S COUNT, WITHOUT AN ENCODER (operator, 2026-12-26, through
    München: a confirmed deletion tied to the embedding pass "is fucking
    wrong"). The ids of the held rows of pictures past the main one, over
    `parts`, read as `build` reads them; and whether `stop` cut the walk
    short (then the list is not the whole count). Reads only: the records,
    the figure containers' names, the table's held ids."""
    ids: list[str] = []
    for part in parts:
        if stop is not None and stop.is_set():
            return ids, True
        _stale, left = _stale_and_left_out(figures_for(part, held), held)
        ids.extend(left)
    return ids, False


def build(codex, *, parts: Sequence[Any],
          figures_for: Callable[[Any], tuple[list[Figure], set[int]]],
          held: dict[str, Any],
          embed: Callable[[list[Any]], list[list[float]]],
          write: Callable[[list[dict], list[str]], Any],
          drop: Callable[[list[str]], Any],
          kept: Callable[[list[str]], dict[str, list[float]]] | None = None,
          faults: dict[str, dict[str, str]] | None = None,
          before_write: Callable[[], None] | None = None,
          commit: int = COMMIT, threads: int = 1, lanes: int = 1, stop=None,
          log: Callable[[str], None] | None = None, dry_run: bool = False,
          done: dict[str, dict] | None = None,
          on_checkpoint: Callable[[], None] | None = None,
          drop_left_out: bool = False) -> Built:
    """Embed what is missing, part by part (see the module's docstring).

    Everything about this node arrives as a callable, as in
    `vectors_build.build`: `figures_for(part, held)` the part's carried
    figures (placed where `held` lacks them as they are) and its records' book
    ids; `held` {id: (sha256, source hex)} read once from the table;
    `embed(images)` the figure side's vectors; `write(rows, replace)` the rows
    after the ids `replace` names are deleted; `drop(ids)` rows no record
    names; `kept(ids)` the vectors the table holds for them (a moved row);
    `faults` {id: {figure, why}}, updated in place. `lanes` groups are asked
    at once (the figure side's `concurrency`); their answers are written in
    the order the groups were made, each after `before_write`.

    `done` the cursor's parts ({key: {id, figures, faults}}, `read_cursor`):
    a part it shows done is not read; a part that finishes is added to it once
    what it wrote is committed, and `on_checkpoint()` then writes it (never in
    a dry run, which reads the cursor and writes nothing).

    A held row of a figure the plugin's rule leaves out (`figures_for`'s
    `left_out`) is counted, never dropped as stale: a deletion is the
    operator's, with its size (CLAUDE.md RULE 1). `drop_left_out` drops them
    — the CLI asks it only once the count it was confirmed with is the count
    a dry run finds now."""
    from app.engines import embeddings
    from app.vega import tag as vtag
    say = log or (lambda *_a: None)
    rule = rule_of(codex)
    faults = {} if faults is None else faults
    out = Built()
    indexes = _Indexes()
    pending_rows: list[dict] = []
    pending_replace: list[str] = []
    pending_new = 0                                  # rows of the buffer that were embedded
    pending_done: dict[str, dict] = {}               # parts finished, their rows not yet committed
    # THE PASS'S MILESTONES, each with its time (München, 2026-12-24: "have the pass print a
    # line at the gate's verdict and at its first request"): the walk to the first request,
    # and every wait on the gate before a write that took longer than GATE_SAY_S
    import time as _time
    started = _time.monotonic()
    marks = {"asked": False}

    def stamp(what: str) -> None:
        say(f"{_time.strftime('%Y-%m-%dT%H:%M:%SZ', _time.gmtime())} {what} "
            f"({_time.monotonic() - started:.1f} s into the pass)")

    def checkpoint(force: bool = False) -> None:
        """The finished parts into the cursor, where nothing is pending."""
        if done is None or dry_run or not pending_done or pending_rows or pending_replace:
            return
        if not force and len(pending_done) < CURSOR_EVERY:
            return
        done.update(pending_done)
        pending_done.clear()
        if on_checkpoint is not None:
            on_checkpoint()

    def finished(part, figs: list[Figure]) -> None:
        if done is None or dry_run:
            return
        ident = part_identity(part)
        if ident is None:
            return
        kept_faults = [faults[f.id] for f in figs if f.id in faults]
        if any(_container_fault(x) for x in kept_faults):
            return                                   # asked again next pass: not done
        pending_done[part_key(part)] = {"id": ident, "figures": len(figs), "faults": len(kept_faults)}
        checkpoint()

    def prepared(fig: Figure):
        try:
            raw = figs_mod.read_figure(fig.container, fig.sha256, indexes.of(fig.container))
            return describer.prepare_by_rule(raw, rule), None
        except Exception as e:                       # noqa: BLE001 — the figure's fault, said
            return None, f"{type(e).__name__}: {e}"[:300]

    def flush() -> None:
        nonlocal pending_rows, pending_replace, pending_new
        if not pending_rows and not pending_replace:
            return
        write(pending_rows, pending_replace)
        out.written += pending_new
        pending_rows, pending_replace, pending_new = [], [], 0
        checkpoint(force=True)

    pool = ThreadPoolExecutor(max_workers=max(1, int(threads)), thread_name_prefix="figure-prepare")
    asker = ThreadPoolExecutor(max_workers=max(1, int(lanes)), thread_name_prefix="figure-ask")
    inflight: deque = deque()

    def take(figs_ok: list[Figure], answer) -> None:
        nonlocal pending_new
        vectors = answer.result()
        if before_write is not None:
            t = _time.monotonic()
            before_write()
            if _time.monotonic() - t >= GATE_SAY_S:
                stamp(f"the run validated for this write (the gate took {_time.monotonic() - t:.1f} s)")
        for f, v in zip(figs_ok, vectors):
            if f.id in held:
                pending_replace.append(f.id)
                out.replaced += 1
            pending_rows.append(_row(f, v))
            pending_new += 1
            held[f.id] = (f.sha256, source_hex(f.source))
            faults.pop(f.id, None)
        if len(pending_rows) >= commit:
            flush()
    try:
        for part in parts:
            if stop is not None and stop.is_set():
                out.interrupted = True
                break
            out.parts += 1
            if done is not None:
                was = done.get(part_key(part))
                ident = part_identity(part)
                if ident is not None and isinstance(was, dict) and was.get("id") == ident:
                    out.seen += int(was.get("figures", 0))
                    out.skipped_faults += int(was.get("faults", 0))
                    out.from_cursor += 1
                    continue
            got = figures_for(part, held)
            figs, _books = got
            out.seen += len(figs)
            stale, left = _stale_and_left_out(got, held)
            out.left_out += len(left)
            if left and drop_left_out and not dry_run:
                drop(left)
                for i in left:
                    held.pop(i, None)
                out.left_out_dropped += len(left)
            todo: list[Figure] = []
            moves: list[Figure] = []
            for f in figs:
                h = held.get(f.id)
                if current(h, f):
                    continue
                if h is not None and h[0] == f.sha256 and kept is not None:
                    moves.append(f)          # the same bytes: its vector is kept
                    continue
                fault = faults.get(f.id, {})
                if fault.get("figure") == f.sha256 and not _container_fault(fault):
                    out.skipped_faults += 1
                    continue
                todo.append(f)
            # A MISSING CONTAINER IS THE COLLECTION'S DEFECT, NEVER ITS FIGURES' (München, 2026-12-17:
            # the re-created louvre held no figures/, and 36,635 FileNotFoundError were kept as faults
            # that every later pass would skip while the bytes stayed the same). Nothing is faulted:
            # the pass stops and says which container, before a figure of the part is asked
            gone = sorted({str(f.container) for f in todo if not Path(f.container).is_file()})
            if gone and not dry_run:
                flush()                              # what earlier parts answered is kept
            if gone:
                raise CodexError(
                    f"{getattr(part, 'slice', '')}/{getattr(part, 'n', 0):05d}: its records name "
                    f"figures in {gone[0]}" + (f" and {len(gone) - 1} other container(s)" if len(gone) > 1 else "")
                    + ", which this SHARD does not hold — no figure is faulted for a missing container; "
                      "restore or rebuild it, then run this again")
            if dry_run:
                # counted BEFORE leaving the part (München, 2026-12-17: every dry run
                # said "0 would embed", the Louvre's 36,635 and the Met's alike)
                out.dropped += len(stale)
                out.moved += len(moves)
                out.would_embed += len(todo)
                continue
            if stale:
                drop(stale)
                for i in stale:
                    held.pop(i, None)
                out.dropped += len(stale)
            if moves:
                have = kept([f.id for f in moves])
                for f in moves:
                    v = have.get(f.id)
                    if v is None:
                        todo.append(f)       # gone meanwhile: embedded as any other
                        continue
                    pending_replace.append(f.id)
                    pending_rows.append(_row(f, v))
                    held[f.id] = (f.sha256, source_hex(f.source))
                    out.moved += 1
                if len(pending_rows) >= commit:
                    flush()
            if not todo:
                finished(part, figs)
                continue
            say(f"{getattr(part, 'slice', '')}/{getattr(part, 'n', 0):05d}: "
                f"{len(todo)} figure(s) to embed")
            step = max(1, int(threads))
            groups = [todo[i:i + step] for i in range(0, len(todo), step)]
            # THE NEXT GROUP IS PREPARED WHILE THIS ONE IS ASKED (München, 2026-12-17:
            # prepare and request alternated, the card idle ~95 %, the pass at 43 % of its
            # CPUs), and `lanes` groups are asked at once (operator, 2026-12-17, "A").
            # Answers are taken in the order the groups were made, so what is written,
            # and in which order, is the same as asking one group at a time.
            nxt = [pool.submit(prepared, f) for f in groups[0]] if groups else []
            for gi, group in enumerate(groups):
                if stop is not None and stop.is_set():
                    out.interrupted = True
                    for fu in nxt:
                        fu.cancel()
                    break
                ready = [fu.result() for fu in nxt]
                nxt = ([pool.submit(prepared, f) for f in groups[gi + 1]]
                       if gi + 1 < len(groups) else [])
                images, figs_ok = [], []
                for f, (p, why) in zip(group, ready):
                    if p is None:
                        faults[f.id] = {"figure": f.sha256, "why": why}
                        out.faulted += 1
                        out.faults.append(f"{f.id}: {why}")
                        continue
                    images.append(vtag.Image(text="", png=p.encoded))
                    figs_ok.append(f)
                if not images:
                    continue
                if not marks["asked"]:
                    marks["asked"] = True
                    stamp(f"first figure request, after {out.parts} part(s) walked "
                          f"({out.from_cursor} from the cursor)")
                inflight.append((figs_ok, asker.submit(embed, images)))
                while len(inflight) >= max(1, int(lanes)):
                    take(*inflight.popleft())
            while inflight:                          # what was asked is written, a stop included
                take(*inflight.popleft())
            if out.interrupted:
                break
            finished(part, figs)
        flush()
        checkpoint(force=True)
    finally:
        asker.shutdown(wait=True, cancel_futures=True)
        pool.shutdown(wait=True)
    return out


def _row(f: Figure, vector) -> dict[str, Any]:
    from app.engines import embeddings
    return {"id": f.id, "book_id": f.book_id, "seq": f.seq, "figure": f.sha256,
            "chunk": f.chunk, "vector": list(vector), embeddings.SOURCE_COLUMN: _source(f.source)}


def _source(content_hash) -> bytes | None:
    from . import land
    return land._source_bytes(content_hash)
