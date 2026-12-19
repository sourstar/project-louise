"""`louise dev pin-run <collection> [--run R] [--yes]` — an UNPUBLISHED
collection whose Codex should have named its run, given the Codex that
does, in place (RULE 1; 09 §9.17; München, 2026-11-17).

THE CASE. wikidata's parser-3 re-creation (`wikidata.next`) was made from
the live Codex, whose `origin.spec` is `{"files": null}`: no `delta.mode`,
no run. Its records name each entity by its id, read in a run (09 §9.5),
and its snapshot named none — `records-vs-origin` could not run. Its
parts are right: their origins are run-free, and every byte of them is the
by-the-book creation's. Only the Codex, and so the collection_id, the
snapshot and what names them, are wrong. By the book the corrected Codex is
a new collection whose parts are carried again (`records carry`, 4,009
parts, every byte rewritten to the same bytes) and whose snapshot is frozen
again (a first snapshot's delta re-reads every part: ~11 GB of uids).

WHAT THIS DOES INSTEAD, under the collection's write lock, each step
repeatable (invariant 2; `state/pin-run.json` names the step reached):

  1. the corrected Codex: this one with `origin.spec` pinned to the run its
     records were read in (`origin_run.pinned_spec`, the creation path's own
     function — `create --run` writes the same bytes);
  2. the snapshot again, the same id over the same parts and members: the
     old file's bytes with `collection_id` replaced and `origin_run` written
     in its canonical place, spliced as a stream (no delta parsed), held to
     the build database's parts and to the members the new Codex names;
  3. `codex.json` and the collection file's `codex` swapped, the build
     staging's claim, the carry markers (`carry.json`, `line-carry.json`)
     and the manifest's cursors that name the old id re-pointed to the new
     one; the old snapshot's sidecar replaced by this peer's signature of
     the new one (its published marker with it), and the old id's local
     attestations removed — they attest a Codex no longer held;
  4. a sweep of the collection's small files: none may still name the old
     id. The same sweep runs FIRST, in the plan: every file naming the old id
     must be one this pass rewrites, re-points or removes — the step-6
     check's attestations and its note of an origin check that could not run
     (`state/origin-check.json`, the very defect) are removed — and any other
     refuses the pin before anything is written, naming it.

tests/hold/test_pin_run.py holds the result to a by-the-book creation with
the corrected Codex, byte for byte: the SHARD, its snapshot and sidecar, the
markers and the collection file.

EVERY WRITER UNDER A COLLECTION'S `shard/` AND `state/` THAT WRITES ITS
collection_id OR ITS HEX (read from the code, 2026-11-17), and what the pin
does with its file:

  shard/codex.json                      collection.write — rewritten: the corrected Codex
  shard/snapshots/<S>.json              snapshot.create — written again (`splice`)
  shard/snapshots/<S>.sig.json          snapshot.sign_snapshot (names the snapshot's hash) —
                                        replaced by this peer's signature of the new one
  shard/rage-settings/<key>.json        rage_settings.record — this node's own: signed again for
                                        the new id, its entries kept; another signer's: REFUSED
  state/published/<S>.json              cascade.note_published — written again by the signature
  state/build/.codex.json               records._claim_staging — re-pointed
  state/carry.json, line-carry.json     carry, line_carry — re-pointed
  manifest.sqlite `control` values      carry's reconcile and resign cursors — re-pointed
  state/attestations/<hex>/             check.write_attestations — removed: the checks run again
  state/origin-check.json               copy_state.note_origin_attempt — removed (step 6's, the defect)
  state/ack.json                        `hold collection ack` — KEPT byte for byte: an acknowledgement
                                        is of a TEXT (04 §4.4), which the pin does not change; its
                                        `collection_id` records under which Codex the operator read
                                        it (the refit's rule, refit.py `KEPT`). Until 2026-12-18 this
                                        list said it named no id, and the sweep refused every
                                        collection acknowledged by its own record
  state/origin-ack.json                 copy_state.record_origin_ack — removed: the operator's word on
                                        the Codex replaced, given again (if wanted) after the checks
  state/calibration.json,               embedder.statement (`embedder check --accept`, the gate) —
  state/calibration/<role>-<run>.json   removed where they name the old id: a carry carries none
                                        (carry.py's inventory), and the gate runs again before any
                                        embed resumes, as for a creation by the book; a statement
                                        of the space another collection made is kept
  state/update.json                     update_state — step `due` (nothing done): removed; any
                                        other step: REFUSED, an update is under way
  state/scheduled-check{,.started}.json, scheduled_checks — removed: the replaced Codex's check;
  state/scheduled-check.stderr          the new snapshot is due
  state/anchor/<hex>.json               anchor — REFUSED: a certifier's anchor (published)
  state/pointer/<hex>.json              certify — REFUSED: a certifier's pointer (published)
  state/chain/<hex>.json                share fetch — REFUSED: fetched from a peer
  manifest.sqlite `coverage` rows       coverage.record — REFUSED: shared parts

OUTSIDE ITS FOLDER (2026-12-19), each through its own writer:
  platform.toml quarantine_in_use_before  platform_config.set_keys — re-keyed (refit's `_rekey_quarantine`):
                                        the copy this peer used before quarantine is the same copy
  users.toml hide_collections,          users.follow — re-pointed: a collection hidden from a reader
  hide_annotations                      by the users tab (07 §7.4, by id) stays hidden from them

Names no id (nothing to do): the record parts and figures containers, the
calibration and slicing members, validation.json, LICENSE-TERMS, seals (none
for a green origin), state/cpu-reference/ (the space's and the set's),
gate-batching.json, the scan cursors, the vector table and its
layout.json (outside shard/ and state/, keyed on the space).

THE SWEEP reads every file of `shard/` and `state/` as a stream, whatever its
size, except the kinds it names in the plan as not swept: the record parts
and figures containers (zstd, Parquet), SQLite databases (the manifest's
control values and coverage rows are read above; a build database holds part
rows), and binary members (`.safetensors`, `.npy`, `.zst`, `.parquet`). A
file it cannot read refuses the pin.

WHAT IT PASSES OVER: what names an id the collection HAD, by design — the
files table's `past` rows (app/collection_files.toml `id_change`, read
through app/hold/change.py): a refit's journal (it names the id the refit
GAVE, the very one this pass replaces), what it set aside, a discarded
snapshot, the admitted predecessors. Until 2026-12-19 the pin had no word
for them and refused every collection once refit.

WHAT IT REFUSES (nothing written): a Codex that names a run already; a
plugin whose origin publishes no dated dumps; a run that is not the one its
records were read in (the manifest's locators, the carry's source); and
ANYTHING PUBLISHED OR SHARED — `share = true` in its file, a snapshot the
seeder served (`share_served`), the publisher's record of a pass for it
(node.sqlite's `publish:<name>`), coverage rows under its id, an attestation
of it this node published, a certifier's pointer, or another held
collection naming its id. A digest announces only what the node serves
(app/share/gossip.py `entries`: `share = true` and in use), so these cover
it. A collection a peer may hold is superseded, never rewritten (01 promise
8). And ANOTHER CHANGE LEFT HALF DONE: a refit not finished (its own, or its
target's), a rename's plan still there (`change.under_way`).

AMENDED (RULE 1, named): 07 §7.8's "a name holds one collection for its
life" yields here for a `.next`-style collection nothing official was
published from — its id never left this node, so no reference to the old
id exists to break.
"""
from __future__ import annotations

