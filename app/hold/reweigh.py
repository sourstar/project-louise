"""`hold collection refit-weights --was OLD --weights NEW` — every held
collection whose encoder is the weights file OLD adopts NEW IN PLACE, where
NEW is OLD with other descriptive metadata and every tensor byte for byte
(amendment A1m; operator, 2026-12-14: "transform in place (like re-creating
but without another copy) any nemo collection regenerating whatever checksum
you need to regenerate to adopt seamlessly the 3.5.1 nemo embedder (same
vector space as the old one). The node can stay down for the time you need
to do it").

THE PROOF, before anything (`prove`): both files are GGUFs of one version
whose tensor infos are equal byte for byte, whose data regions hash the
same, and whose keys outside the descriptive `general.*` families
(tools/gguf_rename.py `is_descriptive`: a name, a version, base models — no
engine reads them to compute) are equal in order, type and value. So the
encoder is the same function and every vector held is the vector NEW gives.
The weights digest is a file's bytes (09 §9.3), so it moves, and with it
`space_id` and `collection_id`: 09 §9.3 is followed, not amended — every
checksum that names the weights is regenerated, nothing is embedded again.

THE FAMILY (`family`): the held collections whose encoder (or query encoder)
is OLD, and every held collection that names one of them by id or space
(a truncated sister's `derived_from` and `derivation.from`, a step-sister's
`step_of`, a daughter's `continues`), in the order that puts the named
before the naming. An annotations collection naming one is re-keyed as the
offline refit re-keys one (`refit.rekey_annotations`); any other naming
refuses.

PER MEMBER, each step recorded in `state/refit-family.json` (in every
member, written before the first write; the worker refuses a collection
holding it, `refit.boot_refusal`), so a rerun goes on where a crash stopped:
  codex       the new Codex (the old bytes kept under shard/.replaced/<id>/);
  calibration the member's header names the new weights (the tensors and
              the Codex's hashes of them untouched) and its statement is
              signed again for the new space;
  seals       each seals member names the new id;
  snapshots   EVERY snapshot written again (the chain kept): the new id, the
              new `previous`, the new members' roots; the delta spliced in
              byte for byte, never parsed; each signed; the old set aside;
  rage        this node's RAGE settings signed for the new id and space;
  bundles     this node's own bundles re-keyed IN PLACE: a new header and
              signature, the vectors and possession files renamed into the
              new bundle's directory (no byte copied), the coverage rows
              following them; another producer's, set aside;
  identity    the offline refit's re-key (`refit.rekey`): the collection
              file, the manifest's pin, coverage KEPT under the new shard
              ids, this node's attestations over the latest snapshot signed
              again, everything else naming the old id done as
              `refit.disposition` says; then the same for each member it
              names (its sister's or source's old id); an update whose
              snapshot is made and embedded (step `old-run` or `done`)
              re-pointed to the new id (`_update_fate`);
  spaces      what names only an old space or the old weights — the old
              run's per-run gate statements and scheduled check, the
              seeder's served tree, a CPU reference kept under the
              collection's state before the node's store — set aside
              (`_space_fate`): the worker gates the new run, the seeder
              serves again, the gate reads the store;
  others      the annotations collections naming it, re-keyed;
  reference   the CPU reference files of the old weights copied (never
              linked) into the new weights' store, for `hold embedder
              cpu-reference` to carry by its sixteen fingerprint answers.

What the worker does at restart: gates its run for the new space (the old
space's calibration statements set aside), as after any refit.

THE STANDARD ALTERNATIVE (do not reinvent): 09 §9.3's weights digest over
the tensors alone (as safetensors' own `__metadata__` is outside a
tensor's bytes) would make a rename no change at all; it is a format change
for every collection held, written down here for when a second rename comes.
"""
from __future__ import annotations

import dataclasses
import hashlib
import importlib
import json
import os
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from . import refit as rf
from .codex import Codex, CodexError, canonical_json

MARKER = rf.FAMILY_MARKER
JOURNAL = rf.BUNDLE_JOURNAL
KIND = "louise-refit-weights"
STEPS = ("codex", "calibration", "seals", "snapshots", "rage", "bundles", "identity", "spaces", "others",
         "reference")
#: an update of the old Codex whose snapshot is made and embedded: the
#: weights change nothing it did or will do (`_update_fate`)
CARRIED_UPDATE_STEPS = ("old-run", "done")
#: where a collection kept its CPU references before the node's store
#: (2026-11-06; `cpu_reference.legacy_directory`): nothing resolves there
LEGACY_REFERENCE = "state/cpu-reference/"
#: threads hashing files (the two GGUFs; bundles' members)
READERS = 8
PIECE = 8 << 20
#: the Codex fields a weights refit may change: the encoders' weights and
#: labels, and the ids by which a member names another
ALLOWED = frozenset({
    "space.encoder.weights", "space.encoder.label", "space.query.encoder.weights", "space.query.encoder.label",
    "derived_from", "space_from", "continues", "replaces.codex", "derivation.from", "step_of.collection_id",
    "step_of.method.model.weights"})


class ReweighRefused(CodexError):
    """A rule stands in the way; nothing was written (exit 2)."""
    exit_code = 2


def _refused(why: str, code: int = 2) -> ReweighRefused:
    e = ReweighRefused(f"refit-weights: {why}; nothing was written")
    e.exit_code = code
    return e


# ---- the proof: the same tensors -------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class Proof:
    was: str                                     # sha256:<hex> of the old file
    now: str                                     # sha256:<hex> of the new file
    tensors: int
    data: str                                    # sha256 hex of the data region, both files
    changed: tuple[tuple[str, str | None, str | None], ...]   # (key, old, new) descriptive keys

    def lines(self) -> list[str]:
        out = [f"the same {self.tensors} tensors: tensor infos equal byte for byte, data sha256 "
               f"{self.data[:16]}… in both, every key outside general.*'s descriptive families equal"]
        for k, a, b in self.changed:
            out.append(f"{k}: {a if a is not None else '(absent)'} → {b if b is not None else '(absent)'}")
        return out


def _gguf():
    """tools/gguf_rename.py: the reader the rename was made with (standard
    library only)."""
    return importlib.import_module("tools.gguf_rename")


def _digests(path: Path, start: int) -> tuple[str, str]:
    """(sha256 of the whole file, sha256 hex of its bytes from `start`), in
    one read."""
    whole, data = hashlib.sha256(), hashlib.sha256()
    at = 0
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(PIECE), b""):
            whole.update(block)
            if at + len(block) > start:
                data.update(block[max(0, start - at):])
            at += len(block)
    return "sha256:" + whole.hexdigest(), data.hexdigest()


def prove(was_path, now_path) -> Proof:
    """The proof (module docstring), or refused naming the first difference.
    Each file read once, the two in threads."""
    g = _gguf()
    was_path, now_path = Path(was_path), Path(now_path)
    try:
        a, b = g.read_header(was_path), g.read_header(now_path)
    except (OSError, g.GGUFError) as e:
        raise _refused(f"a GGUF header does not read ({type(e).__name__}: {e})") from None
    if a.version != b.version:
        raise _refused(f"GGUF version {a.version} against {b.version}")
    if a.n_tensors != b.n_tensors or a.tensors != b.tensors:
        raise _refused(f"the tensor infos differ ({a.n_tensors} tensors against {b.n_tensors}): another model")
    keep_a = [(e.key, e.vtype, e.value) for e in a.entries if not g.is_descriptive(e.key)]
    keep_b = [(e.key, e.vtype, e.value) for e in b.entries if not g.is_descriptive(e.key)]
    if keep_a != keep_b:
        diff = next((x[0] for x, y in zip(keep_a, keep_b) if x != y), None) or "their number or order"
        raise _refused(f"a key no rename may touch differs ({diff}): the engine would compute otherwise")
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="reweigh-proof") as ex:
        (wa, da), (wb, db) = ex.map(lambda pr: _digests(*pr), ((was_path, a.data_start), (now_path, b.data_start)))
    if da != db:
        raise _refused("the data regions differ: these are other weights")
    if wa == wb:
        raise _refused(f"{now_path} is {was_path} byte for byte: nothing to adopt")
    shown_a = {e.key: g.shown(e) for e in a.entries if g.is_descriptive(e.key)}
    shown_b = {e.key: g.shown(e) for e in b.entries if g.is_descriptive(e.key)}
    changed = tuple((k, shown_a.get(k), shown_b.get(k)) for k in sorted(set(shown_a) | set(shown_b))
                    if shown_a.get(k) != shown_b.get(k))
    return Proof(was=wa, now=wb, tensors=a.n_tensors, data=da, changed=changed)


