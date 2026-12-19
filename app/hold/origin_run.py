"""THE RUN A COLLECTION HOLDS NOW, for an origin of dated dumps — one
answer, asked everywhere (02 §2.7 "A collection keeps its identity as its
origin moves", *amended 2026-11-17*, operator: B; 09 §9.4 `origin_run`,
§9.17 `files`).

A dated-dump Codex's `origin.spec.files` names the FIRST run the collection
was built from, and never moves (it is inside `collection_id`). Each
snapshot names the run its own records came from (`origin_run`). So the run
the collection holds now is, of what this peer knows, the LATEST of:

  1. the Codex's run (`files`, `acquire.spec.pinned_snapshot`);
  2. the newest snapshot's `origin_run` (absent on a snapshot made before
     the field, which read the Codex's run);
  3. while an update is in progress and has MOVED the run (the update
     marker, `state/update.json`, app/hold/update_state.py): the marker's run
     — the one the next snapshot is being built from, which discovery reads
     before any snapshot names it.

Runs only move forward (Wikimedia's are dated `YYYYMMDD`), so "the latest"
is the maximum, and an old marker or an older snapshot can never move a
collection back. Discovery (the plugin's `DiscoverState.snapshot`),
acquisition, the collection file's `snapshot` check, `stale_unit` and a new
snapshot's `origin_run` all read `current_run`, through
`collections.codex_defaults` or `records.local_collection` — no second
answer.

COST. The loader asks this on every `load_all` (the worker's every round),
for a dated-dump collection only: a listing of `snapshots/`, a stat of the
newest file and of the marker. A snapshot file's `origin_run` is read once
per physical identity (device, inode, size, mtime), from the file's TAIL:
canonical JSON sorts its keys, so `origin_run` sits just before
`"previous"`, and after it come only `relations`, `shards`, `snapshot_id` and
`version` — ~20 MB of wikipedia-v8's 2 GB snapshot, never its delta.
"""
from __future__ import annotations

import contextvars
import json
import mmap
import os
import re
import threading
from pathlib import Path
from typing import Any

#: a run's id as Wikimedia dates it; nothing else is ever compared as a run
RUN_RE = re.compile(r"^\d{8}$")


def spec_of(codex) -> Any:
    from app.acquire.specs import ACQUIRE_REGISTRY
    return ACQUIRE_REGISTRY.get(getattr(codex, "plugin", None))


def is_dated(codex, spec=None) -> bool:
    """The Codex's origin publishes dated dumps (09 §9.17 `delta.mode`)."""
    origin = getattr(codex, "origin", None)
    delta = ((getattr(origin, "spec", None) or {}).get("delta") or {})
    if delta.get("mode") != "dated-dumps":
        return False
    spec = spec if spec is not None else spec_of(codex)
    return spec is not None and spec.snapshot_files is not None


def codex_run(codex, spec=None) -> str | None:
    """The run the Codex names in `origin.spec.files`: its FIRST (09 §9.17,
    amended 2026-11-17). None when the origin publishes no dated dumps or
    the Codex pins none."""
    from app.acquire import spec as acquire_spec
    spec = spec if spec is not None else spec_of(codex)
    if spec is None:
        return None
    return acquire_spec.pinned_snapshot(spec, getattr(codex.origin, "spec", None))


# --------------------------------------------------------------------------
# A DATED-DUMP CODEX NAMES ITS RUN (09 §9.17; München, 2026-11-17)
#
# wikidata's Codex was created from a recipe whose `[origin]` block had no
# `spec`, so it carried `origin.spec = {"files": null}`: no `delta.mode`, no
# run. `is_dated` was False for it and `current_run` None, and parser 3's
# snapshot, whose records name each ENTITY to be read in a run (09 §9.5),
# named no run at all: permanently unverifiable against the source
# (invariant 11). The acquisition spec was dated; only the Codex was not.
# So: the creation writes, for a plugin whose spec is `dated-dumps`, EVERY
# key of the identifying half the recipe states none for (09 §9.17: "in the
# Codex: yes" for source_id, transport, url, layout, listing, files, filters,
# checksums, delta), from the plugin's AcquisitionSpec, in the form
# wikipedia's Codex already states them (`identifying_half`): `files` naming
# the one run (`pinned_snapshot` reads it back), `filters` (what it and the
# engine select by), `delta` (`is_dated`), and the rest as the spec says
# them. A key the recipe states is never touched, so a Codex already naming
# its run and its half (wikipedia's) is written as before, byte for byte. It
# refuses where it has no run to write; and nothing creates, carries into or
# freezes a Codex whose records name a keyed unit without a run.
#
# FOR A DATED-DUMP PLUGIN ONLY. The other plugins' recipes state their half
# themselves, as template._origin says, and its serialisation from a spec is
# not settled for them (pubmed's Codex writes `url` without a scheme,
# wikipedia's with one): written down here so the choice can be revisited; a
# Codex is inside `collection_id`, so filling it for them is a new collection
# for every plugin whose recipe states none.

