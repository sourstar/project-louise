"""A step-sister's READ PASS on this node (02 §2.7, app/hold/describer.py;
docs/notes/step-sister-authors-amendment.md §2–§3, the operator, 2026-12-06).

`read` (`louise hold collection read <name>`, by hand; the worker's read stage,
app/hold/read_stage.py, walks the same figures a few at a time): every carried
figure of her source's snapshot, in batches, each description written with
its AUTHOR's two tags (`extra.method`, app/plugins/step/source.py), taken from
the describer as it runs now (`method_in_force`): its label, the name of the
weights file its model file loads (`step_create.describer_label`), and the
LOAD IN FORCE as VeGa states it (`/vega/loads`, its weights digest, the
projector a member), read again before and after each batch
(`describer.read_batch`), with the platform prompt's sha256. A deferred batch
stops the pass; the next pass resumes (a held description is carried,
invariant 2).

THE READ GATE IS GONE, and with it the model-file pin (derived-reading-
amendment.md §4, §8–9): "The embeddings are numerically measurable and only
on those the gating shall be made" (the operator, 2026-12-06). Her gate is her
embedder's, as any collection's (invariant 12). A new describer adds its
descriptions beside the old one's, which stay.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import time
from pathlib import Path
from typing import Any, Iterator

from . import collection as col, describer as dsc, step_create
from .codex import Codex, CodexError

#: the figures recorded as faults (describer.read_batch): state, never corpus
ERRORS_FILE = "read-errors.json"
BATCH = 16


def errors_path(root: Path, name: str) -> Path:
    return Path(root) / name / "state" / ERRORS_FILE


def status(root: Path, name: str) -> dict[str, Any]:
    """What `hold collection show` says of a step-sister's read pass: every
    figure recorded as a fault, named."""
    errs = dsc.read_errors(errors_path(root, name))
    return {"figure_errors": [dict(v, figure=k) for k, v in sorted(errs.items())]}


def source_of(codex: Codex) -> str:
    """Her source's `collection_id` (`step_of`); refused for any other Codex."""
    if getattr(codex, "step_of", None) is None:
        raise CodexError(f"{codex.collection_id[:23]}… is not a step-sister: it names no source")
    return codex.step_of["collection_id"]


def tags_of(load: Any, label: str, settings: dict[str, Any]) -> dict[str, Any]:
    """A model-made description's two tags (09 §9.5 `extra.method`): the
    describer's label, the load's weights digest (the projector a member) and
    the sha256 of the prompt it is asked with."""
    from app.plugins.step import source as step_source
    try:
        return step_source.model_method(label, load.weights, settings["prompt"])
    except ValueError as e:
        raise CodexError(f"the describer's load names no weights digest a description can carry: {e}") from e


def method_in_force(server: str, model: str, vega_url: str, *, settings: dict[str, Any],
                    get=None, post=None) -> tuple[dict[str, Any], Any]:
    """The author a description read now is written under, and the load it
    was read from: the load in force (`step_create.load_in_force`, which wakes
    the describer once where VeGa names none) and the model file's label."""
    load = step_create.load_in_force(server, model, vega_url, get=get, post=post)
    return tags_of(load, step_create.describer_label(server, model, get=get), settings), load


def source_figures(root: Path, source_name: str, snapshot_id: str) -> Iterator[dsc.Figure]:
    """Every carried figure of the source snapshot's records, once per
    (record, figure) — `figures` lists appearances (09 §9.5) — in part order."""
    from . import figures as figs_mod
    for at in walk_figures(root, source_name, snapshot_id):
        yield dsc.Figure(at.uid, at.content_hash, snapshot_id, at.figure,
                         (lambda c=at.container, h=at.figure: figs_mod.read_figure(c, h)))


class At:
    """One figure of the walk, and where it is (`walk_figures`)."""
    __slots__ = ("part", "uid", "content_hash", "figure", "container")

    def __init__(self, part: tuple[str, int], uid: str, content_hash: str, figure: str,
                 container: Path) -> None:
        self.part = part
        self.uid = uid
        self.content_hash = content_hash
        self.figure = figure
        self.container = container

    def position(self) -> dict[str, Any]:
        """The cursor that names this figure (read-progress.json `cursor`)."""
        return {"part": [self.part[0], self.part[1]], "uid": self.uid, "figure": self.figure}