# ---- the family ------------------------------------------------------------------------

def _uses(c: Codex, weights: str) -> bool:
    sp = c.space
    return sp is not None and (sp.encoder.weights == weights
                               or (sp.query.encoder is not None and sp.query.encoder.weights == weights))


def refs(c: Codex) -> set[str]:
    """The ids by which `c` names another collection or space, but as an
    annotations target."""
    out = {c.continues, c.derived_from, c.space_from, getattr(c.replaces, "codex", None),
           getattr(c.derivation, "from_", None), (c.step_of or {}).get("collection_id")}
    return {x for x in out if x}


def family(root, was: str) -> list[tuple[str, Codex]]:
    """The members (module docstring), the named before the naming, by name
    within a rank. Refused for a cycle."""
    from . import collection as col
    held = dict(col._held(Path(root)))
    fam = {n for n, c in held.items() if c.annotates is None and _uses(c, was)}
    while True:
        ids = {held[n].collection_id for n in fam} | {held[n].space_id for n in fam}
        more = {n for n, c in held.items() if n not in fam and c.annotates is None and refs(c) & ids}
        if not more:
            break
        fam |= more
    order: list[str] = []
    while len(order) < len(fam):
        placed = {held[n].collection_id for n in order} | {held[n].space_id for n in order}
        family_ids = {held[n].collection_id for n in fam} | {held[n].space_id for n in fam}
        ready = sorted(n for n in fam - set(order)
                       if (refs(held[n]) & family_ids) - {held[n].space_id} <= placed)
        if not ready:
            raise _refused(f"{', '.join(sorted(fam - set(order)))} name one another in a cycle")
        order += ready
    return [(n, held[n]) for n in order]


@dataclasses.dataclass(frozen=True)
class Member:
    name: str
    old: Codex
    new: Codex
    #: the old admitted spaces (A1f), own first, each with its new one
    spaces: tuple[tuple[str, str], ...]
    #: the members it names: (old id, new id), collection and space ids
    names: tuple[tuple[str, str], ...]


def _swap(obj: Any, swap: dict[str, str]) -> Any:
    if isinstance(obj, dict):
        return {k: _swap(v, swap) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_swap(v, swap) for v in obj]
    if isinstance(obj, str):
        return swap.get(obj, obj)
    return obj


_ABSENT = object()


def _changed_paths(a: Any, b: Any, at: str = "") -> list[str]:
    if isinstance(a, dict) and isinstance(b, dict):
        out: list[str] = []
        for k in sorted(set(a) | set(b)):
            out += _changed_paths(a.get(k, _ABSENT), b.get(k, _ABSENT), f"{at}.{k}" if at else k)
        return out
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        out = []
        for i, (x, y) in enumerate(zip(a, b)):
            out += _changed_paths(x, y, f"{at}[{i}]")
        return out
    return [] if a == b else [at]


def new_codexes(members: list[tuple[str, Codex]], was: str, now: str, label: str | None) -> list[Member]:
    """Each member's new Codex, in order: its file's object with the old
    weights and every earlier member's old ids replaced by the new (a value
    EQUAL to one, never a part of one), `label` given to the encoders of the
    new weights where stated. Refused for a change outside `ALLOWED`, for a
    space two members shared that would part, and for a Codex that does not
    read or validate."""
    from . import codex as cx
    swap = {was: now}
    out: list[Member] = []
    for name, old in members:
        d = json.loads(old.canonical())
        nd = _swap(d, swap)
        if label is not None:
            sp = nd.get("space") or {}
            for enc in (sp.get("encoder"), (sp.get("query") or {}).get("encoder")):
                if isinstance(enc, dict) and enc.get("weights") == now:
                    enc["label"] = label
        bad = [p for p in _changed_paths(d, nd) if p not in ALLOWED]
        if bad:
            raise _refused(f"{name}: the new Codex would change {', '.join(bad)}, which a weights refit never does")
        try:
            new = cx.loads(canonical_json(nd))
            cx.validate(new)
        except CodexError as e:
            raise _refused(f"{name}: the new Codex does not stand ({e})") from None
        a_old, a_new = old.admitted_spaces, new.admitted_spaces
        if len(a_old) != len(a_new):
            raise _refused(f"{name}: {len(a_old)} admitted space(s) before, {len(a_new)} after")
        names = tuple((o, swap[o]) for o in sorted(refs(old)) if o in swap)
        for o, n in ((old.collection_id, new.collection_id), *zip(a_old, a_new)):
            if swap.get(o, n) != n:
                raise _refused(f"{name}: {o[:23]}… would become {n[:23]}… here and {swap[o][:23]}… for an "
                               f"earlier member")
            swap[o] = n
        out.append(Member(name, old, new, tuple(zip(a_old, a_new)), names))
    return out


# ---- the files a member holds ------------------------------------------------------------

def _me(key) -> str | None:
    from . import envelope as env
    return env.key_text(key.verify_key) if key is not None else None


def _calibration_files(shard: Path, codex: Codex) -> tuple[Path, Path] | None:
    from . import shard as shard_mod
    cal = getattr(codex.space, "calibration", None)
    if cal is None or not getattr(cal, "set", None):
        return None
    member, sig = shard_mod.calibration_paths(cal.set)
    return shard / member, shard / sig


def _member_header(raw: bytes) -> dict:
    n = int.from_bytes(raw[:8], "little")
    return json.loads(raw[8:8 + n])


def calibration_refusal(shard: Path, m: Member, was: str, now: str, me: str | None) -> list[str]:
    """Why the member's calibration files cannot be rewritten, in words."""
    from . import envelope as env
    out: list[str] = []
    files = _calibration_files(shard, m.old)
    if files is None:
        return out
    member, sig = files
    if member.is_file():
        try:
            meta = _member_header(member.read_bytes()).get("__metadata__") or {}
        except (OSError, ValueError) as e:
            return [f"{m.name}: {member.name} does not read ({type(e).__name__})"]
        if meta.get("encoder_weights") not in (was, now):
            out.append(f"{m.name}: {member.name} names the weights {str(meta.get('encoder_weights'))[:23]}…, "
                       f"not the old ones")
    if sig.is_file():
        try:
            body = env.verify(env.CALIBRATION, json.loads(sig.read_bytes()))
        except Exception as e:   # noqa: BLE001 — a statement this node cannot read refuses
            return out + [f"{m.name}: {sig.name} does not verify ({type(e).__name__})"]
        if body.get("key") != me:
            out.append(f"{m.name}: {sig.name} is signed by {str(body.get('key'))[:20]}…, not this node's key")
        # THE STATED SPACE MAY BE ANOTHER (München's dry run, 2026-12-14: NeuRIS,
        # Normattiva and legi_F state 8ddb1bf5…, gutenberg-nemo wikidata's
        # 88a8c0b0…). Two collections on one encoder share one calibration (03
        # §3.3), and a carry or a creation from a recipe keeps the member and its
        # statement byte for byte, naming the space they were first made for.
        # What binds a statement to THIS Codex is the member it states — its set
        # and its vectors, which the Codex pins (`space.calibration`) — and the
        # weights; signed again, it states this collection's new space.
        pin = m.old.space.calibration
        if body.get("set") != pin.set or body.get("vectors") != pin.vectors:
            out.append(f"{m.name}: {sig.name} states the set {str(body.get('set'))[:16]}… and vectors "
                       f"{str(body.get('vectors'))[:23]}…, not the member the Codex pins")
        if body.get("encoder_weights") not in (was, now):
            out.append(f"{m.name}: {sig.name} states the weights {str(body.get('encoder_weights'))[:23]}…, "
                       f"not the old ones")
    return out


