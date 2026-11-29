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


def read(root: Path, name: str, *, corpus_root: Path, server: str, model: str, vega_url: str,
         batch: int = BATCH, get=None, post=None, limit: int | None = None) -> dict[str, Any]:
    """One read pass: batches until the source snapshot is read or a batch
    defers. Returns the counts and, where it stopped early, why."""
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
    for f in source_figures(root, source, so["snapshot"]):
        if limit is not None and seen >= limit:
            break
        seen += 1
        pending.append(f)
        if len(pending) >= batch and not flush():
            break
    if pending:
        flush()
    return {"written": total.written, "carried": total.carried, "deferred": total.deferred,
            "waiting": total.waiting, "errors": total.errors, "why": total.why}