import hashlib
import json
import mmap
import os
import sqlite3
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .codex import Codex, CodexError

MARKER = "pin-run.json"
#: the steps, in order (`state/pin-run.json` `step`)
STEPS = ("begun", "snapshot", "codex", "state", "signed", "done")
#: what the manifest sample reads to tell the run its records were read in
SAMPLE_ROWS = 1000
#: what the sweep does not read, by kind (named in the plan): binary members
#: and databases, none of which a writer above puts an id in as text
_NOT_SWEPT = {".zst": "record parts and binary members", ".parquet": "record parts and figures containers",
              ".safetensors": "calibration vectors", ".npy": "derived arrays",
              ".sqlite": "SQLite databases (the manifest's control and coverage read apart)",
              ".db": "SQLite databases (a build's part rows)",
              "-wal": "SQLite write-ahead logs", "-shm": "SQLite shared memory"}
#: the sweep reads a file in pieces of this many bytes
_SWEEP_PIECE = 8 << 20


class PinRefused(CodexError):
    """A rule stands in the way; nothing was written (exit 2)."""
    exit_code = 2


def corrected(codex: Codex, run: str) -> Codex:
    """`codex` with its origin pinned to `run` (template.pin_dated: the
    creation path's own pin), validated and read back from its bytes."""
    from . import codex as cx
    from . import template
    pinned = template.pin_dated(codex.plugin, codex.origin, run)
    d = json.loads(codex.canonical())
    d.pop("collection_id", None)
    d["origin"] = {**d["origin"], "spec": pinned.spec}
    out = cx.from_dict(d)
    cx.validate(out)
    return cx.loads(out.canonical())


# ---- what may be pinned -------------------------------------------------------

# ---- WHAT MAY HAVE LEFT THIS NODE: read so that a doubt refuses (fails CLOSED)
#
# Only a node database that does not exist, or a table that does not exist
# ("no such table"), says "never published". Anything else that cannot be
# read — a locked database, a permission, a corrupt file — refuses the pin
# naming it: "could not tell" is never "nothing was published" (the
# `_is_kept_copy` defect, #746, was this pattern).

def _node_rows(sql: str, args: tuple, what: str) -> list | None:
    """`sql` on node.sqlite, read-only; None where the node database or the
    table does not exist (nothing was ever published from here)."""
    from app.store import node_state
    db = node_state.path()
    if not db.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=10)
    except sqlite3.Error as e:
        raise PinRefused(f"pin-run: {db} could not be opened ({e}), so whether {what} is not known; "
                         f"nothing written") from None
    try:
        return con.execute(sql, args).fetchall()
    except sqlite3.OperationalError as e:
        if str(e).startswith("no such table"):
            return None
        raise PinRefused(f"pin-run: {db} could not be read ({e}), so whether {what} is not known; "
                         f"nothing written") from None
    except sqlite3.Error as e:
        raise PinRefused(f"pin-run: {db} could not be read ({e}), so whether {what} is not known; "
                         f"nothing written") from None
    finally:
        con.close()


def _publisher_ran(name: str) -> str | None:
    """node.sqlite's `publish:<name>` (app/node/worker.py PUBLISH_KEY): the
    publisher made a pass for this name, which it does only for a collection
    whose file says `share = true`. None where it never did."""
    rows = _node_rows("SELECT value FROM control WHERE key=?", (f"publish:{name}",),
                      f"the publisher made a pass for {name}")
    return str(rows[0][0]) if rows else None


def _published_attestations(collection_id: str) -> int:
    rows = _node_rows("SELECT COUNT(*) FROM attestations_published WHERE collection_id=?", (collection_id,),
                      f"this node published an attestation of {collection_id}")
    return int(rows[0][0]) if rows else 0