def rewrite_calibration(shard: Path, sa: Path, m: Member, was: str, now: str, key, time: str) -> int:
    """The member's header names `now` (its tensors, and the Codex's hashes
    of them, untouched; the header written in sorted order as `create`
    writes it) and its statement is signed for the new space. The old bytes
    are kept under `sa` first. Repeatable: a file done is seen."""
    from . import calibration as cal, envelope as env
    files = _calibration_files(shard, m.old)
    if files is None:
        return 0
    member, sig = files
    n = 0
    if member.is_file():
        raw = member.read_bytes()
        head = _member_header(raw)
        meta = head.get("__metadata__") or {}
        if meta.get("encoder_weights") == was:
            keep = sa / member.relative_to(shard)
            if not keep.is_file():
                rf._write_atomic(keep, raw)
            meta["encoder_weights"] = now
            head["__metadata__"] = meta
            size = int.from_bytes(raw[:8], "little")
            text = json.dumps(head, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            rf._write_atomic(member, cal.canonical_safetensors(len(text).to_bytes(8, "little") + text
                                                               + raw[8 + size:]))
            n += 1
    if sig.is_file():
        doc = json.loads(sig.read_bytes())
        body = env.verify(env.CALIBRATION, doc)
        if body.get("space_id") != m.new.space_id or body.get("encoder_weights") != now:
            keep = sa / sig.relative_to(shard)
            if not keep.is_file():
                rf._write_atomic(keep, sig.read_bytes())
            nb = {**body, "space_id": m.new.space_id, "encoder_weights": now, "time": time}
            rf._write_atomic(sig, (json.dumps(env.sign(env.CALIBRATION, nb, key), ensure_ascii=False, indent=2)
                                   + "\n").encode("utf-8"))
            n += 1
    return n


def _seal_files(shard: Path) -> list[Path]:
    d = shard / "seals"
    return sorted(p for p in d.glob("*.json")) if d.is_dir() else []


def rewrite_seals(shard: Path, sa: Path, old_id: str, new_id: str) -> int:
    """Each seals member naming the old id names the new (09 §9.16's
    document, its entries as they were); the old bytes kept under `sa`."""
    from . import seals
    n = 0
    for p in _seal_files(shard):
        raw = p.read_bytes()
        doc = json.loads(raw)
        if doc.get("collection_id") != old_id:
            continue
        keep = sa / p.relative_to(shard)
        if not keep.is_file():
            rf._write_atomic(keep, raw)
        doc["collection_id"] = new_id
        seals.validate_doc(doc)
        rf._write_atomic(p, canonical_json(doc))
        n += 1
    return n


def resign_rage(shard: Path, m: Member, key) -> int:
    """This node's RAGE settings signed for the new id and space, entries
    and time as they were (`pin_run._resign_rage`, the space too)."""
    from . import envelope as env, pin_run, rage_settings
    d = shard / "rage-settings"
    n = 0
    spaces = dict(m.spaces)
    for p in sorted(d.glob("*.json")) if d.is_dir() else []:
        body = rage_settings.read(p)
        if body["collection_id"] != m.old.collection_id:
            continue
        pin_run._resignable(p, key)
        nb = {**body, "collection_id": m.new.collection_id, "space_id": spaces.get(body["space_id"],
                                                                                   body["space_id"])}
        rf._write_atomic(p, canonical_json(env.sign(rage_settings.DOMAIN, nb, key)))
        n += 1
    return n


# ---- snapshots, spliced ----------------------------------------------------------------

def _delta_span(raw) -> tuple[int, int] | None:
    """Where the delta's object is in a canonical snapshot file
    (`snapshot._load_lazy`'s markers), or None for any other file."""
    head = b'{"collection_id":'
    if raw[:len(head)] != head or raw[-1:] != b"}" or b"\n" in raw[:4096]:
        return None
    i = raw.find(b',"delta":')
    if i < 0:
        return None
    start = i + len(b',"delta":')
    end = -1
    for marker in (b',"figures":', b',"files":'):
        end = raw.find(marker, start)
        if end >= 0:
            break
    if end < 0 or raw[start:start + 1] != b"{" or raw[end - 1:end] != b"}":
        return None
    return start, end


def splice(src: Path, dst: Path, change: Callable[[dict], dict]) -> None:
    """`dst`: the snapshot `src` with `change` applied to everything but its
    delta, the delta copied byte for byte (a 700 MB delta is never parsed).
    The head and tail are checked to be canonical first: what is written is
    what `Snapshot.canonical` would write."""
    import mmap
    with open(src, "rb") as f:
        if os.fstat(f.fileno()).st_size == 0:
            raise CodexError(f"{src} is empty")
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as raw:
            span = _delta_span(raw)
            if span is None:                       # not canonical: small, parsed whole
                rf._write_atomic(dst, canonical_json(change(json.loads(raw[:]))))
                return
            start, end = span
            outer = bytes(raw[:start]) + b"{}" + bytes(raw[end:])
            d = json.loads(outer)
            if canonical_json(d) != outer:
                raise CodexError(f"{src}: its bytes outside the delta are not canonical")
            nd = change(d)
            out = canonical_json(nd)
            lead = b'{"collection_id":' + canonical_json(nd["collection_id"]) + b',"delta":'
            if not out.startswith(lead) or out[len(lead):len(lead) + 2] != b"{}":
                raise CodexError(f"{src}: the rewritten snapshot does not open with its id and delta")
            cut = len(lead)
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(f".{dst.name}.refit-tmp")
            with open(tmp, "wb") as w:
                w.write(out[:cut])
                for at in range(start, end, PIECE):
                    w.write(raw[at:min(end, at + PIECE)])
                w.write(out[cut + 2:])
                w.flush()
                os.fsync(w.fileno())
            os.replace(tmp, dst)


def _roots(shard: Path, rels) -> dict[str, dict[str, Any]]:
    from . import shard as shard_mod
    out = {}
    for rel in rels:
        p = shard / rel
        if p.is_file():
            root, size = shard_mod.file_root(p)
            out[rel] = {"root": root, "bytes": size}
    return out


def rewrite_snapshots(root: Path, name: str, shard: Path, sa: Path, m: Member, hashes: dict[str, str], *,
                      key, now: str, log) -> dict[str, Any]:
    """Every snapshot the old Codex had, written again in chain order for
    the new one (its id, its `previous` — the new hash of the snapshot it
    followed, `hashes`, across members — and the roots of the members this
    refit rewrote), each signed; the old set aside under `sa` first, once.
    Repeatable: a snapshot written is loaded, not written again."""
    from . import shard as shard_mod, snapshot as sn
    if not (sa / "snapshots").exists():
        rf._aside(shard / "snapshots", sa / "snapshots")
    old_dir = sa / "snapshots"
    ids = sn.held_ids(sa)
    if not ids:
        return {"snapshots": 0}
    files = _calibration_files(shard, m.new)
    common = _roots(shard, [str(p.relative_to(shard)) for p in files] if files else [])
    seals = _roots(shard, [str(p.relative_to(shard)) for p in _seal_files(shard)])
    (shard / "snapshots").mkdir(exist_ok=True)
    written = 0
    for sid in ids:
        src, dst = old_dir / f"{sid}.json", shard / shard_mod.snapshot_path(sid)
        old_hash = sn.load(src).hash
        own_seal = shard_mod.seals_path(sid)

        def change(d: dict, _seal=own_seal) -> dict:
            nd = dict(d)
            nd["collection_id"] = m.new.collection_id
            nd["previous"] = hashes.get(d.get("previous"), d.get("previous")) if d.get("previous") else None
            fs = dict(d.get("files") or {})
            for rel in fs:
                if fs[rel] is not None and (rel in common or (rel == _seal and rel in seals)):
                    fs[rel] = common.get(rel) or seals[rel]
            nd["files"] = fs
            return nd
        if not dst.is_file():
            splice(src, dst, change)
            written += 1
        s = sn.load(dst)
        if s.collection_id != m.new.collection_id or s.snapshot_id != sid:
            raise CodexError(f"refit-weights: {dst} is not {sid} of {m.new.collection_id[:23]}…")
        hashes[old_hash] = s.hash
        if key is not None:
            sn.sign_snapshot(root, name, s, key, now=now)
    log(f"[refit-weights] {name}: {len(ids)} snapshot(s) for the new id ({written} written now), the old set "
        f"aside in {old_dir}")
    return {"snapshots": len(ids), "latest": hashes.get(sn.load(old_dir / f"{ids[-1]}.json").hash)}


# ---- bundles, re-keyed in place --------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class Bundle:
    rel: str                     # from state/bundles/
    header: dict | None
    own: bool                    # this node's, of the old identity: re-keyed
    why: str


def _sha_raw(p: Path) -> bytes:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(PIECE), b""):
            h.update(block)
    return h.digest()


