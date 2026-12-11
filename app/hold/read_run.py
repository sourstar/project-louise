"""A step-sister's READ GATE and READ RUN on this node (stage (c); 03 §3.2
`read-gate`, 09 §9.3 `step_of.method`, app/hold/describer.py).

`gate`: the describer, as the Codex names it, reads the read set (16
figures; app/hold/read_set.py) one at a time, again in reverse, over three
fresh loads and at its slots. Before it, the load in force (VeGa's
`/vega/loads`) must be the Codex's weights and engine, and the served model
file its `config`. The verdict is recorded under the collection's state with
the run and the file it was measured on.

`read`: every carried figure of her source's pinned snapshot, in batches,
each written only under option B's check (describer.read_batch: the file and
the load before and after). It refuses to start unless the recorded gate
PASSED on the load in force and the file served now. A deferred batch stops
the pass; the next pass resumes (a held reading is carried, invariant 2).
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import time
from pathlib import Path
from typing import Any, Callable, Iterator

from . import attribution, collection as col, describer as dsc, read_set, step_create
from .codex import Codex, CodexError

GATE_FILE = "read-gate.json"
#: the figures recorded as faults (describer.read_batch): state, never corpus
ERRORS_FILE = "read-errors.json"
BATCH = 16


def _gate_path(root: Path, name: str) -> Path:
    return Path(root) / name / "state" / GATE_FILE


def errors_path(root: Path, name: str) -> Path:
    return Path(root) / name / "state" / ERRORS_FILE


def status(root: Path, name: str) -> dict[str, Any]:
    """What `hold collection show` says of a step-sister's method run: the
    last read gate, and every figure recorded as a fault, named."""
    try:
        g = json.loads(_gate_path(root, name).read_text(encoding="utf-8"))
        gate_ = {k: g.get(k) for k in ("passed", "run_id", "config", "at", "readings")}
    except (OSError, ValueError):
        gate_ = None
    errs = dsc.read_errors(errors_path(root, name))
    return {"read_gate": gate_, "figure_errors": [dict(v, figure=k) for k, v in sorted(errs.items())]}


def _method(codex: Codex) -> dict[str, Any]:
    if getattr(codex, "step_of", None) is None:
        raise CodexError(f"{codex.collection_id[:23]}… is not a step-sister: it names no method")
    return codex.step_of["method"]


def _check_in_force(m: dict[str, Any], load, served: str) -> None:
    differs = dsc._load_matches(load, m)
    if differs:
        raise CodexError(f"{differs}: her method is not what this node runs now; nothing is read")
    if served != m["config"]:
        raise CodexError(f"the describer's model file is {served}, not the Codex's {m['config']}: "
                         f"nothing is read")


def check_fields(m: dict[str, Any]) -> dict[str, Any] | None:
    """The record fields the method's attribution check reads, or None."""
    c = m.get("check")
    return c.get("fields") if isinstance(c, dict) else None


def _never() -> bool:
    return False


def gate(root: Path, name: str, *, server: str, model: str, vega_url: str, get=None, post=None,
         reload: Callable[[], None] | None = None, stream=None) -> dict[str, Any]:
    """Run the read gate and record its verdict (passed or not)."""
    codex = col.read(root, name)
    m = _method(codex)
    load = step_create.load_in_force(server, model, vega_url, get=get)
    config = dsc.served_digest(server, model, get=get)()
    _check_in_force(m, load, config)
    figs = [(sha, dsc.prepare(data, max_side=int(m["input"]["max_side"]), format=m["input"]["format"]))
            for sha, data in read_set.load(m["set"])]
    if reload is None:
        from app import model_load

        def reload() -> None:
            model_load.unload(server, model)
    describer = dsc.Describer(server, model, m, post=post, stream=stream)
    # STREAMED, as the read stage reads (its R1 closes a figure's stream for a
    # question): the gate measures that mode, and one unstreamed reading of the
    # first figure is held to the same bytes (`read_gate`'s `unstreamed`)
    verdict = dsc.read_gate(figs, lambda p: describer.read_stream(p, _never), reload,
                            slots=step_create.slots_of(m["engine"]), unstreamed=describer.read)
    after = step_create.load_in_force(server, model, vega_url, get=get)
    if after.run_id != load.run_id:
        raise CodexError("the describer's load changed during the gate (another run answered "
                         "after the reloads): the gate measured nothing that can be held to")
    body = {"run_id": load.run_id, "config": config, "set": m["set"],
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())} | verdict.as_dict()
    p = _gate_path(root, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(body, sort_keys=True, indent=1), encoding="utf-8")
    tmp.replace(p)
    return body