def _manifest_facts(manifest: Path, codex: Codex) -> dict[str, Any]:
    """Read-only: whether the seeder served it, the coverage rows under its
    id, and a sample of the documents' locators."""
    from app.share import coverage as cov
    out: dict[str, Any] = {"served": None, "coverage": 0, "locators": [], "rowids": 0}
    if not manifest.is_file():
        # its records are frozen (the plan holds a snapshot): a collection with
        # records and no manifest cannot say whether the seeder served it
        raise PinRefused(f"pin-run: {manifest} is not there, and the collection holds records: whether the "
                         f"seeder served it is not known; nothing written")
    try:
        con = sqlite3.connect(f"file:{manifest.as_posix()}?mode=ro", uri=True, timeout=10)
    except sqlite3.Error as e:
        raise PinRefused(f"pin-run: {manifest} could not be opened ({e}): whether the seeder served it is "
                         f"not known; nothing written") from None
    con.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "control" in tables:
            from app.share import seeder
            row = con.execute("SELECT value FROM control WHERE key=?", (seeder.CONTROL_KEY,)).fetchone()
            out["served"] = row["value"] if row else None
        like = cov.shard_id(codex, "").replace("%", r"\%").replace("_", r"\_") + "%"
        for t in ("coverage", "coverage_shards"):
            if t in tables:
                out["coverage"] += con.execute(f"SELECT COUNT(*) FROM {t} WHERE shard LIKE ? ESCAPE '\\'",
                                               (like,)).fetchone()[0]
        if "documents" in tables:
            # the rowid high-water, a B-tree's last page: a COUNT(*) reads every
            # row of wikidata's 75.9 M for a number the plan only shows
            top = con.execute("SELECT MAX(rowid) FROM documents").fetchone()[0] or 0
            out["rowids"] = int(top)
            step = max(1, top // SAMPLE_ROWS)
            ids = list(range(1, top + 1, step))[:SAMPLE_ROWS]
            for i in range(0, len(ids), 500):
                part = ids[i:i + 500]
                out["locators"] += [r[0] for r in con.execute(
                    f"SELECT path FROM documents WHERE rowid IN ({','.join('?' * len(part))})", part)]
    except sqlite3.Error as e:
        raise PinRefused(f"pin-run: {manifest} could not be read ({e}): whether the seeder served it is not "
                         f"known; nothing written") from None
    finally:
        con.close()
    return out


def _naming(root: Path, name: str, collection_id: str) -> list[str]:
    """The other held collections whose Codex names `collection_id` (an
    annotations collection's target, a daughter's mother, a sister's)."""
    from . import collection as col
    hexid = collection_id.split(":", 1)[-1]
    out = []
    # every Codex FILE under the root, read as bytes — those `_held` cannot
    # load too (it skips them): one that cannot be read refuses
    for d in sorted(Path(root).iterdir()) if Path(root).is_dir() else []:
        if d.name == name:
            continue
        p = d / col.SHARD_DIR / col.CODEX_FILE
        if not p.exists() and not p.is_symlink():
            continue
        try:
            raw = p.read_bytes()
        except OSError as e:
            raise PinRefused(f"pin-run: {p} could not be read ({type(e).__name__}: {e}), so whether {d.name} "
                             f"names {collection_id} is not known; nothing written") from None
        if hexid.encode() in raw:
            out.append(d.name)
    return out


def _run_evidence(root: Path, name: str, codex: Codex, facts: dict[str, Any]) -> dict[str, Any]:
    """The runs that say which run the records were read in: the manifest's
    locators (a sample), the line carry's source as this node resolves it,
    and the collection's own file."""
    from app.engines import collections as collections_mod

    from . import collection as col
    from . import origin_run
    plugin = collections_mod.plugin_at(collections_mod.PLUGIN_REGISTRY.get(codex.plugin), codex.parser.version)
    run_of = getattr(plugin, "run_of_locator", None)
    seen: dict[str, int] = {}
    for loc in facts["locators"]:
        got = run_of(str(loc)) if callable(run_of) else None
        if got:
            seen[got] = seen.get(got, 0) + 1
    out: dict[str, Any] = {"manifest": seen, "sampled": len(facts["locators"])}
    try:
        marker = json.loads((root / name / "state" / "line-carry.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        marker = None
    if marker and marker.get("to") == codex.collection_id:
        try:
            src_name, src = col.resolve(root, str(marker.get("from")))
        except CodexError:
            src_name = src = None
        if src is not None:
            out["carried_from"] = {"name": src_name, "run": origin_run.held_run(root, src_name, src)}
    out["file"] = origin_run.stated_run(name)
    return out


def _decide_run(given: str | None, evidence: dict[str, Any]) -> tuple[str, list[str]]:
    """The run, and why — or a refusal where the evidence disagrees or says
    nothing."""
    said: dict[str, str] = {}
    manifest = evidence.get("manifest") or {}
    if len(manifest) > 1:
        raise PinRefused(f"pin-run: the manifest's locators name {len(manifest)} runs "
                         f"({', '.join(sorted(manifest))}): its records were not read in one run")
    if manifest:
        said["the manifest's locators"] = next(iter(manifest))
    carried = (evidence.get("carried_from") or {}).get("run")
    if carried:
        said[f"the run {evidence['carried_from']['name']}'s records were read in (the line carry's source)"] = carried
    if evidence.get("file"):
        said["the collection file's `snapshot`"] = evidence["file"]
    if given:
        said["--run"] = given
    runs = set(said.values())
    if len(runs) > 1:
        raise PinRefused("pin-run: the run is said differently — "
                         + "; ".join(f"{k}: {v}" for k, v in said.items())
                         + ". A Codex names the run its records were read in, and nothing is pinned")
    if not runs:
        raise PinRefused("pin-run: nothing says which run its records were read in — no locator of its "
                         "manifest names a run, no line carry names a source, its file has no `snapshot`. "
                         "Give --run <YYYYMMDD>")
    return runs.pop(), [f"{k}: {v}" for k, v in said.items()]


def under_way(root, ref: str) -> dict[str, Any] | None:
    """The marker of a pin begun and not done (`apply` finishes it), else
    None — read only."""
    from . import collection as col
    name, _ = col.resolve(Path(root), ref)
    try:
        body = json.loads((Path(root) / name / "state" / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return body if isinstance(body, dict) and body.get("step") != "done" else None


def plan(root, ref: str, *, run: str | None = None) -> dict[str, Any]:
    """Everything checked, nothing written: what `apply` would do."""
    from app.acquire.specs import ACQUIRE_REGISTRY

    from . import collection as col
    from . import origin_run
    from . import shard as shard_mod
    from .seed import latest_snapshot
    root = Path(root)
    name, codex = col.resolve(root, ref)
    if origin_run.named_run(codex) is not None:
        raise PinRefused(f"pin-run: {name}'s Codex names run {origin_run.named_run(codex)} already")
    # ANOTHER CHANGE UNDER WAY (app/hold/change.py): its journal is a `past`
    # row the sweep passes over (`_known`), so it is asked here
    from . import change
    busy = change.under_way(root, name, but="pin-run")
    if busy:
        raise PinRefused(f"pin-run: {name}: {busy[0]}; nothing written")
    if not origin_run.spec_dated(ACQUIRE_REGISTRY.get(codex.plugin)):
        raise PinRefused(f"pin-run: {codex.plugin}'s origin publishes no dated dumps; there is no run to name")
    # ANYTHING PUBLISHED OR SHARED IS SUPERSEDED, NEVER REWRITTEN (01 promise 8)
    from app.engines import collections as collections_mod
    why: list[str] = []
    try:
        import tomllib
        raw = tomllib.loads((collections_mod.collections_dir() / f"{name}.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise PinRefused(f"pin-run: {name}'s collection file cannot be read ({e}): whether it is shared "
                         f"is not known") from None
    if raw.get("codex") != codex.collection_id:
        raise PinRefused(f"pin-run: {name}'s file names {raw.get('codex')}, its SHARD {codex.collection_id}")
    if raw.get("share"):
        why.append("its file says share = true")
    state = root / name / "state"
    facts = _manifest_facts(state / "manifest.sqlite", codex)
    if facts["served"]:
        why.append(f"the seeder served it ({facts['served'][:80]})")
    if facts["coverage"]:
        why.append(f"{facts['coverage']} coverage row(s) under its id")
    ran = _publisher_ran(name)
    if ran:
        why.append(f"the publisher made a pass for it ({ran[:80]})")
    n = _published_attestations(codex.collection_id)
    if n:
        why.append(f"this node published {n} attestation(s) of it")
    from .certify import pointer_path
    if pointer_path(root, name, codex).is_file():
        why.append("a certifier's pointer names it")
    from .anchor import state_path as anchor_path
    if anchor_path(root, name, codex).is_file():
        why.append("a certifier's anchor names it")
    from app.share.fetch import CHAIN
    if (state / CHAIN / f"{shard_mod._hex(codex.collection_id)}.json").is_file():
        why.append("it was fetched from a peer (state/chain names it)")
    named = _naming(root, name, codex.collection_id)
    if named:
        why.append(f"{', '.join(named)} name(s) its id")
    if why:
        raise PinRefused(f"pin-run: {name} may be held elsewhere — {'; '.join(why)}. A collection a peer "
                         f"may hold is superseded (a new collection, carried), never rewritten in place")
    evidence = _run_evidence(root, name, codex, facts)
    run, said = _decide_run(run, evidence)
    new = corrected(codex, run)
    # WHAT NAMES THE ID FROM OUTSIDE ITS FOLDER AND FOLLOWS IT (2026-12-19):
    # platform.toml's quarantine_in_use_before and the users tab's hide lists
    # (07 §7.4, by collection id) — the copy and what a reader may see are the
    # same after the pin. Until this, neither was looked at: the pin dropped a
    # copy out of "in use before", and showed a hidden collection to the
    # readers it was hidden from. A file its writer cannot rewrite refuses here
    from . import refit
    ids = {codex.collection_id: new.collection_id}
    listed = refit._quarantine_listed(ids)
    hides, unread = refit._hides_of(ids)
    for refusal in (refit._quarantine_refusal(listed), unread):
        if refusal:
            raise PinRefused(f"pin-run: {name}: {refusal}; nothing written")
    shard_dir = col.shard_dir_of(root, name)
    snap = latest_snapshot(root, name)
    snaps = sorted(p for p in (shard_dir / "snapshots").glob("*.json") if not p.name.endswith(".sig.json"))
    if len(snaps) != 1:
        raise PinRefused(f"pin-run: {name} holds {len(snaps)} snapshots; only a first, alone, is frozen "
                         f"again here")
    if snap.previous is not None or snap.origin_run is not None or snap.collection_id != codex.collection_id:
        raise PinRefused(f"pin-run: {name}'s snapshot {snap.snapshot_id} is not its Codex's first, naming no run")
    attest = root / name / "state" / "attestations" / shard_mod._hex(codex.collection_id)
    sidecar = shard_dir / shard_mod.snapshot_sig_path(snap.snapshot_id)
    # EVERY FILE NAMING THE OLD ID, BEFORE ANYTHING IS WRITTEN: each one this
    # pass rewrites, re-points or removes, or the pin is refused naming it
    import time
    t0 = time.monotonic()
    naming, not_swept = _sweep(root, name, codex.collection_id, with_skipped=True)
    kinds = {rel: _known(root, name, rel, codex.collection_id, snap.snapshot_id) for rel in naming}
    unknown = sorted(rel for rel, k in kinds.items() if k is None)
    if unknown:
        raise PinRefused(f"pin-run: {', '.join(unknown[:5])}{' …' if len(unknown) > 5 else ''} "
                         f"name(s) {codex.collection_id}, and this pass does not know what "
                         f"{'they are' if len(unknown) > 1 else 'it is'}: nothing written. Read "
                         f"{'them' if len(unknown) > 1 else 'it'}; a file the pin must not break is "
                         f"a reason to carry to a fresh `.next` instead")
    swept_s = time.monotonic() - t0
    dump = _dump_of(root, name, new, run)
    tried = root / name / "state" / _ORIGIN_TRIED
    return {"collection": name, "from": codex.collection_id, "to": new.collection_id, "run": run,
            "run_said_by": said, "snapshot": {"id": snap.snapshot_id, "hash": snap.hash,
                                              "bytes": snaps[0].stat().st_size,
                                              "parts": len(snap.shards), "records": snap.records},
            "space_id": {"from": codex.space_id, "to": new.space_id},
            "removed": {"sidecar": str(sidecar) if sidecar.is_file() else None,
                        "attestations": sorted(str(p) for p in attest.glob("*.json")) if attest.is_dir() else [],
                        "origin_attempt": str(tried) if tried.is_file() else None},
            "naming": {rel: kinds[rel] for rel in sorted(kinds)}, "swept_s": round(swept_s, 3),
            "not_swept": not_swept, "quarantine": listed is not None, "hides": hides,
            "dump": dump, "rowids": facts["rowids"],
            "evidence": {k: v for k, v in evidence.items() if k != "locators"}}


#: the state note of a records-vs-origin that could not run (app/hold/copy_state.py
#: ORIGIN_TRIED) — on wikidata.next, the step-6 check's: the defect itself
_ORIGIN_TRIED = "origin-check.json"
#: ... and the operator's acknowledgement of one (ORIGIN_ACK)
_ORIGIN_ACK = "origin-ack.json"


#: the scheduled check's own files (app/node/scheduled_checks.py)
_SCHEDULED = ("scheduled-check.json", "scheduled-check.started.json", "scheduled-check.stderr")
#: what a handling starts with when the pin removes the file
REMOVED = "removed"
#: ... when the file stays as it is, the old id in it: the operator's
#: acknowledgement of the terms text (`hold collection ack`, 04 §4.4)
KEPT = "kept"
_ACK = "ack.json"
#: ... and when it signs a rage-settings file again
RESIGNED = "signed again"


def _known(root: Path, name: str, rel: str, old: str, sid: str) -> str | None:
    """What this pass does with a file of the collection naming the old id
    (`rel` from the collection's folder; the module docstring's table), or
    None for a file it does not know. A file it must not rewrite refuses."""
    from . import carry as carry_mod
    from . import line_carry, update_state
    from . import records as rec
    from . import shard as shard_mod
    from .cascade import PUBLISHED_DIR
    hexid = shard_mod._hex(old)
    known = {
        "shard/codex.json": "rewritten: the corrected Codex",
        f"shard/{shard_mod.snapshot_path(sid)}": "written again: collection_id and origin_run",
        f"shard/{shard_mod.snapshot_sig_path(sid)}": "replaced: this peer's signature of the new snapshot",
        f"state/{PUBLISHED_DIR}/{sid}.json": "written again by the signature",
        f"state/{rec.BUILD}/{rec.STAGING_CLAIM}": "re-pointed",
        f"state/{carry_mod.MARKER}": "re-pointed",
        f"state/{line_carry.MARKER}": "re-pointed",
        f"state/{_ORIGIN_TRIED}": f"{REMOVED}: an origin check that could not run, of the Codex replaced",
        f"state/{_ORIGIN_ACK}": f"{REMOVED}: the operator's acknowledgement of the Codex replaced — given "
                                f"again, if wanted, after the checks",
        "state/calibration.json": f"{REMOVED}: a gate statement made under the old id — the gate runs again "
                                  f"before any embed resumes (a carry carries none)",
        f"state/{_ACK}": f"{KEPT}: the operator's acknowledgement of the terms text, which the pin does not "
                         f"change — an acknowledgement is of a text (04 §4.4), its id a record of the Codex "
                         f"it was read under",
    }
    known.update({f"state/{f}": f"{REMOVED}: the scheduled check of the Codex replaced; the new snapshot is due"
                  for f in _SCHEDULED})
    if rel in known:
        return known[rel]
    if rel.startswith(f"state/attestations/{hexid}/"):
        return f"{REMOVED}: an attestation of the Codex replaced (the checks are run again)"
    if rel.startswith("state/calibration/") and rel.endswith(".json"):
        return (f"{REMOVED}: a gate statement made under the old id — the gate runs again before any embed "
                f"resumes (a carry carries none; a statement of the space another collection made is kept)")
    if rel == f"state/{update_state.FILE}":
        mk = update_state.read(root, name) or {}
        if mk.get("step") == "due" and not mk.get("moved"):
            return f"{REMOVED}: an update of the Codex replaced that had done nothing (step due)"
        raise PinRefused(f"pin-run: {name}'s update of the old Codex is under way (step {mk.get('step')!r}, "
                         f"state/{update_state.FILE}): finish or abandon it first; nothing written")
    if rel.startswith("shard/rage-settings/") and rel.endswith(".json"):
        return (f"{RESIGNED}: this node's RAGE settings for the new id, the entries kept (refused at the pin if "
                f"another peer signed them)")
    # WHAT NAMES AN ID THE COLLECTION HAD, BY DESIGN (the table's `past` rows,
    # app/collection_files.toml `id_change`): another verb's journal — a
    # refit's names the id it gave, which is the one the pin replaces — what
    # a refit set aside, a discarded snapshot, the admitted predecessors.
    # Until stage 4 the pin refused a collection once refit for that file.
    # One under way is refused in `plan` (`change.under_way`)
    from . import change
    if change.by_design(rel):
        return f"{KEPT}: names an id the collection had, by design ({change.word(rel)[1]})"
    return None


def _dump_of(root: Path, name: str, codex: Codex, run: str) -> dict[str, Any]:
    """Where the run's files are in the corpus (what records-vs-origin reads)."""
    from app.acquire.specs import ACQUIRE_REGISTRY

    from . import origin_run
    base = root / name / "origin"
    files = [f["rel_path"] for f in origin_run.run_files(ACQUIRE_REGISTRY[codex.plugin], run)]
    held = {f: (base / f).is_file() for f in files}
    return {"files": files, "held": sorted(f for f, ok in held.items() if ok),
            "missing": sorted(f for f, ok in held.items() if not ok)}


# ---- the snapshot, spliced ---------------------------------------------------

_KIND = b'"kind":"louise-snapshot"'
_CHUNK = 8 << 20


def splice(src: Path, dst: Path, *, old_id: str, new_id: str, run: str) -> str:
    """`src`'s bytes with `collection_id` replaced and `origin_run` written
    in canonical JSON's place for it (after `kind`, before `previous`),
    streamed to `dst`; its hash. Refused unless `src` is canonical and
    names `old_id` and no run."""
    head = b'{"collection_id":' + json.dumps(old_id).encode() + b","
    with open(src, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as raw:
        if raw[:len(head)] != head or raw[-1:] != b"}":
            raise PinRefused(f"pin-run: {src.name} is not a canonical snapshot of {old_id}")
        at = raw.rfind(b',"previous":')
        if at < 0 or raw[max(0, at - len(_KIND)):at] != _KIND:
            raise PinRefused(f"pin-run: {src.name} names a run already, or is not canonical")
        h = hashlib.sha256()
        tmp = dst.with_name(dst.name + ".tmp")
        with open(tmp, "wb") as out:
            def put(b: bytes) -> None:
                h.update(b)
                out.write(b)
            put(b'{"collection_id":' + json.dumps(new_id).encode() + b",")
            for i in range(len(head), at, _CHUNK):
                put(raw[i:min(i + _CHUNK, at)])
            put(b',"origin_run":' + json.dumps(str(run)).encode())
            for i in range(at, len(raw), _CHUNK):
                put(raw[i:min(i + _CHUNK, len(raw))])
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, dst)
    return "sha256:" + h.hexdigest()


def _held_to(root: Path, name: str, new: Codex, path: Path, run: str, old_hash: str) -> None:
    """The spliced snapshot is the one `snapshot create` makes for the new
    Codex: its parts the build database's, its members the new Codex's,
    its run, its predecessor none."""
    from . import snapshot as sn
    from .codex import container_of
    got = sn.load(path)
    shard_dir = root / name / "shard"
    files = sn._files(shard_dir, new, got.snapshot_id)
    con = sqlite3.connect(f"file:{(root / name / 'state' / 'build' / '.build' / 'build.db').as_posix()}?mode=ro",
                          uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in con.execute("SELECT * FROM shards ORDER BY slice, n")]
    finally:
        con.close()
    want = sorted((r["slice"], r["n"], r["root"], r["records_root"], r["chunks_root"], r["records"],
                   r["chunks"], r["bytes"], r["first_native_id"], r["last_native_id"]) for r in rows)
    have = sorted((s.slice, s.n, s.root, s.records_root, s.chunks_root, s.records, s.chunks, s.bytes,
                   s.first_id, s.last_id) for s in got.shards)
    bad = []
    if got.collection_id != new.collection_id or got.origin_run != run or got.previous is not None:
        bad.append("its identity, run or predecessor")
    if want != have:
        bad.append("its parts are not the build database's")
    if files != got.files:
        bad.append("its members are not the ones the new Codex names")
    if any(s.container != container_of(new) for s in got.shards):
        bad.append("its parts' container")
    if bad:
        path.unlink(missing_ok=True)
        raise PinRefused(f"pin-run: the snapshot again is not {name}'s for the new Codex ({'; '.join(bad)}); "
                         f"withdrawn, nothing else changed")


# ---- the pass -----------------------------------------------------------------

def _write_json(p: Path, body: dict[str, Any]) -> None:
    """As the markers are written: sorted keys, whole, renamed into place."""
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(body, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


def _repoint_json(p: Path, old: str, new: str, extra: Callable[[dict], dict] | None = None) -> bool:
    try:
        body = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(body, dict):
        return False
    out = {k: (new if v == old else v) for k, v in body.items()}
    if extra is not None:
        out = extra(out)
    if out == body:
        return False
    _write_json(p, out)
    return True


def _repoint_manifest(manifest: Path, old: str, new: str) -> list[str]:
    """The manifest's cursors that name `old` (a carry's pair) name `new`."""
    if not manifest.is_file():
        return []
    con = sqlite3.connect(manifest, timeout=60, isolation_level=None)
    try:
        from app.store import db
        db.wal(con)
        con.execute("BEGIN IMMEDIATE")
        moved = []
        for key, value in con.execute("SELECT key, value FROM control WHERE value LIKE ?",
                                      (f"%{old}%",)).fetchall():
            con.execute("UPDATE control SET value=? WHERE key=?", (str(value).replace(old, new), key))
            moved.append(key)
        con.execute("COMMIT")
        return moved
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def _repoint_file(name: str, old: str, new: str) -> None:
    """The collection file's `codex = "<old>"` line, the only line naming it."""
    from app.engines import collections as collections_mod
    p = collections_mod.collections_dir() / f"{name}.toml"
    lines = p.read_text(encoding="utf-8").splitlines(keepends=True)

    def naming(cid: str) -> list[int]:
        return [i for i, ln in enumerate(lines) if ln.replace(" ", "").startswith(f'codex="{cid}"')]
    hits = naming(old)
    if not hits and len(naming(new)) == 1:
        return                                          # a step done before
    if len(hits) != 1:
        raise PinRefused(f"pin-run: {p} does not name {old} on one `codex` line")
    lines[hits[0]] = lines[hits[0]].replace(old, new)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text("".join(lines), encoding="utf-8")
    os.replace(tmp, p)


def _not_swept(rel: str) -> str | None:
    parts = rel.split("/")
    if parts[:2] in (["shard", "records"], ["shard", "figures"]):
        return "record parts and figures containers"
    for suffix, kind in _NOT_SWEPT.items():
        if rel.endswith(suffix):
            return kind
    return None


def _names(p: Path, needle: bytes) -> bool:
    """`needle` anywhere in the file, read in pieces (a piece's tail kept so
    a match across two is found)."""
    keep = len(needle) - 1
    tail = b""
    with open(p, "rb") as f:
        while True:
            piece = f.read(_SWEEP_PIECE)
            if not piece:
                return False
            if needle in tail + piece:
                return True
            tail = piece[-keep:] if keep else b""


def _sweep(root: Path, name: str, old: str, *, with_skipped: bool = False):
    """Every file of the collection's `shard/` and `state/` naming `old`
    (paths from its folder), whatever its size; a file that cannot be read
    refuses. With `with_skipped`, also {kind: how many} of the files not read
    (`_NOT_SWEPT`). THE SWEEP IS `change.naming`'s since stage 4 (one read,
    by threads, for every identity asked); this is its one-identity form and
    the pinned run's own words for a file that cannot be read."""
    from . import change
    try:
        hits, skipped = change.naming(root, name, [old], with_skipped=True)
    except change.Unreadable as e:
        raise PinRefused(f"pin-run: {e.path} could not be read ({e.why}), so whether it "
                         f"names {old} is not known; nothing written") from None
    return (hits[old], skipped) if with_skipped else hits[old]


class _Journal:
    """`state/pin-run.json` behind THE ONE STEP's four calls (app/hold/step.py):
    its format is its own — `step` is the last one done, of STEPS. Written
    first by `apply`; closed (`step: "done"`, the file kept: it says which
    run the collection was pinned to) by the frame, once nothing names the
    old id."""

    def __init__(self, marker: Path, body: dict) -> None:
        self.marker, self.body = marker, body

    def open(self) -> None:
        _write_json(self.marker, self.body)

    def done(self, key: str) -> bool | None:
        return True if STEPS.index(self.body["step"]) >= STEPS.index(key) else None

    def mark(self, key: str, result: Any) -> None:
        self.body["step"] = key
        _write_json(self.marker, self.body)

    def close(self) -> None:
        self.mark("done", None)


def apply(root, ref: str, *, run: str | None = None, key=None, now: str,
          log: Callable[[str], None] = print) -> dict[str, Any]:
    """`plan`, then each step (module docstring). The caller holds the
    collection's write lock."""
    from . import cascade
    from . import collection as col
    from . import records as rec
    from . import shard as shard_mod
    from . import snapshot as sn
    root = Path(root)
    name, held = col.resolve(root, ref)
    marker = root / name / "state" / MARKER
    body = json.loads(marker.read_text(encoding="utf-8")) if marker.is_file() else None
    if body is not None and body.get("step") == "done":
        log(f"[pin-run] {name}: pinned to run {body['run']} already ({body['to'][:23]}…)")
        return body
    if body is None:
        p = plan(root, ref, run=run)
        # a RAGE settings file is signed again only by the key that signed it
        for rel, action in p["naming"].items():
            if action.startswith(RESIGNED):
                _resignable(root / name / rel, key)
        body = {"collection": name, "from": p["from"], "to": p["to"], "run": p["run"],
                "snapshot_id": p["snapshot"]["id"], "from_snapshot": p["snapshot"]["hash"],
                "removed": p["removed"], "naming": p["naming"], "step": "begun"}
        _write_json(marker, body)
        log(f"[pin-run] {name}: {p['from'][:23]}… -> {p['to'][:23]}…, run {p['run']} "
            f"({'; '.join(p['run_said_by'])})")
    old, run = body["from"], body["run"]
    if held.collection_id not in (old, body["to"]):
        raise PinRefused(f"pin-run: {name} holds {held.collection_id}, and {marker} names {old}")
    old_codex = held if held.collection_id == old else None
    shard_dir = col.shard_dir_of(root, name)
    sid = body["snapshot_id"]
    snap_p = shard_dir / shard_mod.snapshot_path(sid)
    sig_p = shard_dir / shard_mod.snapshot_sig_path(sid)
    pinned = shard_dir / "snapshots" / f"{sid}.json.pinned"

    new = corrected(old_codex, run) if old_codex is not None else held
    if new.collection_id != body["to"]:
        raise PinRefused(f"pin-run: the corrected Codex is {new.collection_id}, {marker} names {body['to']}")

    # 2. THE SNAPSHOT AGAIN, beside the old one until the swap
    def snapshot(_d) -> bool:
        h = splice(snap_p, pinned, old_id=old, new_id=new.collection_id, run=run)
        _held_to(root, name, new, pinned, run, body["from_snapshot"])
        body["to_snapshot"] = h
        log(f"[pin-run] {name}: snapshot {sid} written again for the new Codex, run {run} ({h[:23]}…)")
        return True

    # 3a. THE CODEX AND THE FILE: from here the name holds the new collection
    def codex(_d) -> bool:
        cp = shard_dir / col.CODEX_FILE
        tmp = cp.with_name(cp.name + ".tmp")
        tmp.write_bytes(new.canonical())
        os.replace(tmp, cp)
        _repoint_file(name, old, new.collection_id)
        log(f"[pin-run] {name}: codex.json and collections/{name}.toml name {new.collection_id}")
        return True

    # 3b. EVERYTHING THAT NAMED THE OLD ONE
    def state_(_d) -> bool:
        if pinned.is_file():
            os.replace(pinned, snap_p)
        sig_p.unlink(missing_ok=True)
        cascade.published_path(root, name, sid).unlink(missing_ok=True)
        state = root / name / "state"
        claim = state / rec.BUILD / rec.STAGING_CLAIM
        moved = [str(claim.relative_to(root / name))] if _repoint_json(claim, old, new.collection_id) else []
        from . import carry as carry_mod
        from . import line_carry
        if _repoint_json(state / carry_mod.MARKER, old, new.collection_id):
            moved.append(f"state/{carry_mod.MARKER}")

        def to_snapshot(b: dict) -> dict:
            if isinstance(b.get("to_snapshot"), dict) and b["to_snapshot"].get("id") == sid:
                return {**b, "to_snapshot": {**b["to_snapshot"], "hash": body["to_snapshot"]}}
            return b
        if _repoint_json(state / line_carry.MARKER, old, new.collection_id, to_snapshot):
            moved.append(f"state/{line_carry.MARKER}")
        moved += [f"manifest control {k}" for k in _repoint_manifest(state / "manifest.sqlite", old,
                                                                     new.collection_id)]
        # outside the folder, each through its writer, each repeatable
        from . import refit
        if refit._rekey_quarantine(refit._quarantine_listed({old: new.collection_id}), log):
            moved.append("platform.toml quarantine_in_use_before")
        moved += [f"users.toml hide lists of {entry}"
                  for entry in refit._follow_hides({old: new.collection_id}, log, tag="pin-run")]
        attest = state / "attestations" / shard_mod._hex(old)
        gone = 0
        if attest.is_dir():
            for p in sorted(attest.rglob("*"), reverse=True):
                if p.is_dir():
                    p.rmdir()
                else:
                    p.unlink()
                    gone += p.suffix == ".json"
            attest.rmdir()
        # what the plan found naming the old id that goes (the module
        # docstring's table: the step-6 check's origin note, gate statements
        # made under the old id, the replaced Codex's scheduled check, an
        # update that had done nothing) and what is signed again
        for rel, action in sorted((body.get("naming") or {}).items()):
            f = root / name / rel
            if rel.startswith("state/attestations/"):
                continue                                  # above, with their folder
            if action.startswith(REMOVED):
                if f.is_file():
                    f.unlink()
                    moved.append(f"{rel} removed")
            elif action.startswith(RESIGNED) and f.is_file() and _resign_rage(f, old, new.collection_id, key):
                moved.append(f"{rel} signed again")
        body["moved"], body["attestations_removed"] = moved, gone
        log(f"[pin-run] {name}: re-pointed {', '.join(moved) or 'nothing'}; {gone} attestation(s) of the "
            f"old id removed (they attest a Codex no longer held)")
        return True

    # 3c. SIGNED, and its published marker beside it (sign_snapshot writes it)
    def signed_(_d) -> bool:
        mine = sn.load(snap_p)
        signed = 0
        if key is not None:
            sn.sign_snapshot(root, name, _CountedSnapshot(mine, _delta_counts(mine)),
                             key, now=now)
            signed = 1
        else:
            log(f"[pin-run] {name}: no node key — snapshot {sid} unsigned")
        body["signatures"] = signed
        return True

    # 4. NOTHING NAMES THE OLD ONE, in its folder (`change.whole`: THE
    # post-condition, app/hold/change.py) nor outside it (app/collection_refs.toml;
    # `change.outside_left`) — asked by THE ONE STEP (app/hold/step.py) with
    # what every remake is held to, the journal kept where one does not hold
    from . import step
    kept = {rel for rel, action in (body.get("naming") or {}).items() if str(action).startswith(KEPT)}
    step.run(step.Plan(
        verb="pin-run", said=f"pin-run: {name}", root=root, start=(name,), end=(name,),
        journal=_Journal(marker, body),
        acts=(step.Act("snapshot", snapshot), step.Act("codex", codex), step.Act("state", state_),
              step.Act("signed", signed_)),
        was=(step.Was(name, old, kept=lambda: kept),), ids={old: new.collection_id}, error=PinRefused))
    log(f"[pin-run] {name}: done — {new.collection_id}, snapshot {sid} names run {run}. Before use: "
        f"`hold check {name} --checks roots,records,chunks,records-vs-origin,vectors-sample`")
    return body


def _resignable(path: Path, key) -> None:
    """Refused unless this node's key signed the RAGE settings file at
    `path` (a peer's measurement is not this node's to sign again)."""
    from . import envelope as env
    from . import rage_settings
    body = rage_settings.read(path)
    if key is None or body["key"] != env.key_text(key.verify_key):
        raise PinRefused(f"pin-run: {path} holds RAGE settings for the old id that "
                         f"{'no node key here can sign again' if key is None else 'another peer signed'}; "
                         f"nothing written")


def _resign_rage(path: Path, old: str, new: str, key, *, space: tuple[str, str] | None = None) -> bool:
    """This node's RAGE settings at `path`, its entries and time as they
    were, signed for `new` (rage_settings.record's body and envelope).

    `space`: (the old space, the new one) where the change of id moves the
    space too — a refit of the layers; a pin moves none. 09 §9.19: a file
    naming another collection OR SPACE is set aside by every reader, so a
    file signed for the new id with the old space in it is one nobody
    takes. Until 2026-12-19 a refit wrote exactly that: the card's measured
    batch and concurrency stopped applying after it. The settings are
    RAGE's, never the space's (§9.19), and the gate measures them before a
    batched answer is written: they follow the collection."""
    from . import envelope as env
    from . import rage_settings
    from .codex import canonical_json
    body = rage_settings.read(path)
    if body["collection_id"] != old:
        return False
    _resignable(path, key)
    moved = {"collection_id": new}
    if space is not None and body["space_id"] == space[0]:
        moved["space_id"] = space[1]
    envelope = env.sign(rage_settings.DOMAIN, {**body, **moved}, key)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_bytes(canonical_json(envelope))
    os.replace(tmp, path)
    return True


def _delta_counts(snap) -> tuple[int, int, int] | None:
    """The delta's counts for the published marker, as `snapshot create`'s
    in-memory snapshot gives them: a first snapshot adds every record and
    changes none. None for any other (a loaded snapshot's delta is left
    in its file)."""
    if snap.previous is None:
        return (snap.records, 0, 0)
    return None


class _CountedSnapshot:
    """A loaded snapshot whose delta answers its counts without being read
    (`cascade._delta_counts` takes `len` of each list)."""

    def __init__(self, snap, counts: tuple[int, int, int] | None):
        self._snap = snap
        self.delta = (SimpleNamespace(added=range(counts[0]), changed=range(counts[1]),
                                      tombstoned=range(counts[2])) if counts else snap.delta)

    def __getattr__(self, k: str):
        return getattr(self._snap, k)