def spec_dated(spec) -> bool:
    """The plugin's acquisition spec publishes dated dumps a Codex pins."""
    return (spec is not None and getattr(getattr(spec, "delta", None), "mode", None) == "dated-dumps"
            and getattr(spec, "snapshot_files", None) is not None)


def run_files(spec, run: str, filters=None) -> list[dict]:
    """09 §9.17's `files` for run `run`: every file the spec's dated listing
    names for it that the filters admit, `{rel_path, size: null, checksum:
    null}` — what `pinned_snapshot` reads back as `run`."""
    from app.acquire import spec as acquire_spec
    if not RUN_RE.match(str(run or "")):
        raise ValueError(f"{run!r} is not a run of a dated-dump origin (YYYYMMDD, as Wikimedia dates it)")
    flt = tuple(filters) if filters else tuple(spec.filters)
    out = [{"rel_path": f.rel_path, "size": None, "checksum": None}
           for f in spec.snapshot_files(str(run)) if acquire_spec.admitted(f.rel_path, flt)]
    if not out:
        raise ValueError(f"{spec.source_id}: run {run} lists no file its filters admit")
    return out


def identifying_half(spec) -> dict:
    """09 §9.17's identifying half of a dated-dump plugin's spec but its
    `files`, as wikipedia's Codex states it: the origin's own base (the last
    endpoint: mirrors come first), `listing` "snapshot-index" for an origin
    of dated dumps it indexes, checksums `{kind, suffix, algo}` ("" for a
    kind of none), `delta` `{mode, subdir}`."""
    cs = spec.checksums
    listing = ("snapshot-index" if spec.snapshot_index is not None
               else "static" if any(e.static_files for e in spec.endpoints) else "directory")
    return {"source_id": spec.source_id,
            "transport": getattr(spec.transport, "value", spec.transport),
            "url": spec.endpoints[-1].url,
            "layout": spec.layout,
            "listing": listing,
            "filters": list(spec.filters),
            "checksums": ({"kind": "none", "suffix": "", "algo": ""} if cs.kind == "none"
                          else {"kind": cs.kind, "suffix": cs.sidecar_suffix, "algo": cs.sidecar_algo}),
            "delta": {"mode": spec.delta.mode, "subdir": spec.delta.updatefiles_subdir}}


def pinned_spec(origin_spec: dict | None, spec, run: str) -> dict:
    """`origin_spec` (a Codex's or a recipe's `origin.spec`) pinning `run`:
    `files` the run's, and every other key of the identifying half the spec
    states none for from the plugin's (`identifying_half`); every key it
    states as it was, and files it already states for `run` kept as they are
    (their sizes and checksums too: the same recipe is the same id). A spec
    pinning another run, or stating another delta mode, is refused — never
    rewritten."""
    out = dict(origin_spec or {})
    delta = out.get("delta")
    if delta not in (None, {}) and (not isinstance(delta, dict) or delta.get("mode") != "dated-dumps"):
        raise ValueError(f"{spec.source_id}: the origin's delta is {delta!r}, and its acquisition spec "
                         f"publishes dated dumps (09 §9.17 `delta.mode` \"dated-dumps\")")
    half = identifying_half(spec)
    for k, v in half.items():
        if k not in out or out[k] in (None, {}, []):
            out[k] = v
    from app.acquire import spec as acquire_spec
    had = acquire_spec.pinned_snapshot(spec, out) if out.get("files") else None
    if had is not None and had != str(run):
        raise ValueError(f"{spec.source_id}: the origin already names run {had}, not {run}")
    if had is None:
        out["files"] = run_files(spec, run, out["filters"])
    return out