def gate_record(root: Path, name: str) -> dict[str, Any] | None:
    """The last read gate's record, or None."""
    try:
        g = json.loads(_gate_path(root, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return g if isinstance(g, dict) else None


def gate_passed(root: Path, name: str, run_id: str, config: str, *, stream: bool = False) -> bool:
    """The recorded gate PASSED on this load and this file — and, with
    `stream`, measured the streamed mode the read stage reads in."""
    g = gate_record(root, name)
    if g is None:
        return False
    return (bool(g.get("passed")) and g.get("run_id") == run_id and g.get("config") == config
            and (not stream or g.get("stream") is True))


def source_figures(root: Path, source_name: str, snapshot_id: str,
                   fields: dict[str, Any] | None = None,
                   slices: tuple[str, ...] | None = None,
                   only: frozenset[str] | None = None) -> Iterator[dsc.Figure]:
    """Every carried figure of the source snapshot's records, once per
    (record, figure) — `figures` lists appearances (09 §9.5) — in part order;
    with `fields` (`step_of.method.check.fields`), the record's maker and date
    each figure's check reads; each with HER SLICE where the source plugin
    names one (`read_slices`: the Met's view, department and photo; the
    operator, 2026-11-30). `slices`: only the figures in them
    (`slice_scope.is_held`: a slice or under one), None for all. `only`:
    the figures of these records alone (`only_uids`), None for all."""
    from . import figures as figs_mod
    for at in walk_figures(root, source_name, snapshot_id, fields=fields, slices=slices, only=only):
        if at.url:
            # ORIGIN-ONLY (docs/notes/origin-only-content.md §6): the picture
            # this node fetched, read verified against its sha256; one not
            # fetched yet is the read stage's to wait for, not the hand run's
            if at.state != "held":
                continue
            from app.rage import origin_figures as of
            yield dsc.Figure(at.uid, at.content_hash, snapshot_id, at.figure,
                             (lambda r=Path(root), n=source_name, h=at.figure: of.read(r, n, h)),
                             at.fields, slice=at.slice)
            continue
        yield dsc.Figure(at.uid, at.content_hash, snapshot_id, at.figure,
                         (lambda c=at.container, h=at.figure: figs_mod.read_figure(c, h)),
                         at.fields, slice=at.slice)


class At:
    """One figure of the walk, and where it is (`walk_figures`)."""
    __slots__ = ("part", "uid", "content_hash", "figure", "container", "fields", "slice", "label", "url",
                 "origin_hash", "state")

    def __init__(self, part: tuple[str, int], uid: str, content_hash: str, figure: str,
                 container: Path, fields: tuple = (), slice: str = "", label: str | None = None,
                 url: str = "", origin_hash: str | None = None, state: str = "held") -> None:
        self.part = part
        self.uid = uid
        self.content_hash = content_hash
        self.figure = figure
        self.container = container
        #: the record values the method's check reads (`describer.Figure.fields`)
        self.fields = fields
        #: her slice for this figure (`describer.Figure.slice`), "" where none
        self.slice = slice
        #: the record's department, as it states it (the grow dialog's label)
        self.label = label
        #: ORIGIN-ONLY: the picture's URL at the origin — its identity before
        #: this node fetched it (`figure` is "" until then; `container` is
        #: the ledger); "" for a carried figure
        self.url = url
        #: ORIGIN-ONLY: the record's `origin_hash`, what the picture is judged
        #: against (`origin_figures.Reader.state`), and its state under it:
        #: "held", "wanted" (not fetched under it yet) or "refused"
        self.origin_hash = origin_hash
        self.state = state

    def key(self) -> str:
        """What names this figure within its record: its URL where its
        pictures are origin-only (its sha256 is unknown until fetched), its
        sha256 otherwise."""
        return self.url or self.figure

    def position(self) -> dict[str, Any]:
        """The cursor that names this figure (read-progress.json `cursor`)."""
        out = {"part": [self.part[0], self.part[1]], "uid": self.uid, "figure": self.figure}
        if self.url:
            out["url"] = self.url
        return out


def _snapshot_parts(root: Path, source_name: str, snapshot_id: str):
    """The source snapshot's record parts, its shard directory, and the
    plugin's `renditions` and `read_slices` (None where it has none)."""
    from app.collections import PLUGIN_REGISTRY
    from . import seed
    snap = seed.latest_snapshot(root, source_name, snapshot_id)
    d = col.shard_dir_of(Path(root), source_name)
    plugin = PLUGIN_REGISTRY.get(getattr(col.read(root, source_name), "plugin", None))
    return (list(snap.shards), d, *_hooks(plugin))


def _hooks(plugin) -> tuple:
    """The plugin's `renditions` and `read_slices`, None where it has none."""
    renditions = getattr(plugin, "renditions", None)
    sliced = getattr(plugin, "read_slices", None)
    return (renditions if callable(renditions) else None), (sliced if callable(sliced) else None)


def _walk_part(d: Path, s, renditions, sliced, fields: dict[str, Any] | None,
               slices: tuple[str, ...] | None, skip_uid: str | None = None,
               skip_figure: str | None = None, only: set[str] | None = None) -> Iterator[At]:
    """One record part's figures, in its order, after the cursor's figure
    where `skip_uid` names one. A figure that is a smaller size of another
    (the Met's primaryImageSmall) is read once, whole: the plugin says which
    (its `renditions`). A source plugin that names no slices offers nothing
    to choose: every figure is walked, whatever her file says."""
    from app import slice_scope
    from app.pack import records
    from . import figures as figs_mod, shard as shard_mod
    container = d / shard_mod.figures_path(s.slice, s.n)
    for rec in records.iter_records(d / s.path):
        if skip_uid is not None and rec["uid"] != skip_uid:
            continue
        if only is not None:
            if rec["uid"] not in only:
                continue
            only.discard(rec["uid"])
        passed = skip_uid is None
        skip_uid = None
        seen: set[str] = set()
        smaller = renditions(rec) if renditions is not None else set()
        where = sliced(rec) if sliced is not None else {}
        label = str((rec.get("extra") or {}).get("department") or "").strip() or None
        for f in rec.get("figures") or []:
            sha = figs_mod.bare(f["hash"])
            if not f.get("carried") or sha in seen or f.get("seq") in smaller:
                continue
            seen.add(sha)
            if not passed:
                passed = sha == skip_figure
                continue
            her = where.get(f.get("seq"), "") if sliced is not None else ""
            if slices is not None and sliced is not None and not slice_scope.is_held(her, slices):
                continue
            yield At((s.slice, s.n), rec["uid"], rec["content_hash"], sha, container,
                     attribution.as_fields(attribution.of_record(rec, fields)) if fields else (),
                     her, label)
    if skip_uid is not None:
        # the cursor's record is not in its part (never, for one snapshot's
        # immutable part): the part is walked whole, nothing is left out
        yield from _walk_part(d, s, renditions, sliced, fields, slices, only=only)


def _origin_source(root: Path, source_name: str):
    """The source (its name, Codex and plugin) where its pictures are ORIGIN-ONLY (RAGE decides:
    app/rage/origin_only.py), else None."""
    from app.collections import PLUGIN_REGISTRY
    from app.rage import origin_only
    codex = col.read(root, source_name)
    if not origin_only.from_origin(codex):
        return None
    from types import SimpleNamespace
    return SimpleNamespace(name=source_name, codex=codex, plugin=PLUGIN_REGISTRY.get(codex.plugin))


def _walk_part_origin(d: Path, s, source, ledger, ledger_path: Path, fields: dict[str, Any] | None,
                      skip_uid: str | None = None, skip_url: str | None = None,
                      only: set[str] | None = None) -> Iterator[At]:
    """`_walk_part` for an ORIGIN-ONLY source (docs/notes/origin-only-content.md
    §6; Architecture's D2, 2026-12-11): the record's ADMITTED pictures, its
    full images (a thumbnail is the same picture in another size), held or
    not fetched yet — through THE resolution (`figures_of`), on the walk's
    one ledger connection. A picture never admitted (ADAGP and the like) is
    never walked: it will never be held. Each walked picture carries its
    state under the record's CURRENT `origin_hash` (`Reader.state`, the one
    predicate the fetch asks too: B4 on #1327): a row of an older notice is
    "wanted", never read; one refused under it is "refused", counted and
    never waited for (B3)."""
    from app.pack import records
    from app.rage import origin_figures as of
    for rec in records.iter_records(d / s.path):
        if skip_uid is not None and rec["uid"] != skip_uid:
            continue
        if only is not None:
            if rec["uid"] not in only:
                continue
            only.discard(rec["uid"])
        passed = skip_uid is None
        skip_uid = None
        flds = attribution.as_fields(attribution.of_record(rec, fields)) if fields else ()
        oh = rec.get("origin_hash")
        for f in of.figures_of(source, rec, plugin=source.plugin, ledger=ledger):
            if f.state == "not-admitted" or f.role == "thumbnail":
                continue
            if not passed:
                passed = f.url == skip_url
                continue
            # judged against the record's CURRENT notice, by the one predicate
            # the fetch asks too (B4 on #1327): a row of an older notice is
            # "wanted", never read; one refused under it is counted, never waited for (B3)
            state, row = ledger.state(f.url, oh)
            yield At((s.slice, s.n), rec["uid"], rec["content_hash"],
                     row.sha256 if state == "held" else "", ledger_path, flds, "", None,
                     url=f.url or "", origin_hash=oh, state=state)
    if skip_uid is not None:
        yield from _walk_part_origin(d, s, source, ledger, ledger_path, fields, only=only)


def walk_figures(root: Path, source_name: str, snapshot_id: str,
                 after: dict[str, Any] | None = None,
                 fields: dict[str, Any] | None = None,
                 slices: tuple[str, ...] | None = None,
                 only: frozenset[str] | None = None) -> Iterator[At]:
    """`source_figures`'s walk, resumable: with `after` (a cursor, `At.position`)
    it starts at the figure after that one — the records of its part before it
    are read and skipped, never the parts before (docs/notes/step-read-stage.md
    §4: a turn costs the figures it reads, never the corpus). A cursor whose
    part this snapshot does not name starts the walk from its beginning.
    `slices`: only the figures in her held slices, None for all. `only`:
    only the figures of these record uids; the walk stops once each is met
    (one record per uid in a snapshot), so a short list costs the parts up
    to its last record, never more."""
    shards, d, renditions, sliced = _snapshot_parts(root, source_name, snapshot_id)
    left = set(only) if only is not None else None
    start, skip_uid, skip_figure = 0, None, None
    origin = _origin_source(root, source_name)
    if after:
        part = tuple(after.get("part") or ())
        found = [i for i, s in enumerate(shards) if (s.slice, s.n) == part]
        if found:
            start, skip_uid = found[0], after.get("uid")
            skip_figure = after.get("url") if origin is not None else after.get("figure")
    if origin is not None:
        from app.rage import origin_figures as of
        ledger_path = of.store_dir(Path(root), source_name) / of.LEDGER
        with of.Reader(Path(root), source_name) as ledger:
            for i, s in enumerate(shards[start:]):
                if left is not None and not left:
                    return
                yield from _walk_part_origin(d, s, origin, ledger, ledger_path, fields,
                                             skip_uid if i == 0 else None, skip_figure if i == 0 else None,
                                             left)
        return
    for i, s in enumerate(shards[start:]):
        if left is not None and not left:
            return
        yield from _walk_part(d, s, renditions, sliced, fields, slices,
                              skip_uid if i == 0 else None, skip_figure if i == 0 else None, left)


# --------------------------------------------------------------------------
# what she may hold: her slices, counted, for the grow dialog

SLICES_FILE = "read-slices.json"


def slices_path(root: Path, name: str) -> Path:
    return Path(root) / name / "state" / SLICES_FILE


def _count_part(shard_dir: str, plugin_name: str | None, part_slice: str, n: int,
                path: str) -> dict[str, dict[str, Any]]:
    """One record part's figures, counted per slice (`count_slices`' task: a
    module-level function, the plugin resolved HERE, in the child)."""
    from types import SimpleNamespace
    from app.collections import PLUGIN_REGISTRY
    renditions, sliced = _hooks(PLUGIN_REGISTRY.get(plugin_name or ""))
    out: dict[str, dict[str, Any]] = {}
    for at in _walk_part(Path(shard_dir), SimpleNamespace(slice=part_slice, n=n, path=path),
                         renditions, sliced, None, None):
        row = out.setdefault(at.slice or "all", {"figures": 0, "records": 0, "label": None})
        row["figures"] += 1
        # a record is counted once, in the slice of its first photo
        row["records"] += at.slice.endswith("/photo=first")
        if row["label"] is None:
            row["label"] = at.label
    return out


def count_slices(root: Path, name: str) -> dict[str, Any]:
    """HER SLICES IN HER SOURCE'S NEWEST SNAPSHOT, counted: per slice the
    figures and records it holds, and the department as the source records
    state it (the label the grow dialog shows). One pass over the source's
    record parts IN PROCESSES (`parallel.each_part_unordered`: a pool made
    for the pass, the node's cores, the OOM hold; CLAUDE.md, multi-threading
    is a must — threads parsing records hold the GIL, one core, and stall the
    web process; Architecture's B3, 2026-12-07). Written to
    `read-slices.json` (state, never corpus: made again from the snapshot)
    and returned."""
    from app import parallel
    from . import seed
    codex = col.read(root, name)
    so = codex.step_of
    source = col.name_of(root, so["collection_id"])
    ids = seed.snapshot_ids(root, source)
    snapshot = ids[-1] if ids else so["snapshot"]
    parts, d, _r, _s = _snapshot_parts(root, source, snapshot)
    plugin_name = getattr(col.read(root, source), "plugin", None)
    tasks = [(str(d), plugin_name, s.slice, s.n, str(s.path)) for s in parts]
    total: dict[str, dict[str, Any]] = {}
    for _i, got in parallel.each_part_unordered(_count_part, tasks):
        for k, v in got.items():
            row = total.setdefault(k, {"figures": 0, "records": 0, "label": v["label"]})
            row["figures"] += v["figures"]
            row["records"] += v["records"]
            row["label"] = row["label"] or v["label"]
    body = {"source": source, "snapshot": snapshot,
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "slices": dict(sorted(total.items()))}
    dsc._write(slices_path(root, name), json.dumps(body, sort_keys=True, indent=1).encode("utf-8"))
    return body


def counted_slices(root: Path, name: str) -> dict[str, Any] | None:
    """The last `count_slices`, or None where none was made."""
    try:
        return json.loads(slices_path(root, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def grow_options(counted: dict[str, Any] | None) -> list[dict[str, Any]]:
    """THE GROW DIALOG'S CHOICES (the operator, 2026-11-30): the objects on
    view, one photo each or all of them; then the objects not on view, by
    department, the same two ways. Each `{name, label, figures, records}`,
    `name` the slice she holds for it ("all photos" is the slice above
    "first", so it holds both). Departments as her source's records state
    them, in its order of size; none counted yet: only the on-view pair."""
    rows = (counted or {}).get("slices") or {}

    def total(prefix: str) -> tuple[int | None, int | None]:
        hit = [v for k, v in rows.items() if k == prefix or k.startswith(prefix + "/")]
        if not hit:
            return (None, None) if not rows else (0, 0)
        return sum(v["figures"] for v in hit), sum(v["records"] for v in hit)

    out: list[dict[str, Any]] = []

    def pair(base: str, what: str) -> None:
        f1, r1 = total(base + "/photo=first")
        fa, _ = total(base)
        out.append({"name": base + "/photo=first", "label": f"{what} — 1 photo each",
                    "figures": f1, "records": r1})
        out.append({"name": base, "label": f"{what} — all photos", "figures": fa, "records": r1})

    pair("view=on", "On view")
    depts: dict[str, dict[str, Any]] = {}
    for k, v in rows.items():
        if k.startswith("view=off/department="):
            base = k.rsplit("/photo=", 1)[0]
            dep = depts.setdefault(base, {"label": v.get("label"), "figures": 0})
            dep["figures"] += v["figures"]
            dep["label"] = dep["label"] or v.get("label")
    for base, dep in sorted(depts.items(), key=lambda kv: (-kv[1]["figures"], kv[0])):
        label = dep["label"] or base.split("department=", 1)[1].replace("_", " ")
        pair(base, f"Not on view: {label}")
    return out


PROGRESS_FILE = "read-progress.json"
LOCK_FILE = "read.lock"


class ReadBusy(CodexError):
    """Another reader holds her: the worker's read stage, or a hand read."""


@contextlib.contextmanager
def read_lock(root: Path, name: str):
    """ONE READER OF A STEP-SISTER AT A TIME: the worker's read stage
    (app/hold/read_stage.py) and `hold collection read` each write her
    readings, her cursor and her progress. STANDARD: flock(2), an advisory lock
    the kernel releases with the process — a reader killed holds nothing."""
    p = Path(root) / name / "state" / LOCK_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    f = open(p, "a+")
    try:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise ReadBusy(f"another reader holds {name} now (the worker's read stage, or "
                           f"`louise hold collection read`): `louise node pause {name}` stops the "
                           f"stage") from e
        yield
    finally:
        f.close()


class SlicesUnreadable(CodexError):
    """Her collection file could not be read: what she holds is unknown, so
    nothing is read and no pass begins (Architecture's B1, 2026-12-07)."""


def held_slices(name: str) -> tuple[str, ...] | None:
    """Her slices as her collection file holds them (07 §7.8 `slices`;
    `collections.by_name`, THE resolution): None for every slice — the file
    says "all" or nothing, or no file names her (a corpus read by hand) —
    else the list (empty: a new step-sister, nothing grown yet). HER file's
    fault, or a load that fails, RAISES `SlicesUnreadable`: never "every
    slice" (days of GPU) and never "none" by mistake."""
    from app import collections as collections_mod
    try:
        c = collections_mod.by_name(name)
    except Exception as e:   # noqa: BLE001 — her file, or the load itself: said, never guessed
        raise SlicesUnreadable(f"{name}'s collection file could not be read: {e}") from e
    got = getattr(c, "slices", None) if c is not None else None
    if got is None or got == "all":
        return None
    return tuple(got)


def _say_slices(s) -> str:
    return "every slice" if s == "all" else (", ".join(s) if s else "no slice")


def only_uids(text: str, source_id: str) -> frozenset[str]:
    """`--only FILE`'s records: one a line, a uid (`met:436535`) or the bare
    native id (`436535`, read as `<source_id>:436535`); blank lines and `#`
    comments skipped. An empty list is refused: it would read nothing and
    say it had."""
    out = set()
    for line in text.splitlines():
        w = line.split("#", 1)[0].strip()
        if w:
            out.add(w if ":" in w else f"{source_id}:{w}")
    if not out:
        raise CodexError("the --only list names no record")
    return frozenset(out)


def only_list(root: Path, name: str, text: str) -> frozenset[str]:
    """`only_uids` for her source: its plugin's `source_id` names a bare id's
    records (the Met's `met`)."""
    from app.collections import PLUGIN_REGISTRY
    source = col.name_of(root, col.read(root, name).step_of["collection_id"])
    plugin_name = getattr(col.read(root, source), "plugin", None)
    plugin = PLUGIN_REGISTRY.get(plugin_name)
    return only_uids(text, str(getattr(plugin, "source_id", None) or plugin_name))


def progress_path(root: Path, name: str) -> Path:
    return Path(root) / name / "state" / PROGRESS_FILE


def progress(root: Path, name: str) -> dict[str, Any] | None:
    """The last read pass: the source snapshot it read and whether it read it
    WHOLE (every figure read, unread or a recorded error)."""
    try:
        return json.loads(progress_path(root, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def ready_to_snapshot(root: Path, name: str) -> tuple[bool, str]:
    """THE COMPLETENESS GATE (derived-reading-amendment.md §5): her snapshot is
    built only from a pass that read her source's snapshot whole — never a
    partial reading presented as whole. (ready, said in plain words)."""
    p = progress(root, name)
    if p is None:
        return False, f"{name} has read no source snapshot yet (her read stage, in the worker)"
    try:
        now = held_slices(name)
    except SlicesUnreadable as e:
        return False, str(e)
    want = "all" if now is None else sorted(now)
    if p.get("slices", "all") != want:
        return False, (f"{name}'s last pass read {_say_slices(p.get('slices', 'all'))}; she holds "
                       f"{_say_slices(want)} now: the next pass reads what was added")
    if not p.get("complete") and p.get("by") == "stage":
        # the stage's pass lasts until it is whole or her source's next
        # snapshot begins another: what it waits for is its `why`
        return False, (f"{name} is reading {p.get('source')} {p.get('snapshot')} (her read stage)"
                       + (f": {p['why']}" if p.get("why") else ""))
    if not p.get("complete"):
        return False, (f"{name}'s last pass over {p.get('source')} {p.get('snapshot')} did not finish: "
                       f"{p.get('deferred', 0):,} deferred, {p.get('waiting', 0):,} figures not held yet"
                       + (f" ({p['why']})" if p.get("why") else ""))
    return True, f"{name} read {p.get('source')} {p.get('snapshot')} whole"


def prune(corpus_root: Path, keep: set[int]) -> int:
    """Remove every reading (and its plate) whose (uid, figure) is not in the
    source snapshot read whole: her next snapshot tombstones it, as her source
    did (an origin that replaces in place, invariant 11). The count removed."""
    from app.plugins.step import source as step_source
    root = Path(corpus_root) / step_source.READINGS
    gone = 0
    if not root.is_dir():
        return 0
    for f in sorted(root.glob("*/*.json")):
        stem = f.name.removesuffix(".json")
        if stem.isdigit() and int(stem) not in keep:
            f.unlink()
            f.with_suffix(".png").unlink(missing_ok=True)
            gone += 1
    return gone


def read(root: Path, name: str, *, corpus_root: Path, server: str, model: str, vega_url: str,
         batch: int = BATCH, get=None, post=None, limit: int | None = None,
         snapshot: str | None = None, slices: tuple[str, ...] | None | str = "file",
         only: frozenset[str] | None = None) -> dict[str, Any]:
    """One read pass over her source's snapshot (`snapshot`, else the source's
    NEWEST: the cascade's): batches until it is read or a batch defers. A pass
    that reads it WHOLE prunes the readings it no longer holds and says so in
    `read-progress.json`, the completeness gate's. Returns the counts and,
    where it stopped early, why.

    WHAT IT READS is her collection file's `slices` (`held_slices`; the grow
    dialog's choices, the operator, 2026-11-30): "whole" is whole WITHIN
    them, and the progress names them, so the completeness gate opens only
    for a pass over the slices held now.

    `only` (`hold collection read N --only FILE`, the campaign objects
    first; operator, 2026-12-08): the figures of these records alone, under
    the same gate and checks, WHATEVER her slices (a new step-sister holds
    none until she is grown, and the list is the operator's own). Such a pass is never whole
    and is not a pass over her source: it writes no progress and prunes
    nothing, so the stage's pass and the completeness gate are as they were;
    the stage then carries what it read (the same key)."""
    with read_lock(root, name):
        return _read(root, name, corpus_root=corpus_root, server=server, model=model,
                     vega_url=vega_url, batch=batch, get=get, post=post, limit=limit,
                     snapshot=snapshot, slices=slices, only=only)


def _read(root: Path, name: str, *, corpus_root: Path, server: str, model: str, vega_url: str,
          batch: int, get, post, limit: int | None, snapshot: str | None,
          slices: tuple[str, ...] | None | str,
          only: frozenset[str] | None = None) -> dict[str, Any]:
    from app.plugins.step import source as step_source
    from . import seed
    codex = col.read(root, name)
    m = _method(codex)
    so = codex.step_of
    load = step_create.load_in_force(server, model, vega_url, get=get)
    digest = dsc.served_digest(server, model, get=get)
    config = digest()
    _check_in_force(m, load, config)
    if not gate_passed(root, name, load.run_id, config):
        raise CodexError(f"{name}: no passing read gate on the load in force ({load.run_id[:23]}…) "
                         f"and the file served now: run `hold collection read {name} --gate` first")
    source = col.name_of(root, so["collection_id"])
    if snapshot is None:
        ids = seed.snapshot_ids(root, source)
        snapshot = ids[-1] if ids else so["snapshot"]
    if only is not None:
        slices = None
    elif slices == "file":
        slices = held_slices(name)
    describer = dsc.Describer(server, model, m, post=post)
    total = dsc.BatchResult()
    pending: list[dsc.Figure] = []

    def flush() -> bool:
        r = dsc.read_batch(corpus_root, pending, describer, pin=m["config"], config_digest=digest,
                           load_of=lambda: step_create.load_in_force(server, model, vega_url, get=get),
                           errors_path=errors_path(root, name))
        total.written += r.written
        total.carried += r.carried
        total.deferred += r.deferred
        total.waiting += r.waiting
        total.errors += r.errors
        total.why = r.why or total.why
        pending.clear()
        return r.deferred == 0

    seen = 0
    keep: set[int] = set()
    whole = True
    walk = (source_figures(root, source, snapshot, check_fields(m), slices) if only is None
            else source_figures(root, source, snapshot, check_fields(m), slices, only=only))
    met: set[str] = set()
    for f in walk:
        if limit is not None and seen >= limit:
            whole = False
            break
        seen += 1
        met.add(f.source_uid)
        pending.append(f)
        if len(pending) >= batch and not flush():
            whole = False
            break
    if pending:
        whole = flush() and whole
    if only is not None:
        # a listed record this pass read no figure of — not in the snapshot,
        # no figure, or not reached (a deferral, `--limit`) — is NAMED: a list
        # read short must not read as read
        return {"written": total.written, "carried": total.carried, "deferred": total.deferred,
                "waiting": total.waiting, "errors": total.errors, "removed": 0, "why": total.why,
                "listed": len(only), "unread": sorted(only - met)}
    complete = whole and total.deferred == 0 and total.waiting == 0
    # SLICES LIMIT WHAT IS READ, NEVER WHAT IS KEPT (Architecture's B2,
    # 2026-12-07): `keep` is every figure of the source snapshot, so prune
    # removes only what the source itself dropped; a reading of a slice no
    # longer held stays (its deletion is the operator's, with its size)
    if complete:
        keep = {step_source.native_id(f.source_uid, f.figure_sha256)
                for f in source_figures(root, source, snapshot)}
    removed = prune(corpus_root, keep) if complete else 0
    out = {"written": total.written, "carried": total.carried, "deferred": total.deferred,
           "waiting": total.waiting, "errors": total.errors, "removed": removed, "why": total.why}
    # written whole and durably, as a reading is (describer._write: write,
    # fsync, rename): the completeness gate reads it
    dsc._write(progress_path(root, name), json.dumps(
        {"source": source, "snapshot": snapshot, "complete": complete,
         "slices": "all" if slices is None else sorted(slices),
         "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **out},
        sort_keys=True, indent=1).encode("utf-8"))
    return out
