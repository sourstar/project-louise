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


def source_figures(root: Path, source_name: str, snapshot_id: str) -> Iterator[dsc.Figure]:
    """Every carried figure of the source snapshot's records, once per
    (record, figure) — `figures` lists appearances (09 §9.5) — in part order."""
    from app.pack import records
    from . import figures as figs_mod, seed, shard as shard_mod
    snap = seed.latest_snapshot(root, source_name, snapshot_id)
    d = col.shard_dir_of(Path(root), source_name)
    # a figure that is a smaller size of another (the Met's primaryImageSmall)
    # is read once, whole: the plugin says which (its `renditions`)
    from app.collections import PLUGIN_REGISTRY
    plugin = PLUGIN_REGISTRY.get(getattr(col.read(root, source_name), "plugin", None))
    renditions = getattr(plugin, "renditions", None)
    previewed = getattr(plugin, "previewed", None)
    for s in snap.shards:
        container = d / shard_mod.figures_path(s.slice, s.n)
        for rec in records.iter_records(d / s.path):
            seen: set[str] = set()
            smaller = renditions(rec) if callable(renditions) else set()
            # her plate, a thumbnail, for every figure her source holds no
            # small image of (the operator: "Add the thumbnail images")
            has_own = previewed(rec) if callable(previewed) else set()
            for f in rec.get("figures") or []:
                sha = figs_mod.bare(f["hash"])
                if not f.get("carried") or sha in seen or f.get("seq") in smaller:
                    continue
                seen.add(sha)
                yield dsc.Figure(rec["uid"], rec["content_hash"], snapshot_id, sha,
                                 (lambda c=container, h=f["hash"]: figs_mod.read_figure(c, h)),
                                 thumbnail=f.get("seq") not in has_own)


PROGRESS_FILE = "read-progress.json"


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
         snapshot: str | None = None) -> dict[str, Any]:
    """One read pass over her source's snapshot (`snapshot`, else the source's
    NEWEST: the cascade's): batches until it is read or a batch defers. A pass
    that reads it WHOLE prunes the readings it no longer holds and says so in
    `read-progress.json`, the completeness gate's. Returns the counts and,
    where it stopped early, why."""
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
    for f in source_figures(root, source, snapshot):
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
    p = progress_path(root, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"source": source, "snapshot": snapshot, "complete": complete,
                               "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **out},
                              sort_keys=True, indent=1), encoding="utf-8")
    tmp.replace(p)
    return out