# --------------------------------------------------------------------------
# THE RUN A NEW COLLECTION IS BUILT FROM, DETERMINED (RULE 2; 09 §9.17)
#
# Where the recipe names no files and the operator gave no --run, the system
# determines the run, in this order, and says which and why:
#   (a) the run the corpus holds: the newest run any of whose files the
#       corpus holds, taken when the update pass's completion check says it
#       is complete (the plugin's `update_completion`: its records read from
#       the corpus where it keeps them — wikidata's md5sums — else asked of
#       the origin) and the corpus holds each file the collection reads of
#       it. A newer run held and not complete is what the update pass would
#       wait for, never an older one: refused in plain words;
#   (b) for `<name>.next`, the run `<name>` holds (`held_run`);
#   (c) the origin's latest complete run: its index of runs, newest first
#       (`completion.runs`, a listing that draws from the budget,
#       invariant 5), the first the completion check says is complete,
#       past those that never carry the collection's files (`skips`).
# Refused only where none can tell, saying what is missing and what would
# supply it.

#: runs asked of the origin before (c) stops (the update's RUNS_ASKED)
RUNS_ASKED = 8


class RunUndetermined(ValueError):
    """Nothing says which run a new dated-dump collection is built from."""


#: why the last `determine` of this context could not tell — the plain words
#: the creation's refusal gives (template.pin_dated_spec), where it refuses
UNDETERMINED: contextvars.ContextVar[str | None] = contextvars.ContextVar("undetermined", default=None)


def _hook_of(plugin_id: str):
    from app.engines import collections as collections_mod
    plugin = collections_mod.PLUGIN_REGISTRY.get(plugin_id)
    return getattr(plugin, "update_completion", None)


def _corpus_runs(corpus: Path) -> list[str]:
    """The runs named by a directory of the corpus, at most three levels down
    (Wikimedia's `<wiki>/<R>/`, `wikidatawiki/entities/<R>/`), newest first."""
    import os
    found: set[str] = set()
    level = [Path(corpus)]
    for _ in range(3):
        nxt = []
        for d in level:
            try:
                with os.scandir(d) as it:
                    for e in it:
                        if not e.is_dir(follow_symlinks=True):
                            continue
                        if RUN_RE.match(e.name):
                            found.add(e.name)
                        else:
                            nxt.append(Path(e.path))
            except OSError:
                continue
        level = nxt
    return sorted(found, reverse=True)


def _slices_held(spec, held: list[str]) -> list[str]:
    """The slices the origin delivers whole whose profile admits a held file
    (wikipedia's `lang=it` for `itwiki/…`; every family of wikidata's one dump)."""
    from app.acquire import spec as acquire_spec
    out = []
    for sl, prof in sorted((getattr(spec, "slice_profiles", None) or {}).items()):
        flt = (spec.profiles or {}).get(prof)
        if flt is not None and any(acquire_spec.admitted(h, flt.include) for h in held):
            out.append(sl)
    return out


def _complete(spec, hook, run: str, slices, *, read, fetch_records) -> str | None:
    """None when the completion check says `run` is complete, else why not.
    A record is read with `read(rel_path)` (the corpus's copy) where it gives
    bytes, else asked of the origin."""
    recs = hook.records(run, slices)
    bodies = {r.rel_path: read(r.rel_path) for r in recs}
    away = [r for r in recs if bodies[r.rel_path] is None]
    if away and fetch_records is not None:
        bodies.update(fetch_records(spec, away))
    pending = [v for v in (hook.verdict(r, bodies.get(r.rel_path)) for r in recs) if v]
    return "; ".join(pending[:3]) if pending else None