def bundles(state: Path, m: Member, was: str, me: str | None) -> list[Bundle]:
    """Every bundle directory under `state/bundles/` (a directory holding a
    header), said: this node's own of the old identity (re-keyed), one
    already re-keyed (skipped), anything else (set aside)."""
    from . import bundle as bmod
    from .codex import segment_of
    base = state / "bundles"
    if not base.is_dir():
        return []
    old_spaces = dict(m.spaces)
    out: list[Bundle] = []
    for h in sorted(base.rglob(bmod.HEADER)):
        d = h.parent
        rel = str(d.relative_to(base))
        if any(part.startswith(".") for part in Path(rel).parts):
            continue                                       # a re-key's staging directory
        try:
            header = bmod.parse(h.read_bytes())
        except Exception as e:   # noqa: BLE001 — a header that does not read: not this node's to re-key
            out.append(Bundle(rel, None, False, f"its header does not read ({type(e).__name__})"))
            continue
        parts = Path(rel).parts
        if header.get("collection") == m.new.collection_id:
            continue                                       # re-keyed already
        if header.get("collection") != m.old.collection_id:
            out.append(Bundle(rel, header, False, "another collection's"))
        elif header.get("producer_pubkey") != me:
            out.append(Bundle(rel, header, False, "another producer's"))
        elif header.get("encoder_weights") != was:
            out.append(Bundle(rel, header, False, f"made with {str(header.get('encoder_weights'))[:23]}…"))
        elif header.get("space_id") not in old_spaces:
            out.append(Bundle(rel, header, False, "of a space the old Codex does not admit"))
        elif len(parts) < 2 or parts[0] != segment_of(header["space_id"]) \
                or not all((d / f).is_file() for f in bmod.FILES):
            out.append(Bundle(rel, header, False, "not filed where 09 §9.7 files it, or not whole"))
        else:
            out.append(Bundle(rel, header, True, "this node's"))
    return out


def _journal(state: Path) -> dict[str, dict]:
    p = state / JOURNAL
    out: dict[str, dict] = {}
    if p.is_file():
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                e = json.loads(line)
                out[e["from"]] = e
    return out


