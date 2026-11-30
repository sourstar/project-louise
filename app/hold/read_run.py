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

import json
import time
from pathlib import Path
from typing import Any, Callable, Iterator

from . import collection as col, describer as dsc, read_set, step_create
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


def gate(root: Path, name: str, *, server: str, model: str, vega_url: str, get=None, post=None,
         reload: Callable[[], None] | None = None) -> dict[str, Any]:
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
    describer = dsc.Describer(server, model, m, post=post)
    verdict = dsc.read_gate(figs, describer.read, reload, slots=step_create.slots_of(m["engine"]))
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


def gate_passed(root: Path, name: str, run_id: str, config: str) -> bool:
    try:
        g = json.loads(_gate_path(root, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(g.get("passed")) and g.get("run_id") == run_id and g.get("config") == config


def _snapshot_parts(root: Path, source_name: str, snapshot_id: str):
    """The source snapshot's record parts, its shard directory, and the
    plugin's `renditions` and `read_slices` (None where it has none)."""
    from app.collections import PLUGIN_REGISTRY
    from . import seed
    snap = seed.latest_snapshot(root, source_name, snapshot_id)
    d = col.shard_dir_of(Path(root), source_name)
    plugin = PLUGIN_REGISTRY.get(getattr(col.read(root, source_name), "plugin", None))
    renditions = getattr(plugin, "renditions", None)
    sliced = getattr(plugin, "read_slices", None)
    return snap.shards, d, (renditions if callable(renditions) else None), (sliced if callable(sliced) else None)


def _part_figures(d: Path, s, snapshot_id: str, renditions, sliced,
                  slices: tuple[str, ...] | None) -> Iterator[tuple[dict, dsc.Figure]]:
    """One record part's figures to read, `(record, Figure)`, in its order."""
    from app import slice_scope
    from app.pack import records
    from . import figures as figs_mod, shard as shard_mod
    container = d / shard_mod.figures_path(s.slice, s.n)
    for rec in records.iter_records(d / s.path):
        seen: set[str] = set()
        smaller = renditions(rec) if renditions is not None else set()
        where = sliced(rec) if sliced is not None else {}
        for f in rec.get("figures") or []:
            sha = figs_mod.bare(f["hash"])
            if not f.get("carried") or sha in seen or f.get("seq") in smaller:
                continue
            seen.add(sha)
            her = where.get(f.get("seq"), "") if sliced is not None else ""
            # a source plugin that names no slices offers nothing to choose:
            # every figure is read, whatever her file says
            if slices is not None and sliced is not None and not slice_scope.is_held(her, slices):
                continue
            yield rec, dsc.Figure(rec["uid"], rec["content_hash"], snapshot_id, sha,
                                  (lambda c=container, h=f["hash"]: figs_mod.read_figure(c, h)),
                                  slice=her)


def source_figures(root: Path, source_name: str, snapshot_id: str,
                   slices: tuple[str, ...] | None = None) -> Iterator[dsc.Figure]:
    """Every carried figure of the source snapshot's records, once per
    (record, figure) — `figures` lists appearances (09 §9.5) — in part order,
    each with HER SLICE where the source plugin names one (`read_slices`: the
    Met's view, department and photo; the operator, 2026-11-30). A figure
    that is a smaller size of another (the Met's primaryImageSmall) is read
    once, whole: the plugin says which (its `renditions`). `slices`: only the
    figures in them (`slice_scope.is_held`: a slice or under one), None for
    all."""
    parts, d, renditions, sliced = _snapshot_parts(root, source_name, snapshot_id)
    for s in parts:
        for _rec, f in _part_figures(d, s, snapshot_id, renditions, sliced, slices):
            yield f


# --------------------------------------------------------------------------
# what she may hold: her slices, counted, for the grow dialog

SLICES_FILE = "read-slices.json"


def slices_path(root: Path, name: str) -> Path:
    return Path(root) / name / "state" / SLICES_FILE


def count_slices(root: Path, name: str, *, workers: int | None = None) -> dict[str, Any]:
    """HER SLICES IN HER SOURCE'S NEWEST SNAPSHOT, counted: per slice the
    figures and records it holds, and the department as the source records
    state it (the label the grow dialog shows). One pass over the source's
    record parts, A THREAD PER PART up to the node's cores (CLAUDE.md:
    multi-threading is a must). Written to `read-slices.json` (state, never
    corpus: made again from the snapshot) and returned."""
    import os
    from concurrent.futures import ThreadPoolExecutor
    from . import seed
    codex = col.read(root, name)
    so = codex.step_of
    source = col.name_of(root, so["collection_id"])
    ids = seed.snapshot_ids(root, source)
    snapshot = ids[-1] if ids else so["snapshot"]
    parts, d, renditions, sliced = _snapshot_parts(root, source, snapshot)

    def one(s) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for rec, f in _part_figures(d, s, snapshot, renditions, sliced, None):
            row = out.setdefault(f.slice or "all", {"figures": 0, "records": 0, "label": None})
            row["figures"] += 1
            # a record is counted once, in the slice of its first photo
            row["records"] += f.slice.endswith("/photo=first")
            if row["label"] is None:
                row["label"] = str((rec.get("extra") or {}).get("department") or "").strip() or None
        return out

    total: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=workers or min(8, os.cpu_count() or 1)) as ex:
        for got in ex.map(one, parts):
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


def held_slices(name: str) -> tuple[str, ...] | None:
    """Her slices as her collection file holds them (07 §7.8 `slices`;
    `collections.load_all`, THE resolution): None for every slice — the
    file says "all" or nothing, or no file names her (a corpus read by hand)
    — else the list. Collection files that cannot be read read NOTHING (an
    empty tuple): never everything by mistake."""
    from app import collections as collections_mod
    try:
        held, _ = collections_mod.load_all(skip_unreadable=True)
    except Exception:   # noqa: BLE001 — unreadable: read nothing, said by the caller's counts
        return ()
    c = next((c for c in held if c.name == name), None)
    got = getattr(c, "slices", None) if c is not None else None
    if got is None or got == "all":
        return None
    return tuple(got)


def _say_slices(s) -> str:
    return "every slice" if s == "all" else (", ".join(s) if s else "no slice")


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
        return False, f"{name} has read no source snapshot yet (`hold collection read {name}`)"
    now = held_slices(name)
    want = "all" if now is None else sorted(now)
    if p.get("slices", "all") != want:
        return False, (f"{name}'s last pass read {_say_slices(p.get('slices', 'all'))}; she holds "
                       f"{_say_slices(want)} now: the next pass reads what was added")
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
         snapshot: str | None = None, slices: tuple[str, ...] | None | str = "file") -> dict[str, Any]:
    """One read pass over her source's snapshot (`snapshot`, else the source's
    NEWEST: the cascade's): batches until it is read or a batch defers. A pass
    that reads it WHOLE prunes the readings it no longer holds and says so in
    `read-progress.json`, the completeness gate's. Returns the counts and,
    where it stopped early, why.

    WHAT IT READS is her collection file's `slices` (`held_slices`; the grow
    dialog's choices, the operator, 2026-11-30): "whole" is whole WITHIN
    them, and the progress names them, so the completeness gate opens only
    for a pass over the slices held now."""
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
    if slices == "file":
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
    for f in source_figures(root, source, snapshot, slices):
        if limit is not None and seen >= limit:
            whole = False
            break
        seen += 1
        keep.add(step_source.native_id(f.source_uid, f.figure_sha256))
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
    # fsync, rename): the completeness gate reads it
    dsc._write(progress_path(root, name), json.dumps(
        {"source": source, "snapshot": snapshot, "complete": complete,
         "slices": "all" if slices is None else sorted(slices),
         "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **out},
        sort_keys=True, indent=1).encode("utf-8"))
    return out