def _from_corpus(spec, hook, corpus: Path, *, fetch_records) -> tuple[str, str] | None:
    """(a): `(run, why)`, None where the corpus holds no run's files, or a
    refusal where its newest is not complete."""
    runs = []
    for r in _corpus_runs(corpus):
        files = [f["rel_path"] for f in run_files(spec, r)]
        held = [f for f in files if (Path(corpus) / f).is_file()]
        if held:
            runs.append((r, files, held))
    if not runs:
        return None
    run, files, held = runs[0]
    slices = _slices_held(spec, held)
    from app.acquire import spec as acquire_spec
    profiles = [(spec.profiles or {}).get((spec.slice_profiles or {}).get(sl)) for sl in slices]
    wanted = [f for f in files if not profiles or any(p is not None and acquire_spec.admitted(f, p.include)
                                                       for p in profiles)]
    missing = [f for f in wanted if f not in held]

    def read(rel: str) -> bytes | None:
        try:
            return (Path(corpus) / rel).read_bytes()
        except OSError:
            return None
    why = (f"{len(missing)} of its files not in the corpus yet ({missing[0]})" if missing
           else _complete(spec, hook, run, slices, read=read, fetch_records=fetch_records))
    older = [r for r, _f, _h in runs[1:]]
    if why is None:
        return run, (f"the run the corpus holds, complete by {hook.origin}'s own record"
                     + (f" (the newest of {len(runs)} it holds; the update takes the newest, never an older one)"
                        if older else ""))
    raise RunUndetermined(
        f"the corpus holds run {run}, not complete ({why})"
        + (f", and {', '.join(older)} besides" if older else "")
        + ": the update would wait for it and never take an older run, so no run is taken. Let its fetch "
          "finish (`hold records fetch`), or give --run <YYYYMMDD>")


def _from_origin(spec, hook, *, fetch_records, fetch_runs) -> tuple[str, str]:
    """(c): the newest run the origin lists that its completion check says
    is complete, past those that never carry the collection's files."""
    slices = sorted(getattr(spec, "slice_profiles", None) or {}) or ["all"]
    runs = [r for r in fetch_runs(spec) if RUN_RE.match(str(r))][:RUNS_ASKED]
    skips = getattr(hook, "skips", None)
    passed = []
    for run in runs:
        recs = hook.records(run, slices)
        bodies = fetch_records(spec, recs)
        if callable(skips) and recs and all(skips(r, bodies.get(r.rel_path)) for r in recs):
            continue
        pending = [v for v in (hook.verdict(r, bodies.get(r.rel_path)) for r in recs) if v]
        if not pending:
            return run, (f"{hook.origin}'s latest complete run" + (f" ({', '.join(passed)} newer, not complete yet)"
                                                                     if passed else ""))
        passed.append(run)
    raise RunUndetermined(
        f"{hook.origin} lists no complete run of the collection's files among its newest {len(runs)}"
        + (f" ({', '.join(passed)} still being written)" if passed else "")
        + ": fetch a run into the corpus, or give --run <YYYYMMDD>")


def determine(root, plugin_id: str, name: str | None, *, fetch_records=None, fetch_runs=None
              ) -> tuple[str, str]:
    """The run a new collection of a dated-dump plugin is built from and why,
    in plain words (the block above), or `RunUndetermined` saying what is
    missing and what would supply it. An origin away is a deferral
    (ConnectionError: exit 3)."""
    from app.acquire import completion
    from app.acquire.specs import ACQUIRE_REGISTRY

    from . import recreate
    spec = ACQUIRE_REGISTRY.get(plugin_id)
    hook = _hook_of(plugin_id)
    if hook is None:
        raise RunUndetermined(f"the {plugin_id} plugin declares no completion check, so which run is complete "
                              f"is not known: give --run <YYYYMMDD>")
    asked_records, asked_runs = _ask_origin()
    fetch_records = fetch_records or asked_records
    fetch_runs = fetch_runs or asked_runs
    try:
        if name:
            got = _from_corpus(spec, hook, Path(root) / name / "origin", fetch_records=fetch_records)
            if got is not None:
                return got
        if name and name.endswith(recreate.INTERIM):
            got = _predecessor_run(root, plugin_id, name[:-len(recreate.INTERIM)])
            if got is not None:
                return got
        return _from_origin(spec, hook, fetch_records=fetch_records, fetch_runs=fetch_runs)
    except completion.OriginAway as e:
        raise ConnectionError(f"{plugin_id}: which run to build from is asked of the origin, and it did not "
                              f"answer ({e}); asked again later, or give --run <YYYYMMDD>") from None


def _ask_origin():
    """How the origin is asked (app/acquire/completion.py, through the
    budget): its completion records and its index of runs. One place, so
    that no test asks the real origin by accident (tests/conftest.py)."""
    from app.acquire import completion
    return completion.records, completion.runs