def walk_figures(root: Path, source_name: str, snapshot_id: str,
                 after: dict[str, Any] | None = None) -> Iterator[At]:
    """`source_figures`'s walk, resumable: with `after` (a cursor, `At.position`)
    it starts at the figure after that one — the records of its part before it
    are read and skipped, never the parts before (docs/notes/step-read-stage.md
    §4: a turn costs the figures it reads, never the corpus). A cursor whose
    part this snapshot does not name starts the walk from its beginning."""
    from app.pack import records
    from . import figures as figs_mod, seed, shard as shard_mod
    snap = seed.latest_snapshot(root, source_name, snapshot_id)
    d = col.shard_dir_of(Path(root), source_name)
    # a figure that is a smaller size of another (the Met's primaryImageSmall)
    # is read once, whole: the plugin says which (its `renditions`)
    from app.collections import PLUGIN_REGISTRY
    plugin = PLUGIN_REGISTRY.get(getattr(col.read(root, source_name), "plugin", None))
    renditions = getattr(plugin, "renditions", None)
    shards = list(snap.shards)
    start, skip_uid, skip_figure = 0, None, None
    if after:
        part = tuple(after.get("part") or ())
        found = [i for i, s in enumerate(shards) if (s.slice, s.n) == part]
        if found:
            start, skip_uid, skip_figure = found[0], after.get("uid"), after.get("figure")

    def part(s, skip_uid, skip_figure) -> Iterator[At]:
        container = d / shard_mod.figures_path(s.slice, s.n)
        for rec in records.iter_records(d / s.path):
            if skip_uid is not None and rec["uid"] != skip_uid:
                continue
            passed = skip_uid is None
            skip_uid = None
            seen: set[str] = set()
            smaller = renditions(rec) if callable(renditions) else set()
            for f in rec.get("figures") or []:
                sha = figs_mod.bare(f["hash"])
                if not f.get("carried") or sha in seen or f.get("seq") in smaller:
                    continue
                seen.add(sha)
                if not passed:
                    passed = sha == skip_figure
                    continue
                yield At((s.slice, s.n), rec["uid"], rec["content_hash"], sha, container)
        if skip_uid is not None:
            # the cursor's record is not in its part (never, for one snapshot's
            # immutable part): the part is walked whole, nothing is left out
            yield from part(s, None, None)

    for i, s in enumerate(shards[start:]):
        yield from part(s, skip_uid if i == 0 else None, skip_figure)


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


def prune(corpus_root: Path, keep: set[tuple[str, str]]) -> int:
    """Remove every description, BY ANY AUTHOR (and its plate), whose (source
    uid, figure sha256) is not in the source snapshot read whole: her next
    snapshot tombstones it, as her source did (an origin that replaces in
    place, invariant 11). A figure still held keeps every author's
    description. Each reading file is read once — a whole pass's end, never a
    round's cost; one that does not read is left as it is (its build says
    why). The count removed."""
    from app.plugins.step import source as step_source
    root = Path(corpus_root) / step_source.READINGS
    gone = 0
    if not root.is_dir():
        return 0
    for f in sorted(root.glob("*/*.json")):
        if not f.name.removesuffix(".json").isdigit():
            continue
        try:
            r = json.loads(f.read_bytes())
            at = ((r.get("source") or {}).get("uid"), r.get("figure_sha256"))
        except (OSError, ValueError, AttributeError):
            continue
        if at not in keep:
            f.unlink()
            f.with_suffix(".png").unlink(missing_ok=True)
            gone += 1
    return gone


def read(root: Path, name: str, *, corpus_root: Path, server: str, model: str, vega_url: str,
         batch: int = BATCH, get=None, post=None, limit: int | None = None,
         snapshot: str | None = None, settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """One read pass over her source's snapshot (`snapshot`, else the source's
    NEWEST: the cascade's): batches until it is read or a batch defers, each
    description under the author in force (`method_in_force`). A pass that
    reads it WHOLE prunes the descriptions of figures it no longer holds and
    says so in `read-progress.json`, the completeness gate's. Returns the
    counts and, where it stopped early, why."""
    with read_lock(root, name):
        return _read(root, name, corpus_root=corpus_root, server=server, model=model,
                     vega_url=vega_url, batch=batch, get=get, post=post, limit=limit,
                     snapshot=snapshot, settings=settings)


def _read(root: Path, name: str, *, corpus_root: Path, server: str, model: str, vega_url: str,
          batch: int, get, post, limit: int | None, snapshot: str | None,
          settings: dict[str, Any] | None) -> dict[str, Any]:
    from . import seed
    codex = col.read(root, name)
    source = col.name_of(root, source_of(codex))
    settings = settings or step_create.defaults()
    method, _ = method_in_force(server, model, vega_url, settings=settings, get=get, post=post)
    if snapshot is None:
        ids = seed.snapshot_ids(root, source)
        snapshot = ids[-1] if ids else codex.step_of["snapshot"]
    describer = dsc.Describer(server, model, settings, post=post)
    total = dsc.BatchResult()
    pending: list[dsc.Figure] = []

    def flush() -> bool:
        r = dsc.read_batch(corpus_root, pending, describer, method=method,
                           load_of=lambda: step_create.load_in_force(server, model, vega_url, get=get,
                                                                     post=post),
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
    keep: set[tuple[str, str]] = set()
    whole = True
    for f in source_figures(root, source, snapshot):
        if limit is not None and seen >= limit:
            whole = False
            break
        seen += 1
        keep.add((f.source_uid, f.figure_sha256))
        pending.append(f)
        if len(pending) >= batch and not flush():
            whole = False
            break
    if pending:
        whole = flush() and whole
    complete = whole and total.deferred == 0 and total.waiting == 0
    removed = prune(corpus_root, keep) if complete else 0
    out = {"written": total.written, "carried": total.carried, "deferred": total.deferred,
           "waiting": total.waiting, "errors": total.errors, "removed": removed, "why": total.why}
    # written whole and durably, as a reading is (describer._write: write,
    # fsync, rename): the completeness gate reads it, and the read stage the
    # author it read under (`method`)
    dsc._write(progress_path(root, name), json.dumps(
        {"source": source, "snapshot": snapshot, "complete": complete, "method": method,
         "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **out},
        sort_keys=True, indent=1).encode("utf-8"))
    return out