def _append_journal(state: Path, e: dict) -> None:
    with open(state / JOURNAL, "a", encoding="utf-8") as f:
        f.write(json.dumps(e, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())


def _rekeyed(b: Bundle, base: Path, m: Member, now: str, key) -> dict:
    """The journal entry of one own bundle: its old signature verified over
    its own files, a new header and signature (09 §9.7), the new path."""
    from . import bundle as bmod
    from .codex import segment_of
    d = base / b.rel
    raw = (d / bmod.HEADER).read_bytes()
    hp, hpo = _sha_raw(d / bmod.VECTORS), _sha_raw(d / bmod.POSSESSION)
    old_payload = bmod.payload(raw, hp, hpo)
    bmod.verify(old_payload, (d / bmod.SIG).read_bytes(), b.header["producer_pubkey"])
    old_id = bmod.bundle_id(old_payload)
    if old_id.split(":", 1)[1] != d.name:
        raise CodexError(f"{b.rel}: filed under another id than its own ({old_id[:23]}…)")
    space = dict(m.spaces)[b.header["space_id"]]
    nraw = bmod.serialise({**b.header, "collection": m.new.collection_id, "space_id": space,
                           "encoder_weights": now})
    npay = bmod.payload(nraw, hp, hpo)
    new_id = bmod.bundle_id(npay)
    parts = Path(b.rel).parts
    to = str(Path(segment_of(space), *parts[1:-1], new_id.split(":", 1)[1]))
    return {"from": b.rel, "to": to, "old": old_id, "new": new_id, "header": nraw.decode("ascii"),
            "sig": bmod.sign(npay, key).hex()}


def _move(e: dict, base: Path, ta: Path) -> None:
    """One journalled re-key, repeatable: the new directory made beside
    (header and signature written, the vectors and possession files RENAMED
    in, no byte copied), renamed into place, the old directory — its old
    header and signature — set aside under `ta` (`bundles_aside`: on the
    bundles' own file system)."""
    from . import bundle as bmod
    src, dst = base / e["from"], base / e["to"]
    if not dst.is_dir():
        stage = dst.with_name(f".{dst.name}.rekey")
        stage.mkdir(parents=True, exist_ok=True)
        rf._write_atomic(stage / bmod.HEADER, e["header"].encode("ascii"))
        rf._write_atomic(stage / bmod.SIG, bytes.fromhex(e["sig"]))
        for f in (bmod.VECTORS, bmod.POSSESSION):
            if (src / f).is_file():
                os.replace(src / f, stage / f)
        missing = [f for f in bmod.FILES if not (stage / f).is_file()]
        if missing:
            raise CodexError(f"refit-weights: {e['to']}: {', '.join(missing)} neither in {e['from']} nor beside")
        os.replace(stage, dst)
    if src.exists():
        rf._aside(src, ta / e["from"])


def bundles_aside(base: Path, folder: str) -> Path:
    """Where a member's bundles are set aside: `state/bundles/.replaced/
    <old id hex>/`, INSIDE the bundles directory. `state/bundles` is a link
    to another dataset on the node (/bundles, tank/apps/louise-bundles), and
    a set-aside is a rename, which no file system makes across devices: the
    first real refit stopped there (EXDEV, München, 2026-12-14). A dot
    directory is no space segment (app/share/members.py), as
    contribute's `.export-*` scratch is not."""
    return base / rf.ASIDE / folder


def _cross_device(state: Path, m: Member, found: list[Bundle], folder: str) -> list[str]:
    """Refusals, before the first write, for bundles the refit cannot reach:
    one below a link inside `state/bundles` (the walk does not follow it, so
    its bundles would be neither re-keyed nor set aside — only the link
    `state/bundles` itself is followed), and one on another file system than
    where it is set aside, or than where it is re-keyed to."""
    from .codex import segment_of
    base = state / "bundles"
    if not base.is_dir():
        return []
    links = sorted(str(Path(d, x).relative_to(base)) for d, dirs, files in os.walk(base)
                   for x in (*dirs, *files) if os.path.islink(os.path.join(d, x)))
    if links:
        return [f"{m.name}: {len(links)} link(s) inside state/bundles (first: {links[0]}): the refit does not "
                f"follow them, so what they hold would be neither re-keyed nor set aside"]
    aside, spaces = rf._device(bundles_aside(base, folder)), dict(m.spaces)
    far = []
    for b in found:
        here = rf._device(base / b.rel)
        to = [aside]
        if b.own:
            to.append(rf._device(base / segment_of(spaces[b.header["space_id"]]) / Path(*Path(b.rel).parts[1:])))
        if any(d != here for d in to):
            far.append(b.rel)
    if not far:
        return []
    return [f"{m.name}: {len(far)} bundle(s) under state/bundles are on another file system than where the "
            f"refit renames them (first: {far[0]}); a rename cannot cross devices"]


def rekey_bundles(root: Path, name: str, m: Member, was: str, now: str, *, key, folder: str,
                  log) -> dict[str, Any]:
    """This node's own bundles of the old identity re-keyed in place, by
    threads (each read once: both members hashed, the old signature
    verified); the rest set aside; the coverage rows following their
    bundles' ids, those of bundles not re-keyed deleted. Journalled in
    `state/refit-bundles.jsonl` before any move, so a rerun finishes the
    moves it began."""
    from app.share import coverage as cov
    state = root / name / "state"
    base = state / "bundles"
    ta = bundles_aside(base, folder)
    me = _me(key)
    for why in _cross_device(state, m, bundles(state, m, was, me), folder):
        raise _refused(why)                    # a resumed run is checked as its plan was, before a move
    done = _journal(state)
    for e in done.values():
        _move(e, base, ta)
    found = bundles(state, m, was, me)
    own = [b for b in found if b.own and b.rel not in done]
    other = [b for b in found if not b.own]

    def one(b: Bundle) -> tuple[Bundle, dict | None, str | None]:
        try:
            return b, _rekeyed(b, base, m, now, key), None
        except Exception as e:   # noqa: BLE001 — a bundle that does not verify is set aside, not re-keyed
            return b, None, f"{type(e).__name__}: {e}"
    with ThreadPoolExecutor(max_workers=READERS, thread_name_prefix="reweigh-bundles") as ex:
        got = list(ex.map(one, own))
    moved = 0
    for b, e, why in got:
        if e is None:
            other.append(Bundle(b.rel, b.header, False, f"does not verify ({why})"))
            continue
        _append_journal(state, e)
        done[e["from"]] = e
        _move(e, base, ta)
        moved += 1
    for b in other:
        rf._aside(base / b.rel, ta / b.rel)
    inbox = base / "inbox"
    if inbox.is_dir() and not any(inbox.iterdir()):
        inbox.rmdir()
    manifest = state / "manifest.sqlite"
    rows = {"updated": 0, "deleted": 0}
    if manifest.is_file():
        con = sqlite3.connect(manifest, timeout=60, isolation_level=None)
        try:
            from app.store import db
            db.wal(con)
            con.execute("BEGIN IMMEDIATE")
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='coverage'").fetchone():
                for e in done.values():
                    rows["updated"] += con.execute("UPDATE coverage SET bundle_id=? WHERE bundle_id=?",
                                                   (e["new"], e["old"])).rowcount
                prefix = cov.shard_id(m.old, "")
                like = prefix.replace("%", r"\%").replace("_", r"\_") + "%"
                kept = [e["new"] for e in done.values()]
                rows["deleted"] = con.execute(
                    f"DELETE FROM coverage WHERE shard LIKE ? ESCAPE '\\' AND bundle_id NOT IN "
                    f"({','.join('?' * len(kept)) or 'NULL'})", (like, *kept)).rowcount
            con.execute("COMMIT")
        except BaseException:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()
    log(f"[refit-weights] {name}: {len(done)} bundle(s) of this node re-keyed in place ({moved} now), "
        f"{len(other)} set aside; coverage rows {rows['updated']} re-keyed, {rows['deleted']} deleted")
    return {"rekeyed": len(done), "aside": len(other), "coverage": rows}


# ---- the CPU reference ------------------------------------------------------------------

def _roles(c: Codex) -> list[tuple[str, str]]:
    sp = c.space
    out = [("document", sp.encoder.weights)]
    if sp.query.encoder is not None:
        out.append(("query", sp.query.encoder.weights))
    return out


def reference_seeds(m: Member) -> list[tuple[Path, Path]]:
    """(the old weights' store directory, the new weights') for each role."""
    from app.hold import cpu_reference as files
    from app.rage import reference as ref
    out = []
    for (role, w_old), (_r, w_new) in zip(_roles(m.old), _roles(m.new)):
        out.append((files.node_directory(ref.key(m.old, role, w_old), make=False),
                    files.node_directory(ref.key(m.new, role, w_new), make=False)))
    return out


def seed_references(m: Member) -> int:
    """The old store's reference files COPIED (never linked) into the new
    store, made with its key: `hold embedder cpu-reference` carries one by its
    sixteen fingerprint answers (cpu_reference.obtain), which a run of the
    new weights gives byte for byte. Repeatable."""
    from app.hold import cpu_reference as files
    from app.rage import reference as ref
    n = 0
    for (src, _dst), (role, w_new) in zip(reference_seeds(m), _roles(m.new)):
        if not src.is_dir():
            continue
        dst = files.node_directory(ref.key(m.new, role, w_new))
        for p in sorted(src.glob("*.json")):
            if p.name == "key.json" or (dst / p.name).exists():
                continue
            tmp = dst / f".{p.name}.seed"
            shutil.copyfile(p, tmp)
            os.replace(tmp, dst / p.name)
            n += 1
    return n


# ---- the plan --------------------------------------------------------------------------

#: what this refit does itself, by the path from a member's folder: these
#: never reach `refit.disposition`
def _own_fate(rel: str) -> tuple[str, str] | None:
    if rel == "shard/codex.json":
        return rf.REWRITTEN, "the new Codex"
    if rel.startswith("shard/snapshots/"):
        return rf.REWRITTEN, "every snapshot written again for the new id (its delta byte for byte), signed"
    if rel.startswith("shard/seals/") and rel.endswith(".json") and "/lists/" not in rel:
        return rf.REWRITTEN, "the seals member, naming the new id"
    if rel.startswith("shard/calibration/") and rel.endswith(".sig.json"):
        return rf.RESIGNED, "the calibration statement, signed for the new space"
    if rel.startswith("shard/rage-settings/") and rel.endswith(".json"):
        return rf.RESIGNED, "this node's RAGE settings, signed for the new id and space"
    if rel.startswith("state/bundles/"):
        return rf.REKEYED, "this node's bundles re-keyed in place; another producer's set aside"
    return None


def _update_fate(root: Path, name: str, rel: str, old_id: str) -> tuple[str, str] | None:
    """`state/update.json` of an update whose snapshot is made and embedded
    (CARRIED_UPDATE_STEPS): re-pointed to the new id, where the old id is its
    `collection_id` alone. wikidata, 2026-12-14: at `old-run`, waiting to
    take the previous run's files out of the corpus once its snapshot is
    published and the cascade has started — the weights refit writes that
    snapshot again, signed, and re-keys the cascade's record, so the gate it
    waits on reads the new id. Earlier steps go to the offline refit's rule
    (finish it first)."""
    from . import update_state
    if rel != f"state/{update_state.FILE}":
        return None
    mk = update_state.read(root, name)
    if mk is None or mk.get("step") not in CARRIED_UPDATE_STEPS or mk.get("collection_id") != old_id:
        return None
    if rf._hex(old_id) in json.dumps({**mk, "collection_id": None}):
        return None                                    # named elsewhere too: the offline refit's rule
    return rf.REKEYED, (f"the update of the old Codex at step {mk['step']!r} (its snapshot made and embedded): "
                        f"re-pointed to the new id; the weights change nothing it did or will do")


def _repoint_update(root: Path, x: Member) -> bool:
    """The identity step's first act, before the offline refit's re-key
    reads the marker: `_update_fate`'s re-point. Repeatable."""
    from . import update_state
    if _update_fate(root, x.name, f"state/{update_state.FILE}", x.old.collection_id) is None:
        return False
    mk = update_state.read(root, x.name) or {}
    update_state.write(root, x.name, {**mk, "collection_id": x.new.collection_id})
    return True


def _space_fate(root: Path, name: str, rel: str, needle: str, *, key) -> tuple[str, str] | None:
    """What is done with a file naming an old space or the old weights and
    NO id (München's dry run, 2026-12-14: 260 such lines): set aside, where
    the offline refit sets aside what the old id's checks, gate, fetch or
    publication wrote (`refit.disposition`: `state/calibration/`, the
    per-run gate statements; `state/calibration.json`, the scheduled check;
    `state/share/`, the seeder's served tree), and a CPU reference kept
    under the collection's state before the node's store. None: refused."""
    if rel.startswith(LEGACY_REFERENCE):
        return rf.SET_ASIDE, ("a CPU reference kept under the collection's state before the node's store "
                              "(2026-11-06): nothing reads it (app/rage/reference.py `legacy`); the gate reads "
                              "the store's, copied to the new weights' key")
    if not rel.startswith("state/"):
        return None
    try:
        fate = rf.disposition(root, name, rel, needle, key=key)
    except rf.RefitRefused:
        return None
    return fate if fate[0] == rf.SET_ASIDE else None


def _space_needles(x: Member, was: str, ids) -> list[str]:
    """The old spaces and weights a member's files may name: its own and its
    named members' spaces, a named id outside the family (a space), the
    weights."""
    return sorted({s for s, _n in x.spaces} | {o for o, _n in x.names if o not in ids} | {was})


def set_aside_spaces(root: Path, x: Member, was: str, ids, *, key, ta: Path) -> int:
    """The `spaces` step: every file of the member's state naming an old
    space or the old weights and no id set aside as `_space_fate` says (the
    plan refused any other); then none left. Repeatable."""
    needles = _space_needles(x, was, ids)

    def pending() -> list[tuple[str, str]]:
        hits = sweep(root, x.name, needles, subs=("state",))
        seen: dict[str, str] = {}
        for n in needles:
            for rel in hits.get(n, ()):
                if rel not in seen and not rf._skipped(rel, rf._hex(n)) and _own_fate(rel) is None:
                    seen[rel] = n
        return sorted(seen.items())
    moved = 0
    for rel, needle in pending():
        fate = _space_fate(root, x.name, rel, needle, key=key)
        if fate is None:
            raise CodexError(f"refit-weights: {x.name}/{rel} names {needle[:23]}… and was not there at the plan "
                             f"(something wrote it since); nothing more was written")
        rf._aside(root / x.name / rel, ta / rel)
        moved += 1
    left = pending()
    if left:
        raise CodexError(f"refit-weights: {', '.join(r for r, _n in left[:5])} still name an old space or the "
                         f"old weights")
    # THE SPACE'S POST-CONDITION, the one both refits end on (app/hold/change.py `left_space`): nothing of
    # the member's `shard/` or `state/` names its own old space but what names it by design
    from . import change
    for old_space, _new in x.spaces:
        still = change.left_space(root, x.name, old_space)
        if still:
            raise CodexError(f"refit-weights: {', '.join(still[:5])} still name{'s' if len(still) == 1 else ''} "
                             f"the old space {old_space[:23]}…")
    return moved


def sweep(root: Path, name: str, needles: list[str], *, subs: tuple[str, ...] = ("shard", "state")
          ) -> dict[str, list[str]]:
    """`pin_run._sweep` for several ids at once: every file of the
    collection's `shard/` and `state/` (or `subs`) read ONCE, by threads,
    for all of them (four ids a member, and a snapshot can be a gigabyte).
    A file that cannot be read refuses. Since stage 4 the sweep itself is
    `change.naming` — this one, moved where every verb reads it."""
    from . import change
    try:
        return change.naming(Path(root), name, needles, subs=subs)
    except change.Unreadable as e:
        raise _refused(f"{e.path} could not be read ({e.why}), so whether it names an old id "
                       f"is not known") from None


def _table(root: Path, name: str, hits: dict[str, list[str]], ids: list[str], *, key, latest: str | None,
           refuse) -> dict[str, list[str]]:
    """Every file of `name` naming any of `ids` (`hits`, from `sweep`) with
    what is done with it: this refit's own (`_own_fate`), else as the
    offline refit says."""
    me = _me(key)
    out: dict[str, list[str]] = {}
    for old_id in ids:
        oh = rf._hex(old_id)
        for rel in hits.get(old_id, ()):
            if rel in out or rf._skipped(rel, oh):
                continue
            fate = _own_fate(rel) or _update_fate(root, name, rel, old_id)
            if fate is None:
                try:
                    fate = rf.disposition(root, name, rel, old_id, key=key)
                    if rel.startswith(f"state/attestations/{oh}/"):
                        fate = rf._attestation_fate(rf._read_attestation(root / name / rel), old_id, me=me,
                                                    latest=latest, dropped=set())
                except rf.RefitRefused as e:
                    refuse(str(e).removeprefix("refit: ").removesuffix("; nothing was written"))
                    continue
            out[rel] = list(fate)
    return out


def _space_fates(root: Path, name: str, hits: dict[str, list[str]], table: dict, needles: list[str], *, key,
                 refuse) -> dict[str, list[str]]:
    """Files naming an old space or the old weights: those the id's sweep
    did not see, as `_space_fate` says; one it re-points to the new id
    (`refit.REKEYED`) re-points ids only, so naming an old space too it
    refuses. Any other refused, in words."""
    out: dict[str, list[str]] = {}
    for needle in needles:
        for rel in hits.get(needle, ()):
            if rel in out or rf._skipped(rel, rf._hex(needle)) or _own_fate(rel) is not None \
                    or rel.startswith("shard/calibration/"):
                continue
            if rel in table:
                if table[rel][0] in (rf.REKEYED, rf.KEPT):
                    refuse(f"{name}/{rel} is re-pointed to the new id but names an old space or the old weights "
                           f"too ({needle[:23]}…), which nothing re-points")
                continue
            fate = _space_fate(root, name, rel, needle, key=key)
            if fate is None:
                refuse(f"{name}/{rel} names the old space or weights ({needle[:23]}…) and the weights refit "
                       f"does not know what to do with it")
                continue
            out[rel] = list(fate)
    return out


def plan(root, was_path, now_path, *, key=None, label: str | None = None, dry: bool = False,
         log: Callable[[str], None] = print) -> dict[str, Any]:
    """Everything that can refuse, before the first write (the offline
    refit's rule). With `dry`, every refusal is collected in `refusals` as
    (exit code, why) rather than the first raised; the proof always raises."""
    from . import collection as col, pin_run, seed
    root = Path(root)
    refusals: list[tuple[int, str]] = []

    def refuse(why: str, code: int = 2) -> None:
        if not dry:
            raise _refused(why, code)
        refusals.append((code, why))
    proof = prove(was_path, now_path)
    running = rf.worker_runs(root) if dry else None
    if running:
        refuse(f"{running}: the refit is offline only — {rf.STAY_DOWN}")
    if key is None:
        refuse(rf.NO_KEY)
    fam = family(root, proof.was)
    if not fam:
        raise _refused(f"no held collection's encoder is {proof.was[:23]}… ({was_path}): nothing to refit")
    members = new_codexes(fam, proof.was, proof.now, label)
    names = {m.name for m in members}
    held = dict(col._held(root))
    me = _me(key)
    swap: dict[str, str] = {}
    for m in members:
        swap[m.old.collection_id] = m.new.collection_id
    # who else names a member: an annotations collection by its target, re-keyed; anything else refuses
    others: dict[str, list[str]] = {}
    for m in members:
        for needle in (m.old.collection_id, m.old.space_id, proof.was):
            for n in pin_run._naming(root, m.name, needle):
                if n in names:
                    continue
                c = held.get(n)
                from .codex import targets_of
                if needle == m.old.collection_id and c is not None and c.annotates is not None \
                        and any(t.collection_id == needle for t in targets_of(c)):
                    others.setdefault(n, [])
                    if m.name not in others[n]:
                        others[n].append(m.name)
                else:
                    refuse(f"{n} names {m.name}'s {needle[:23]}… other than as an annotations target, and is "
                           f"not of the family (its Codex does not read, or names it otherwise)")
    others_to: dict[str, str] = {}
    for o, targets in others.items():
        # re-keyed, with a new id of its own: a change of its own left half
        # done there is the same unknown state
        from . import change
        for busy in change.under_way(root, o):
            refuse(f"{o}, which annotates {', '.join(targets)}: {busy}")
        c = held[o]
        for t in targets:
            m = next(x for x in members if x.name == t)
            c = rf._retargeted(c, m.old.collection_id, m.new.collection_id)
        others_to[o] = c.collection_id
    moved = {**swap, **{held[o].collection_id: others_to[o] for o in others}}
    listed = rf._quarantine_listed(moved)
    why = rf._quarantine_refusal(listed)
    if why:
        refuse(why)
    # the users tab's hide lists name collection ids (07 §7.4): they follow
    hides, why = rf._hides_of(moved)
    if why:
        refuse(why)
    per: dict[str, Any] = {}
    for m in members:
        shard = col.shard_dir_of(root, m.name)
        state = root / m.name / "state"
        for why in (rf.official_publication(root, m.name, m.old),
                    rf._recodex_refusal(root, m.name, m.new.collection_id)):
            if why:
                refuse(why.removesuffix("; nothing was written"))
        mk = rf.read_marker(root, m.name)
        if mk is not None and not mk.get("done"):
            refuse(f"{m.name}: a refit is under way (state/{rf.MARKER}): finish it first")
        from . import change
        for busy in change.under_way(root, m.name, but="refit-weights"):  # a pinned run, a rename, its
            #                                                              target's refit
            refuse(f"{m.name}: {busy}")
        for why in calibration_refusal(shard, m, proof.was, proof.now, me):
            refuse(why)
        snap = None
        try:
            snap = seed.latest_snapshot(root, m.name)
        except CodexError:
            snap = None
        latest = snap.hash if snap is not None and snap.collection_id == m.old.collection_id else None
        ids = [m.old.collection_id, *(o for o, _n in m.names if o in swap)]
        spaces = _space_needles(m, proof.was, swap)
        hits = sweep(root, m.name, ids + spaces)
        table = _table(root, m.name, hits, ids, key=key, latest=latest, refuse=refuse)
        table.update(_space_fates(root, m.name, hits, table, spaces, key=key, refuse=refuse))
        found = bundles(state, m, proof.was, me)
        own = [b for b in found if b.own]
        for why in _cross_device(state, m, found, rf.aside_name(root, m.name, m.old.collection_id)):
            refuse(why)
        snaps = sorted((shard / "snapshots").glob("*.json")) if (shard / "snapshots").is_dir() else []
        per[m.name] = {
            "from": m.old.collection_id, "to": m.new.collection_id,
            "space_from": m.old.space_id, "space_to": m.new.space_id,
            "names": [list(x) for x in m.names], "aside": rf.aside_name(root, m.name, m.old.collection_id),
            "latest": latest, "sweep": table,
            "bundles": {"own": len(own), "bytes": sum((state / "bundles" / b.rel / "vectors.parquet").stat().st_size
                                                      for b in own),
                        "aside": [[b.rel, b.why] for b in found if not b.own]},
            "snapshots": {"count": len([p for p in snaps if not p.name.endswith(".sig.json")]),
                          "bytes": sum(p.stat().st_size for p in snaps if not p.name.endswith(".sig.json"))},
            "seals": len(_seal_files(shard)),
            "references": [[str(a), str(b), a.is_dir()] for a, b in reference_seeds(m)],
            "datasets": rf.datasets(root, m.name, [], platform=False),
        }
    return {"proof": proof, "was": proof.was, "now": proof.now, "label": label,
            "order": [m.name for m in members], "members": per, "others": others, "others_to": others_to,
            "quarantine": listed, "ids": moved, "hides": hides, "refusals": refusals,
            "codexes": {m.name: m.new for m in members}}


# ---- the run -----------------------------------------------------------------------------

def _file_done(root: Path) -> None:
    """A finished refit's markers and journals left by a crash after its last
    step: filed with what it set aside."""
    for p in sorted(Path(root).glob(f"*/state/{MARKER}")):
        try:
            m = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        name = p.parent.parent.name
        if m.get("done") and name in m.get("members", {}):
            folder = Path(rf.ASIDE) / m["members"][name]["aside"]
            rf._aside(p, p.parent / folder / MARKER)
            rf._aside(p.parent / JOURNAL, p.parent / folder / JOURNAL)


def find_marker(root) -> dict | None:
    """The family marker of a refit begun and not finished, from any member."""
    root = Path(root)
    for p in sorted(root.glob(f"*/state/{MARKER}")):
        try:
            m = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not m.get("done"):
            return m
    return None


def _save(root: Path, m: dict) -> None:
    data = json.dumps(m, sort_keys=True, indent=1).encode("utf-8")
    for name in m["order"]:
        p = root / name / "state" / MARKER
        if p.exists() or not m["members"][name].get("filed"):
            rf._write_atomic(p, data)


def _members_of(root: Path, m: dict, label: str | None) -> list[Member]:
    """The members as the marker records them: each old Codex the held one
    or the one set aside, the new ones computed again and checked."""
    old = [(n, rf._predecessor(root, n, {"from": m["members"][n]["from"], "aside": m["members"][n]["aside"]}))
           for n in m["order"]]
    members = new_codexes(old, m["was"], m["now"], label)
    for x in members:
        if x.new.collection_id != m["members"][x.name]["to"]:
            raise CodexError(f"refit-weights: {x.name} records a refit to {m['members'][x.name]['to']}; "
                             f"these files make {x.new.collection_id}")
    return members


def run(root, was_path, now_path, *, key, now: str, label: str | None = None,
        log: Callable[[str], None] = print) -> dict[str, Any]:
    """The steps (module docstring), from where the family marker says,
    under the worker's node-wide lock and every member's and other's."""
    from . import collection as col
    root = Path(root)
    if key is None:
        raise _refused(rf.NO_KEY)
    m = find_marker(root)
    if m is None:
        _file_done(root)
    proof = prove(was_path, now_path)
    if m is not None and (m["was"], m["now"]) != (proof.was, proof.now):
        raise CodexError(f"refit-weights: a refit from {m['was'][:23]}… to {m['now'][:23]}… is under way; "
                         f"these files are {proof.was[:23]}… and {proof.now[:23]}…")
    if m is not None and m.get("label") != label:
        raise CodexError(f"refit-weights: the refit under way gives the label {m.get('label')!r}; run it again "
                         f"with that label")
    names = m["order"] + sorted(m["others"]) if m is not None else None
    if names is None:
        p = plan(root, was_path, now_path, key=key, label=label, log=log)
        names = p["order"] + sorted(p["others"])
    locks = rf.take_locks(root, names)
    try:
        if m is None:
            m = {"kind": KIND, "was": p["was"], "now": p["now"], "label": label, "order": p["order"],
                 "others": p["others"], "others_to": p["others_to"], "quarantine": p["quarantine"],
                 "ids": p["ids"], "hashes": {}, "done": False,
                 "members": {n: {"from": x["from"], "to": x["to"], "aside": x["aside"], "latest": x["latest"],
                                 "steps": {}} for n, x in p["members"].items()}}
            # THE FIRST WRITE: every member and every other refused at boot from here
            for o in m["others"]:
                rf._write_target_marker(root, o, {"from": col.resolve(root, o)[1].collection_id,
                                                  "to": m["others_to"][o],
                                                  "aside": rf.aside_name(root, o, col.resolve(root, o)[1]
                                                                         .collection_id)})
            _save(root, m)
            for line in p["proof"].lines():
                log(f"[refit-weights] proof: {line}")
        members = _members_of(root, m, label)
        # `ids`: a journal begun before 2026-12-19 names none — its members' own then
        ids = m.get("ids") or {x["from"]: x["to"] for x in m["members"].values()}

        def platform(_d) -> dict:
            return {"quarantine": rf._rekey_quarantine(m.get("quarantine"), log),
                    "hides": rf._follow_hides(ids, log, tag="refit-weights")}

        # THE ONE STEP (app/hold/step.py): each member's steps in the family's
        # order, then the node's lists; refused over another change left half
        # done on a member or on a collection it re-keys (its own journal, and
        # the marker it left in each of those, are its to resume); held at its
        # end to what every remake is held to, and to nothing outside the
        # folders naming an old id. The id and the space inside each folder
        # are asked where they are rewritten (`rf.rekey`, `set_aside_spaces`)
        from . import change, step
        names = (*m["order"], *sorted(m["others"]))
        acts = [step.Act(f"{x.name}:{k}", do) for x in members
                for k, do in _member_acts(root, x, m, key=key, now=now, log=log)]
        step.run(step.Plan(
            verb="refit-weights", said="refit-weights", root=root, start=names, end=names,
            journal=_Journal(root, m, members), acts=(*acts, step.Act("platform", platform)), ids=ids,
            half_done=lambda n: change.under_way(root, n, but="refit-weights" if n in m["order"]
                                                 else ("target",))))
        log(f"[refit-weights] done: {len(members)} collection(s) on {m['now'][:23]}…; point the model files at "
            f"the new weights, run `louise hold embedder cpu-reference <collection>` once per collection, then "
            f"start the node: the worker gates the run for each new space")
        return m
    finally:
        for lk in reversed(locks):
            lk.release()


class _Journal:
    """The family's journal — one body, a copy in every member's
    `state/refit-family.json` — behind THE ONE STEP's four calls
    (app/hold/step.py). Its format is its own: a member's step done is
    `members[<name>].steps[<step>] = {"done": true, …}`, the node's lists
    `platform`. Closed — `done`, then filed with what each member set aside
    — by the frame, once every collection is whole."""

    def __init__(self, root: Path, m: dict, members: list[Member]) -> None:
        self.root, self.m, self.members = root, m, members

    def open(self) -> None:
        _save(self.root, self.m)

    def done(self, key: str) -> dict | None:
        if key == "platform":
            return self.m.get("platform") or None
        name, step_ = key.rsplit(":", 1)
        return self.m["members"][name]["steps"].get(step_) or None

    def mark(self, key: str, result: Any) -> None:
        if key == "platform":
            self.m["platform"] = dict(result)
        else:
            name, step_ = key.rsplit(":", 1)
            self.m["members"][name]["steps"][step_] = {"done": True, **(result or {})}
        _save(self.root, self.m)

    def close(self) -> None:
        self.m["done"] = True
        _save(self.root, self.m)
        for x in self.members:
            folder = self.m["members"][x.name]["aside"]
            state = self.root / x.name / "state"
            rf._aside(state / MARKER, state / rf.ASIDE / folder / MARKER)
            rf._aside(state / JOURNAL, state / rf.ASIDE / folder / JOURNAL)
            self.m["members"][x.name]["filed"] = True


def _member_acts(root: Path, x: Member, m: dict, *, key, now: str, log):
    """(step, what it does) for one member, in STEPS' order: each gives what
    the journal keeps of it."""
    from . import collection as col
    mm = m["members"][x.name]
    shard = col.shard_dir_of(root, x.name)
    folder = mm["aside"]
    sa = shard / rf.ASIDE / folder
    ta = root / x.name / "state" / rf.ASIDE / folder

    def codex(_d) -> dict:
        rf._replace_codex(shard, x.old, x.new, sa)
        log(f"[refit-weights] {x.name}: the new Codex written, {x.new.collection_id[:23]}… (space "
            f"{x.new.space_id[:23]}…); the old one kept in {sa}")
        return {}

    def calibration(_d) -> dict:
        return {"files": rewrite_calibration(shard, sa, x, m["was"], m["now"], key, now)}

    def seals(_d) -> dict:
        return {"files": rewrite_seals(shard, sa, x.old.collection_id, x.new.collection_id)}

    def snapshots(_d) -> dict:
        return rewrite_snapshots(root, x.name, shard, sa, x, m["hashes"], key=key, now=now, log=log)

    def rage(_d) -> dict:
        return {"files": resign_rage(shard, x, key)}

    def bundles(_d) -> dict:
        return rekey_bundles(root, x.name, x, m["was"], m["now"], key=key, folder=folder, log=log)

    def identity(_d) -> dict:
        _repoint_update(root, x)
        # `space_left=False`: the space is ended on in the `spaces` step below, which sets aside more
        # (a named member's space, the old weights) and is held to `change.left_space` there
        got = rf.rekey(root, x.name, x.old, x.new, key=key, now=now, rewritten=[], latest=mm.get("latest"),
                       folder=folder, log=log, keep_coverage=True, space_left=False)
        from . import pin_run
        manifest = root / x.name / "state" / "manifest.sqlite"
        for o, n in x.names:
            got.setdefault("names", {})[o] = pin_run._repoint_manifest(manifest, o, n)
            rf._dispatch(root, x.name, o, n, ta, key=key)
        return {k: v for k, v in got.items() if k != "file"}

    def spaces(_d) -> dict:
        ids = {e["from"] for e in m["members"].values()}
        return {"files": set_aside_spaces(root, x, m["was"], ids, key=key, ta=ta)}

    def others(_d) -> dict:
        moved = {}
        for o, targets in sorted(m["others"].items()):
            if x.name in targets:
                moved[o] = rf.rekey_annotations(root, o, x.old.collection_id, x.new.collection_id, key=key,
                                                now=now, latest=None, log=log)
        return {"moved": sorted(moved)}

    def reference(_d) -> dict:
        return {"files": seed_references(x)}

    acts = (("codex", codex), ("calibration", calibration), ("seals", seals), ("snapshots", snapshots),
            ("rage", rage), ("bundles", bundles), ("identity", identity), ("spaces", spaces), ("others", others),
            ("reference", reference))
    assert tuple(k for k, _ in acts) == STEPS
    return acts