def _predecessor_run(root, plugin_id: str, pred: str) -> tuple[str, str] | None:
    """(b): the run the held `pred` of the same plugin holds."""
    from . import collection as col
    from .codex import CodexError
    try:
        held_name, held = col.resolve(Path(root), pred)
    except CodexError:
        return None
    if held_name != pred or held.plugin != plugin_id:
        return None
    run = held_run(Path(root), pred, held)
    if not run:
        return None
    return run, (f"the run {pred} holds (its Codex)" if named_run(held)
                 else f"the run {pred}'s records were read in (collections/{pred}.toml `snapshot`)")


def stated_in(origin_spec: dict | None, spec) -> str | None:
    """The run an `origin.spec` already names in its `files` (the dated
    listing's, as `pinned_snapshot` reads it), or None; a list naming no run
    of the plugin is refused (ValueError)."""
    from app.acquire import spec as acquire_spec
    if not (origin_spec or {}).get("files"):
        return None
    return acquire_spec.pinned_snapshot(spec, {**dict(origin_spec or {}),
                                               "filters": (origin_spec or {}).get("filters") or list(spec.filters)})


def _plugin_at(codex):
    from app.engines import collections as collections_mod
    plugin = collections_mod.PLUGIN_REGISTRY.get(getattr(codex, "plugin", None))
    version = getattr(getattr(codex, "parser", None), "version", None)
    if plugin is None or version is None:
        return None
    return collections_mod.plugin_at(plugin, int(version))


def keyed(codex):
    """The plugin's `origin_key` where it parses at this Codex's parser and
    names its units by the origin's own key there (app/engines/keyed_origin.py);
    None otherwise."""
    from app.engines import keyed_origin
    plugin = _plugin_at(codex)
    return keyed_origin.declared(plugin) if plugin is not None else None


def named_run(codex) -> str | None:
    """The run the Codex itself names — dated and pinned — or None, never a
    refusal: a Codex pinning files no dated listing of its plugin lists
    names no run either."""
    try:
        return codex_run(codex) if is_dated(codex) else None
    except ValueError:
        return None


def why_no_run(codex) -> str | None:
    """Why a Codex whose records name a unit by the origin's own key could
    never be verified against its source — it names no run to read them in
    (09 §9.5, §9.17) — in plain words; None when it names one, or when its
    records name no keyed unit."""
    k = keyed(codex)
    if k is None or named_run(codex) is not None:
        return None
    delta = ((getattr(codex.origin, "spec", None) or {}).get("delta") or {}).get("mode")
    has = "no `origin.spec.delta.mode`" if not delta else f"delta.mode {delta!r}"
    files = (getattr(codex.origin, "spec", None) or {}).get("files")
    return (f"{codex.plugin} at parser {codex.parser.version} names each record's origin by the "
            f"{k.key}, and a key is read in a RUN of the origin (09 §9.5); this Codex names no run "
            f"({has}, origin.spec.files {'null' if not files else 'naming no dated run of the plugin'}), "
            f"so no record of it could ever be checked against the source (invariant 11). A dated-dump "
            f"Codex names the first run its records are built from: `origin.spec.delta.mode` "
            f"\"dated-dumps\" and `origin.spec.files` that run's files (09 §9.17) — `hold collection "
            f"create --run <YYYYMMDD>` writes them; a collection made so and never published is given "
            f"them in place by `louise dev pin-run <name>`")


def refuse_without_run(codex, what: str) -> None:
    """`why_no_run`, as a refusal of `what`."""
    why = why_no_run(codex)
    if why:
        from .codex import CodexError
        raise CodexError(f"{what}: {why}")


def stated_run(name: str) -> str | None:
    """The collection file's `snapshot` (07 §7.8's older key): for a Codex
    that pins no run, the run its acquisition and discovery read (the live
    wikidata's `snapshot = "20261012"`, added by hand on 2026-10-20). None
    where the file states none, or none is readable."""
    import tomllib

    from app.engines import collections as collections_mod
    try:
        raw = tomllib.loads((collections_mod.collections_dir() / f"{name}.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    got = str(raw.get("snapshot") or "")
    return got if RUN_RE.match(got) else None


def held_run(root, name: str, codex) -> str | None:
    """The run `name`'s records were read in, as this node resolves it: the
    current run of a dated Codex (`current_run`); for a Codex that pins none,
    the collection file's `snapshot` — what discovery read the dump of
    (wikidata's `find_dumps(corpus, snapshot)`). None where neither says."""
    run = current_run(root, name, codex) if is_dated(codex) else None
    if run:
        return run
    from app.engines import collections as collections_mod
    try:
        same = Path(root).resolve() == (collections_mod.louise_root() / "collections").resolve()
    except OSError:
        same = False
    return stated_run(name) if same else None


def pinned_over(src, to) -> str | None:
    """The run `to`'s origin pins where `src`'s pins none and the two
    origins are otherwise one — `to.origin` is `src.origin` with its spec
    given `pinned_spec(…, run)` (the creation path's own pin). None
    otherwise."""
    a, b = src.origin.to_dict(), to.origin.to_dict()
    sa, sb = dict(a.pop("spec") or {}), dict(b.pop("spec") or {})
    if a != b or named_run(src) is not None:
        return None
    run = named_run(to)
    spec = spec_of(to)
    if run is None or spec is None or getattr(src, "plugin", None) != getattr(to, "plugin", None):
        return None
    try:
        return run if pinned_spec(sa, spec, run) == sb else None
    except ValueError:
        return None


def admit_run_pin(root, from_name: str, src, to, differences: list[str], what: str) -> list[str]:
    """`differences` (seed.record_differences) without "origin" where the
    target's origin is the source's with the run pinned (`pinned_over`) —
    THE RUN THE SOURCE'S RECORDS WERE READ IN, `held_run`: then every record
    byte is the same (a run-free origin names no run; a dated one names that
    run), and the target only says which run they are read in. A pin to
    another run, or to one the source's run cannot be told for, is refused."""
    if "origin" not in differences:
        return differences
    run = pinned_over(src, to)
    if run is None:
        return differences
    had = held_run(root, from_name, src)
    if had != run:
        from .codex import CodexError
        raise CodexError(
            f"{what}: the target's Codex pins run {run}, and {from_name}'s records were read in "
            + (f"run {had}" if had else "a run this node cannot tell (its Codex names none and its "
                                        "collection file no `snapshot`)")
            + " — its records are not the target's, and nothing is carried")
    return [d for d in differences if d != "origin"]


def run_of(codex, snapshot) -> str | None:
    """The run a snapshot's records were built from: its `origin_run`, else
    — a snapshot made before the field — the Codex's run (09 §9.4). What an
    origin naming a unit by the origin's own key is resolved in (09 §9.5,
    amended 2026-11-17: wikipedia's page, parser 6). None for an origin of
    no dated dumps."""
    run = getattr(snapshot, "origin_run", None) if snapshot is not None else None
    if run:
        return str(run)
    if is_git(codex):
        return git_codex_run(codex)
    try:
        return codex_run(codex)
    except Exception:   # noqa: BLE001 — a Codex whose origin names no run: none
        return None


# --------------------------------------------------------------------------
# a snapshot's own run, from its tail

#: snapshot file -> (its identity, its run); bounded, the oldest out first
_RUNS: dict[str, tuple[tuple[int, ...], str | None]] = {}
_RUNS_MAX = 256
_lock = threading.Lock()
#: what canonical JSON writes just before `"previous"`: the kind, then the
#: run where there is one
_KIND = b'"kind":"louise-snapshot"'
_TAIL = re.compile(rb',"origin_run":("(?:[^"\\]|\\.)*")$')
#: how far before `"previous"` the run can sit: its key and a short string
_BEFORE = 4096


def _ident(p: Path) -> tuple[int, ...]:
    st = p.stat()
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def snapshot_run(path) -> str | None:
    """`origin_run` of the snapshot file at `path`, or None where it has
    none. Read from the tail and kept while the file is the same file; a
    file not in canonical form is loaded whole (`snapshot.load`)."""
    p = Path(path)
    ident = _ident(p)
    key = str(p)
    with _lock:
        hit = _RUNS.get(key)
    if hit is not None and hit[0] == ident:
        return hit[1]
    run = _tail_run(p)
    with _lock:
        if len(_RUNS) >= _RUNS_MAX:
            _RUNS.pop(next(iter(_RUNS)))
        _RUNS[key] = (ident, run)
    return run


def _tail_run(p: Path) -> str | None:
    with open(p, "rb") as f:
        if os.fstat(f.fileno()).st_size == 0:
            return _whole(p)
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as raw:
            if raw[:1] != b"{" or raw[-1:] != b"}":
                return _whole(p)
            at = raw.rfind(b',"previous":')
            if at < 0:
                return _whole(p)
            before = raw[max(0, at - _BEFORE):at]
    if before.endswith(_KIND):
        return None
    m = _TAIL.search(before)
    if m is None or not before[:m.start()].endswith(_KIND):
        return _whole(p)
    return json.loads(m.group(1))


def _whole(p: Path) -> str | None:
    from . import snapshot as sn
    return sn.load(p).origin_run


def newest_snapshot(shard_dir) -> Path | None:
    """The newest snapshot file of a SHARD, by id — a listing, never a load."""
    d = Path(shard_dir) / "snapshots"
    try:
        ids = sorted(p.name[:-5] for p in d.glob("*.json") if not p.name.endswith(".sig.json"))
    except OSError:
        return None
    return d / f"{ids[-1]}.json" if ids else None


# --------------------------------------------------------------------------
# the one answer

def current_run(root, name: str, codex, *, spec=None) -> str | None:
    """The run of its dated-dump origin `name` holds now (the module's
    docstring); None for any other origin, or a dated one that names no run
    at all (a collection on the origin's moving `latest`)."""
    if is_git(codex):
        return git_current_run(root, name, codex)
    spec = spec if spec is not None else spec_of(codex)
    if not is_dated(codex, spec):
        return None
    runs = [codex_run(codex, spec)]
    shard_dir = Path(root) / name / "shard"
    newest = newest_snapshot(shard_dir)
    newest_id = newest.name[:-5] if newest is not None else None
    if newest is not None:
        try:
            runs.append(snapshot_run(newest))
        except (OSError, ValueError) as e:
            # a snapshot this peer holds and cannot read is not a run to guess at
            from .codex import CodexError
            raise CodexError(f"{name}: its newest snapshot {newest.name} names no readable "
                             f"origin_run ({type(e).__name__}: {e})") from None
    from . import update_state
    mk = update_state.read(root, name)
    if mk is not None and mk.get("moved") and RUN_RE.match(str(mk.get("run") or "")) \
            and (newest_id is None or str(mk.get("period") or "") > newest_id):
        runs.append(str(mk["run"]))
    runs.append(carried_run(root, name, codex))
    held = [r for r in runs if r]
    return max(held) if held else None


def carried_run(root, name: str, codex) -> str | None:
    """THE RUN A CARRY BROUGHT (München, 2026-12-14: wikipedia.next, carried
    `--rebuilt` from a wikipedia that an update had moved to 20261101, read
    its Codex's first run, 20260801, whose dumps the corpus no longer holds —
    step 5 superseded nothing, and step 6's build would have read nothing).
    The manifest a carry moves was discovered in the run its source held, so
    the target holds that run from the carry on: `carry` records it in the
    target's marker (`state/carry.json` `run`, app/hold/carry.py), and it is a
    floor here, as the Codex's run is — the target's own snapshots and
    updates move it on. Read only from a finished carry INTO this Codex."""
    try:
        held = json.loads((Path(root) / name / "state" / "carry.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(held, dict) or not held.get("done") or held.get("to") != codex.collection_id:
        return None
    run = str(held.get("run") or "")
    return run if RUN_RE.match(run) else None


# --------------------------------------------------------------------------
# A GIT ORIGIN'S RUN (09 §9.17 `git-commits`, 06 §6.8; 2026-11-29)
#
# A run is a COMMIT (40 lowercase hex). The Codex's `origin.spec.files` names
# the first, `[{rel_path: <commit>, size: null, checksum: null}]`; each
# snapshot names its own in `origin_run`, as a dated-dump snapshot does. What
# differs is "the latest": commits are not ordered by their ids, so the run
# the collection holds now is the newest run LANDED in the corpus
# (`origin/runs/<commit>.json`, app/acquire/git.py) that DESCENDS from the
# newest snapshot's run (or the Codex's first): git's own ancestry, never a
# comparison of ids. A landed run that does not descend — a branch rewritten
# by a force-push — is not a later run of the same history: refused in plain
# words, never guessed past. Kept apart from `is_dated`, whose callers
# (block_origin, range_origin, update, pin_run) read Wikimedia's dated runs.

GIT_RUN_RE = re.compile(r"^[0-9a-f]{40}$")


def is_git(codex) -> bool:
    origin = getattr(codex, "origin", None)
    delta = ((getattr(origin, "spec", None) or {}).get("delta") or {})
    return delta.get("mode") == "git-commits"


def git_codex_run(codex) -> str | None:
    """The first commit the Codex names (`origin.spec.files[0].rel_path`)."""
    files = ((getattr(codex.origin, "spec", None) or {}).get("files") or [])
    run = str((files[0] or {}).get("rel_path") or "") if len(files) == 1 else ""
    return run if GIT_RUN_RE.match(run) else None


_GIT_RUNS: dict[tuple, str | None] = {}


def git_current_run(root, name: str, codex, *, corpus: Path | None = None) -> str | None:
    """The commit `name` holds now (the block above): among the runs landed
    in the corpus, the TIP by git's ancestry — the one whose history holds
    the base (the newest snapshot's run, else the Codex's first) and every
    other landed run that descends from it. File times are no order (a copy
    that keeps none resets them all; review of #1064). Refused, in plain
    words, where the ancestry gives no single tip: a landed run off the
    base's history (a rewrite), two descendants on separate lines, or a
    run whose objects the corpus lacks (an incomplete or damaged fetch)."""
    base = git_codex_run(codex)
    if base is None:
        return None
    newest = newest_snapshot(Path(root) / name / "shard")
    if newest is not None:
        base = snapshot_run(newest) or base
    corpus = Path(corpus) if corpus is not None else Path(root) / name / "origin"
    runs_dir = corpus / "runs"
    landed = sorted({m.stem for m in runs_dir.glob("*.json") if GIT_RUN_RE.match(m.stem)}) \
        if runs_dir.is_dir() else []
    if not landed:
        return base
    key = (str(corpus), base, tuple((r, (runs_dir / f"{r}.json").stat().st_mtime_ns) for r in landed))
    with _lock:
        if key in _GIT_RUNS:
            return _GIT_RUNS[key]
    from app.plugins.git import tree

    from dulwich.errors import MissingCommitError

    from .codex import CodexError
    missing = (KeyError, MissingCommitError)
    repo = tree.open_repo(corpus)
    # ONE WALK OF THE BASE, then only the runs outside it (review of #1064:
    # a walk per landed run grows by one a day): every landed run in the
    # base's history is an EARLIER run and needs no walk of its own; after
    # each snapshot the base advances, so 0 to 2 runs are walked a miss
    try:
        base_history = set(tree.history(repo, base))
    except missing:
        raise CodexError(f"{name}: the run its records were built from, {base[:12]}, is not held in the "
                         f"corpus") from None
    later = [r for r in landed if r not in base_history]
    histories: dict[str, set[str]] = {base: base_history}
    for run in later:
        try:
            histories[run] = set(tree.history(repo, run))
        except missing:
            raise CodexError(
                f"{name}: the landed run {run[:12]} names objects the corpus does not hold — an "
                f"incomplete or damaged fetch, not a later run; nothing is built from it until it is "
                f"fetched again") from None
    off = [r for r in later if base not in histories[r]]
    if off:
        raise CodexError(
            f"{name}: the landed run {off[0][:12]} is neither before nor after {base[:12]}, the run its "
            f"records were last built from — the branch was rewritten (a force-push). A rewritten "
            f"history is not a later run of the same collection (09 §9.17); nothing is built from it "
            f"until the operator decides")
    descendants = later or [base]
    tips = [r for r in descendants if all(d in histories[r] for d in descendants)]
    if len(tips) != 1:
        lines = [r[:12] for r in descendants if not any(r in histories[o] for o in descendants if o != r)]
        raise CodexError(
            f"{name}: the landed runs {', '.join(lines)} descend from {base[:12]} on separate lines, "
            f"neither holding the other — no one run is the latest; nothing is built until the "
            f"operator decides which line the collection follows")
    tip = tips[0]
    with _lock:
        _GIT_RUNS[key] = tip
    return tip
